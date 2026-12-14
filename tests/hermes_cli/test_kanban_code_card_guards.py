"""Two machine guards against a code card losing its work silently.

The loss they answer (card ``t_f73bae50``): a worker was put in a disposable scratch
directory, made the change, ran 44 green tests and reported commit ``4e80b1731155``.
Completion cleaned the directory up — commit, files and report all gone — while the
handoff was honest about what had existed at the time.

Guard 1 — :func:`kb.complete_task` refuses a handoff whose reported commit no visible
repository holds, and accepts one whose commit lives in *another* repository (a real
share of the board's cards live in ops).
Guard 2 — :func:`kb.create_task` gives a development profile's card a worktree (branch
``wt/<id>``) instead of the disposable scratch directory.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_code_guards as guards
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def conn(tmp_path, monkeypatch):
    """Isolated board, treated as live so the guards are active."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as c:
        yield c


@pytest.fixture(autouse=True)
def _routable_creation(monkeypatch):
    """The creation-time delivery guarantee (t_8459d964) refuses unroutable
    cards on a live board; these tests pin ``path_is_live_board`` to exercise
    the workspace guards, so give the creating context a chat to keep creation
    about the workspace, not the route."""
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "telegram")
    monkeypatch.setenv("HERMES_SESSION_CHAT_ID", "owner-chat")


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd),
         "-c", "user.name=Test User", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    )
    return proc.stdout.strip()


def _make_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)],
                   check=True, capture_output=True, text=True)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


def _commit_on_branch(repo: Path, branch: str) -> str:
    _git(repo, "checkout", "-q", "-B", branch, "HEAD")
    (repo / "work.txt").write_text("work\n", encoding="utf-8")
    _git(repo, "add", "work.txt")
    _git(repo, "commit", "-m", "work")
    return _git(repo, "rev-parse", "HEAD")


def _running_card(conn, repo: Path, *, assignee: str = "03-software-engineer",
                  branch: str | None = None) -> str:
    tid = kb.create_task(
        conn, title="code card", assignee=assignee,
        workspace_kind="worktree", workspace_path=str(repo), branch_name=branch,
    )
    assert kb.claim_task(conn, tid, claimer=kb._claimer_id()) is not None
    return tid


# --- Guard 1: the reported commit must exist -------------------------------


def test_completion_refuses_commit_missing_from_every_repo(conn, tmp_path, monkeypatch):
    """A fabricated sha is refused with the contract's wording; the card stays open."""
    repo = _make_repo(tmp_path, "hermes")
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    tid = _running_card(conn, repo, branch="wt/x")

    with pytest.raises(guards.ReportedCommitError) as exc:
        kb.complete_task(conn, tid,
                         summary="44 tests green",
                         metadata={"commit": "4e80b1731155639821fde4bf51c39e7f3b1412f6",
                                   "branch": "wt/x"})

    assert "заявленный коммит не найден в репозитории" in str(exc.value)
    row = conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()
    assert row["status"] != "done", "card must not close on a phantom commit"
    kinds = [r["kind"] for r in conn.execute(
        "SELECT kind FROM task_events WHERE task_id = ? ORDER BY id", (tid,))]
    assert "completion_blocked_missing_commit" in kinds
    assert "completed" not in kinds


def test_completion_accepts_commit_that_lives_in_another_repo(conn, tmp_path, monkeypatch):
    """A card whose commit sits in the ops repository closes normally."""
    hermes_repo = _make_repo(tmp_path, "hermes")
    ops_repo = _make_repo(tmp_path, "ops")
    sha = _commit_on_branch(ops_repo, "wt/t_e7b45598")
    monkeypatch.setenv("OPS_ROOT", str(ops_repo))
    tid = _running_card(conn, hermes_repo, branch="wt/t_e7b45598")

    assert kb.complete_task(conn, tid, summary="ops change shipped",
                            metadata={"commit": sha, "branch": "wt/t_e7b45598"}) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_completion_leaves_cards_without_commit_alone(conn, tmp_path):
    """A handoff that claims no commit is untouched — the common case."""
    repo = _make_repo(tmp_path)
    tid = _running_card(conn, repo)
    assert kb.complete_task(conn, tid, summary="report only",
                            metadata={"tests_run": 12}) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_abbreviated_sha_is_resolved_by_git(conn, tmp_path, monkeypatch):
    """Handoffs often report 12 chars; ``git cat-file`` resolves abbreviations."""
    repo = _make_repo(tmp_path)
    sha = _commit_on_branch(repo, "wt/short")
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    tid = _running_card(conn, repo, branch="wt/short")
    assert kb.complete_task(conn, tid, summary="short sha",
                            metadata={"commit": sha[:12], "branch": "wt/short"}) is True


