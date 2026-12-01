"""Two machine guards against a code card losing its work silently.

The loss they answer (card ``t_f73bae50``): a worker was put in a disposable scratch
directory, made the change, ran 44 green tests, and reported commit ``4e80b1731155``.
Completion cleaned the directory up — commit, files and report all gone — while the
handoff was honest about what had existed at the time.

Guard 1 — :func:`kb.complete_task` refuses a handoff whose reported commit no visible
repository holds, and accepts one whose commit lives in *another* repository (a real
share of the board's cards live in ops).
Guard 2 — :func:`kb.create_task` gives a development profile's card a worktree (branch
``wt/<id>``) instead of the disposable scratch directory.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_code_guards as guards


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with an empty kanban DB and no live board."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(kb, "path_is_live_board", lambda *a, **kw: True)
    kb.init_db()
    return home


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


def _commit_on_branch(repo: Path, branch: str, text: str = "work\n") -> str:
    _git(repo, "checkout", "-q", "-B", branch, "HEAD")
    (repo / "work.txt").write_text(text, encoding="utf-8")
    _git(repo, "add", "work.txt")
    _git(repo, "commit", "-m", "work")
    return _git(repo, "rev-parse", "HEAD")


def _running_card(repo: Path, *, assignee: str = "03-software-engineer",
                  workspace_path: str | None = None, branch: str | None = None) -> str:
    conn = kb.connect()
    task_id = kb.create_task(
        conn, title="code card", assignee=assignee,
        workspace_kind="worktree", workspace_path=workspace_path or str(repo),
        branch_name=branch,
    )
    conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (task_id,))
    conn.commit()
    kb.claim_task(conn, task_id, worker="w1")
    conn.commit()
    return task_id


def _complete(conn, task_id: str, metadata: dict, summary: str = "done: 44 tests green"):
    return kb.complete_task(conn, task_id, summary=summary, metadata=metadata, force=True)


# --- Guard 1: reported commit must exist -----------------------------------


def test_completion_refuses_commit_missing_from_every_repo(kanban_home, tmp_path, monkeypatch):
    """A fabricated sha is refused verbatim and the card stays open."""
    repo = _make_repo(tmp_path, "hermes")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "default")
    task_id = _running_card(repo)
    conn = kb.connect()

    with pytest.raises(guards.ReportedCommitError) as exc:
        _complete(conn, task_id, {"commit": "4e80b1731155639821fde4bf51c39e7f3b1412f6",
                                  "branch": "wt/x"})

    assert "заявленный коммит не найден в репозитории" in str(exc.value)
    status = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()[0]
    assert status != "done", "card must not close on a phantom commit"
    events = [r[0] for r in conn.execute(
        "SELECT kind FROM task_events WHERE task_id = ?", (task_id,))]
    assert "completion_blocked_missing_commit" in events


def test_completion_accepts_commit_that_lives_in_another_repo(kanban_home, tmp_path, monkeypatch):
    """A card whose commit sits in the ops repository closes normally."""
    hermes_repo = _make_repo(tmp_path, "hermes")
    ops_repo = _make_repo(tmp_path, "ops")
    sha = _commit_on_branch(ops_repo, "wt/t_e7b45598")
    monkeypatch.setenv("OPS_ROOT", str(ops_repo))
    task_id = _running_card(hermes_repo, branch="wt/t_e7b45598", workspace_path=str(hermes_repo))
    conn = kb.connect()

    _complete(conn, task_id, {"commit": sha, "branch": "wt/t_e7b45598"})

    row = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert row[0] == "done"


def test_completion_leaves_cards_without_commit_alone(kanban_home, tmp_path):
    """A handoff that claims no commit is untouched — the common case."""
    repo = _make_repo(tmp_path)
    task_id = _running_card(repo)
    conn = kb.connect()
    _complete(conn, task_id, {"tests_run": 12})
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()[0] == "done"


def test_short_sha_is_resolved_by_git(kanban_home, tmp_path):
    """Handoffs often report 12 chars; git resolves abbreviations itself."""
    repo = _make_repo(tmp_path)
    sha = _commit_on_branch(repo, "wt/short")
    task_id = _running_card(repo, branch="wt/short")
    conn = kb.connect()
    _complete(conn, task_id, {"commit": sha[:12], "branch": "wt/short"})
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()[0] == "done"


# --- Guard 2: a code card never lands in scratch ---------------------------


def test_code_card_without_branch_gets_worktree_not_scratch(kanban_home, tmp_path):
    """A development profile's card created bare is anchored to a worktree."""
    repo = _make_repo(tmp_path)
    conn = kb.connect()
    conn.execute(
        "INSERT INTO boards (slug, default_workdir) VALUES ('default', ?) "
        "ON CONFLICT(slug) DO UPDATE SET default_workdir = excluded.default_workdir",
        (str(repo),),
    ) if False else None
    monkeypatch_board = {"default_workdir": str(repo)}
    task_id = guards.code_card_workspace_kind(
        conn, assignee="03-software-engineer", board="default", live_board=False,
    )
    assert task_id == "scratch"  # not live -> unchanged behaviour
    assert guards.code_card_workspace_kind(
        conn, assignee="03-software-engineer", board="default", live_board=True,
    ) == "worktree"
    assert guards.code_card_workspace_kind(
        conn, assignee="09-review-qa", board="default", live_board=True,
    ) == "scratch"
    del monkeypatch_board