def test_commit_reachable_only_as_dangling_object_is_refused(conn, tmp_path, monkeypatch):
    """An object no ref holds is garbage for ``git gc`` — refuse it."""
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    sha = _git(repo, "commit-tree", tree, "-m", "orphan")  # no ref points at it
    tid = _running_card(conn, repo, branch="wt/dangling")

    with pytest.raises(guards.ReportedCommitError) as exc:
        kb.complete_task(conn, tid, summary="dangling",
                         metadata={"commit": sha, "branch": "wt/dangling"})
    assert "заявленный коммит не найден в репозитории" in str(exc.value)


def test_gate_is_inert_when_no_repository_is_visible(conn, tmp_path, monkeypatch):
    """No candidate repo at all (throwaway board) — nothing to verify, no refusal."""
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    tid = kb.create_task(conn, title="no repo", assignee="09-review-qa")
    assert kb.claim_task(conn, tid, claimer=kb._claimer_id()) is not None
    assert kb.complete_task(conn, tid, summary="done",
                            metadata={"commit": "0" * 40}) is True


# --- Guard 1b: the claim may be made in prose, not in metadata --------------


def test_prose_claim_of_missing_commit_is_refused(conn, tmp_path, monkeypatch):
    """A phantom sha named only in prose must not close the card."""
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    tid = _running_card(conn, repo, branch="wt/prose")

    with pytest.raises(guards.ReportedCommitError) as exc:
        kb.complete_task(
            conn, tid,
            summary="44 tests green",
            result="Готово, коммит 4e80b1731155639821fde4bf51c39e7f3b1412f6 в ветке wt/prose",
        )

    assert "заявленный коммит не найден в репозитории" in str(exc.value)
    assert "4e80b1731155639821fde4bf51c39e7f3b1412f6" in str(exc.value)
    assert "тексте сдачи" in str(exc.value), "the refusal must say where the hash was found"
    row = conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()
    assert row["status"] != "done", "card must not close on a phantom prose commit"
    kinds = [r["kind"] for r in conn.execute(
        "SELECT kind FROM task_events WHERE task_id = ? ORDER BY id", (tid,))]
    assert "completion_blocked_missing_commit" in kinds
    assert "completed" not in kinds


def test_prose_mention_of_a_real_old_commit_does_not_block(conn, tmp_path, monkeypatch):
    """A quoted existing sha in a "контекст" section closes the card normally."""
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    old = _git(repo, "rev-parse", "HEAD")  # real, but not this card's work
    tid = _running_card(conn, repo, branch="wt/ctx")

    assert kb.complete_task(
        conn, tid,
        summary="правка гейта",
        result=(
            "## Контекст\n"
            f"правка от {old} добавила гейт; поведение не менялось.\n\n"
            "## Сделано\n"
            "разбор прозы расширен, тесты зелёные."
        ),
    ) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_prose_tree_beside_the_merge_commit_closes_the_card(conn, tmp_path, monkeypatch):
    """Rule 3 is about *objects*: a handoff naming the merge commit and its tree is honest.

    Regression for the false refusal the reviewer found: ``git cat-file -e <sha>^{commit}``
    peels to a commit, so a real tree id read as "missing" and an honest merge report was
    refused. Existence alone decides.
    """
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    sha = _commit_on_branch(repo, "wt/merge")
    tree = _git(repo, "rev-parse", f"{sha}^{{tree}}")
    assert _git(repo, "cat-file", "-t", tree) == "tree"
    tid = _running_card(conn, repo, branch="wt/merge")

    assert kb.complete_task(
        conn, tid, summary="слияние",
        result=f"Слияние выполнено: merge-коммит {sha}, дерево {tree}. Тесты 73 passed.",
    ) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_prose_blob_sha_is_not_a_lost_claim(conn, tmp_path, monkeypatch):
    """A blob id quoted as byte-level evidence exists; it must not be refused."""
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    blob = _git(repo, "rev-parse", "HEAD:README.md")
    assert _git(repo, "cat-file", "-t", blob) == "blob"
    tid = _running_card(conn, repo, branch="wt/blob")

    assert kb.complete_task(
        conn, tid, summary="сверка",
        result=f"Файлы совпадают побайтово: sha {blob} (blob содержимого README.md). Тесты зелёные.",
    ) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_marker_inside_a_word_does_not_make_a_claim(conn, tmp_path, monkeypatch):
    """«в хедере указан <sha>» narrates a document header — not a commit claim."""
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    phantom = "4e80b1731155639821fde4bf51c39e7f3b1412f6"
    tid = _running_card(conn, repo, branch="wt/header")

    assert kb.complete_task(
        conn, tid, summary="правка шапки",
        result=f"В хедере указан {phantom}, остальное не менялось.",
    ) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_short_sha_in_prose_is_not_a_claim(conn, tmp_path, monkeypatch):
    """Abbreviated ids are informational: only a human resolves those, so no gate."""
    repo = _make_repo(tmp_path)
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    tid = _running_card(conn, repo, branch="wt/short-prose")

    assert kb.complete_task(
        conn, tid, summary="коммит fe162873 влит, дальше 4b0cf32",
        result="коммит 4e80b1731155 в ветке wt/short-prose, хед 4b0cf32",
    ) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_prose_gate_is_inert_for_non_code_profiles(conn, tmp_path, monkeypatch):
    """A document card quoting a sha is not claiming one — no refusal."""
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "no-ops"))
    tid = kb.create_task(conn, title="write the brief", assignee="05-documentalist",
                         workspace_kind="dir", workspace_path=str(tmp_path))
    assert kb.claim_task(conn, tid, claimer=kb._claimer_id()) is not None
    assert kb.complete_task(
        conn, tid, summary="справка собрана",
        result="в исходном документе упомянут коммит 4e80b1731155639821fde4bf51c39e7f3b1412f6",
    ) is True
    done = kb.get_task(conn, tid)
    assert done is not None and done.status == "done"


def test_prose_parser_takes_only_marked_full_hashes():
    """:func:`guards.reported_prose_commits` — the narrowness that prevents false refusals."""
    phantom = "4e80b1731155639821fde4bf51c39e7f3b1412f6"
    assert [c.commit for c in guards.reported_prose_commits(f"коммит {phantom}")] == [phantom]
    assert [c.commit for c in guards.reported_prose_commits(f"sha: {phantom}")] == [phantom]
    assert [c.commit for c in guards.reported_prose_commits(f"HEAD {phantom} (хед)")] == [phantom]
    # No marker anywhere in the paragraph: a bare quotation, not a claim.
    assert guards.reported_prose_commits(f"правка от {phantom}") == []
    # Marker in a *different* paragraph does not reach the hash.
    assert guards.reported_prose_commits(f"коммит влит.\n\nсм. {phantom}") == []
    # «в хедере» is not the marker «хед»: the word is bounded on both sides.
    assert guards.reported_prose_commits(f"в хедере указан {phantom}") == []
    # Abbreviations are never read.
    assert guards.reported_prose_commits("коммит 4b0cf32") == []
    assert guards.reported_prose_commits("коммит 4e80b1731155") == []


# --- Guard 2: a code card never lands in scratch ---------------------------


def test_code_profile_is_guarded_other_profiles_are_not(conn):
    """The profile list decides; an unknown/reviewer profile keeps scratch."""
    guard = {"profiles": ["03-software-engineer"]}
    assert guards.code_profiles(guard) == ("03-software-engineer",)
    assert guards.code_profiles({}) == guards.DEFAULT_CODE_PROFILES
    assert "15-sre-qa" in guards.code_profiles({})


def test_create_task_anchors_code_card_to_a_worktree(conn, tmp_path, monkeypatch):
    """End-to-end through ``create_task``: workspace_kind comes back as worktree."""
    repo = _make_repo(tmp_path)
    from hermes_cli.kanban_db_boards import board_metadata_path

    board_metadata_path("default").parent.mkdir(parents=True, exist_ok=True)
    board_metadata_path("default").write_text(
        json.dumps({"default_workdir": str(repo)}), encoding="utf-8")
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)

    tid = kb.create_task(
        conn, title="fix the parser", assignee="02-hermes-platform",
        board="default",
        body="правит разбор каталога",
    )
    row = conn.execute(
        "SELECT workspace_kind FROM tasks WHERE id = ?", (tid,)).fetchone()
    assert row["workspace_kind"] == "worktree", (
        "a code card must be anchored to a worktree, never the disposable scratch dir")
    # The branch itself is materialized at dispatch (``wt/<id>``); assert the anchor
    # resolves to that canonical checkout rather than a random temp dir.
    from hermes_cli.kanban_db_workspace import _resolve_worktree_workspace

    task = kb.get_task(conn, tid)
    assert task is not None
    path, branch = _resolve_worktree_workspace(task, board="default")
    assert branch == f"wt/{tid}"
    assert Path(path) == repo.resolve() / ".worktrees" / tid


def test_create_task_non_code_body_gets_scratch_not_tree_copy(conn, tmp_path, monkeypatch):
    """A code profile's *measurement/read-only* card that opts out of the tree
    gets the shared/temp directory, not a full tree copy (t_93eecffb)."""
    repo = _make_repo(tmp_path)
    from hermes_cli.kanban_db_boards import board_metadata_path

    board_metadata_path("default").parent.mkdir(parents=True, exist_ok=True)
    board_metadata_path("default").write_text(
        json.dumps({"default_workdir": str(repo)}), encoding="utf-8")
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)

    tid = kb.create_task(
        conn, title="measure io window", assignee="02-hermes-platform",
        board="default",
        body="БЕЗ-КОПИИ-ДЕРЕВА: ДА\n\nЗамерить окно записи на накопитель живым инструментом.",
    )
    row = conn.execute(
        "SELECT workspace_kind, workspace_path FROM tasks WHERE id = ?", (tid,)).fetchone()
    assert row["workspace_kind"] == "scratch", (
        "a card that changes no code must not duplicate the tree — scratch is enough")


def test_create_task_leaves_non_code_profiles_on_scratch(conn, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    from hermes_cli.kanban_db_boards import board_metadata_path

    board_metadata_path("default").parent.mkdir(parents=True, exist_ok=True)
    board_metadata_path("default").write_text(
        json.dumps({"default_workdir": str(repo)}), encoding="utf-8")
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)

    tid = kb.create_task(conn, title="write the brief", assignee="05-documentalist")
    row = conn.execute("SELECT workspace_kind FROM tasks WHERE id = ?", (tid,)).fetchone()
    assert row["workspace_kind"] == "scratch"


def test_create_task_refuses_code_card_when_no_repo_can_anchor_it(conn, tmp_path, monkeypatch):
    """No default_workdir and no ops checkout: refuse rather than lose the work."""
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)
    monkeypatch.delenv("OPS_ROOT", raising=False)
    monkeypatch.setattr(guards, "_ops_root", lambda: None)

    with pytest.raises(ValueError) as exc:
        kb.create_task(
            conn, title="fix the parser", assignee="03-software-engineer",
            body="правит парсер",
        )
    assert "код-карточке нужна ветка" in str(exc.value)


def test_body_marks_no_tree_marker_recognition():
    """The opt-out marker is read from the body; absence or another value keeps the tree."""
    assert guards.body_marks_no_tree("БЕЗ-КОПИИ-ДЕРЕВА: ДА")
    assert guards.body_marks_no_tree("БЕЗ-КОПИИ-ДЕРЕВА:  ДА\n\nтолько замер")
    assert not guards.body_marks_no_tree("БЕЗ-КОПИИ-ДЕРЕВА: НЕТ")
    assert not guards.body_marks_no_tree("просто замер окна записи")
    assert not guards.body_marks_no_tree("строка без двоеточия")
    assert not guards.body_marks_no_tree("")
    assert not guards.body_marks_no_tree(None)


def test_create_task_marker_free_card_keeps_tree(conn, tmp_path, monkeypatch):
    """Without the opt-out line a code profile's card still gets its own checkout:
    a forgotten marker must cost a copy, never a finished branch (t_93eecffb)."""
    repo = _make_repo(tmp_path)
    from hermes_cli.kanban_db_boards import board_metadata_path

    board_metadata_path("default").parent.mkdir(parents=True, exist_ok=True)
    board_metadata_path("default").write_text(
        json.dumps({"default_workdir": str(repo)}), encoding="utf-8")
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)

    tid = kb.create_task(conn, title="починить разбор", assignee="03-software-engineer")
    row = conn.execute("SELECT workspace_kind FROM tasks WHERE id = ?", (tid,)).fetchone()
    assert row["workspace_kind"] == "worktree"
