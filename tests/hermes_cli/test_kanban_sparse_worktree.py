"""Sparse card worktrees + live-copy ceiling (io-audit 2026-12-06).

Card worktrees duplicated the whole repo — the test suite and bundled apps are
the bulk of every ~7.5k-file / 283k-files/day copy. Two behaviours under test:

- ``_ensure_git_worktree`` materializes a card worktree **sparse** by default:
  tracked top-level trees in ``_WORKTREE_SPARSE_EXCLUDE`` (``tests``, ``apps``,
  ``website``, ...) are not checked out, so a copy carries only what a card
  *writes* — except the ``tests`` support paths test collection needs
  (``tests/conftest.py`` and its transitive ``tests.*`` imports). A card that
  actually needs them requests the full checkout with
  ``HERMES_KANBAN_WORKTREE_FULL=1``.
- ``_MAX_LIVE_WORKTREES`` ceilings concurrent live card worktrees; provisioning
  past it ref pushes an explicit ``RuntimeError`` (e.g. recorded by the
  dispatcher as a spawn_failed workspace error in the card's journal) instead
  of silently stacking copies, after first reclaiming terminal-card worktrees
  that hold no uncommitted/unpushed work.

The gc pass never touches a live card's worktree, so an uncommitted edit on a
running card always survives a gc sweep.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from hermes_cli import kanban_db_workspace as kbw


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        [
            "git", "-C", str(cwd),
            "-c", "user.name=Test User",
            "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false",
            *args,
        ],
        check=True, capture_output=True, text=True,
    )


@pytest.fixture
def sparse_off():
    os.environ.pop("HERMES_KANBAN_WORKTREE_FULL", None)
    yield
    os.environ.pop("HERMES_KANBAN_WORKTREE_FULL", None)


@pytest.fixture(autouse=True)
def no_disk_floor(tmp_path, monkeypatch):
    """Pin the worktree disk guard off in the sandbox config.

    The guard (``kanban.min_free_disk_bytes``, default 20 GiB) measures the
    filesystem hosting ``tmp_path``; a tmpfs basetemp
    (``PYTEST_DEBUG_TEMPROOT`` on /dev/shm) is below that floor and would defer
    every provisioning with ``WorktreeCeilingWait("disk")``. The guard's own
    behaviour is covered by test_kanban_db_workspace.py; here it is noise.
    """
    home = tmp_path / ".hermes"
    home.mkdir()
    (home / "config.yaml").write_text(
        "kanban:\n  min_free_disk_bytes: 0\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)],
                  check=True, capture_output=True, text=True)
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "conftest.py").write_text("# conftest\n", encoding="utf-8")
    for i in range(300):
        (repo / "tests" / f"test_{i}.py").write_text("def t():\n    pass\n", encoding="utf-8")
    (repo / "apps").mkdir()
    (repo / "apps" / "bundle.js").write_text("/*x*/\n", encoding="utf-8")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _count(target: Path) -> int:
    return sum(1 for _ in target.rglob("*") if _.is_file())


def test_sparse_worktree_excludes_tests_and_heavy_trees(tmp_path, sparse_off):
    repo = _make_repo(tmp_path)
    tid = "t_abcdef01"
    target = (repo / ".worktrees" / tid).resolve()
    kbw._ensure_git_worktree(repo, target, f"wt/{tid}", conn=None)

    assert (target / "src" / "app.py").exists()     # code is there
    # tests/ is trimmed to what collection needs: conftest.py is present...
    assert (target / "tests" / "conftest.py").exists()
    # ...and the test modules themselves stay out by default.
    assert not (target / "tests" / "test_0.py").exists()
    assert not (target / "apps").exists()           # heavy artifact left out
    assert _count(target) <= 1500


def test_explicit_full_request_includes_tests(tmp_path, sparse_off):
    repo = _make_repo(tmp_path)
    os.environ["HERMES_KANBAN_WORKTREE_FULL"] = "1"
    tid = "t_11111111"
    target = (repo / ".worktrees" / tid).resolve()
    kbw._ensure_git_worktree(repo, target, f"wt/{tid}", conn=None)
    assert (target / "tests" / "test_299.py").exists()


def test_ceiling_deferrals_new_copy_with_clear_message(tmp_path, sparse_off):
    repo = _make_repo(tmp_path)
    # fill up to the ceiling (conn=None => every card worktree counts as live)
    for i in range(kbw._MAX_LIVE_WORKTREES):
        iid = f"t_{i:08x}"
        kbw._ensure_git_worktree(repo, (repo / ".worktrees" / iid).resolve(),
                                f"wt/{iid}", conn=None)
    assert kbw._live_linked_worktree_count(repo, None) >= kbw._MAX_LIVE_WORKTREES
    with pytest.raises(kbw.WorktreeCeilingWait) as ei:
        kbw._ensure_git_worktree(repo, (repo / ".worktrees" / "t_deadbeef").resolve(),
                                "wt/t_deadbeef", conn=None)
    msg = str(ei.value).lower()
    assert "refused" in msg and "ceiling" in msg
    assert ei.value.reason == "ceiling"
    assert not (repo / ".worktrees" / "t_deadbeef").exists()


def test_gc_keeps_uncommitted_work_on_live_card(tmp_path, sparse_off):
    repo = _make_repo(tmp_path)
    tid = "t_1234abcd"
    target = (repo / ".worktrees" / tid).resolve()
    kbw._ensure_git_worktree(repo, target, f"wt/{tid}", conn=None)
    edit = target / "src" / "app.py"
    edit.write_text("print('UNCOMMITTED')\n", encoding="utf-8")
    kbw._reclaim_terminal_card_worktrees(repo, None)  # live card -> untouched
    assert target.exists() and (target / "src" / "app.py").exists()
    assert "UNCOMMITTED" in (target / "src" / "app.py").read_text(encoding="utf-8")


def test_sparse_file_never_carries_flag_garbage(tmp_path, sparse_off):
    """A cone attempt that "succeeds" without activating cone must not be taken
    as done. git < 2.35 does not know ``--force`` (and, on some builds, not
    ``--cone`` either): it records the flags as literal patterns and returns 0,
    leaving a non-cone sparse file polluted with ``--cone``/``--force`` lines.
    The written pattern list must never carry that garbage, and the exclusion
    itself must still hold."""
    repo = _make_repo(tmp_path)
    tid = "t_22222222"
    target = (repo / ".worktrees" / tid).resolve()
    kbw._ensure_git_worktree(repo, target, f"wt/{tid}", conn=None)
    listing = subprocess.run(
        ["git", "-C", str(target), "sparse-checkout", "list"],
        check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert "--cone" not in listing and "--force" not in listing
    assert not (target / "tests" / "test_0.py").exists()
    assert (target / "tests" / "conftest.py").exists()


def test_cone_attempt_without_cone_active_falls_through(monkeypatch):
    """Version-independent form of the same contract: a cone attempt returning
    0 while cone mode stays inactive (git < 2.35 behaviour) must not end the
    ladder — the clean non-cone ``set`` must still run."""
    calls: list[list[str]] = []

    def fake_git(repo_root, *args, timeout):
        calls.append(list(args))
        if args[:2] == ("config", "--bool"):
            # cone probe: unset, exactly what git < 2.35 reports after the
            # "successful" set --cone --force call.
            return subprocess.CompletedProcess(list(args), 1, "", "")
        return subprocess.CompletedProcess(list(args), 0, "src\ntests\nREADME.md\n", "")

    monkeypatch.setattr(kbw, "_git", fake_git)
    kbw._apply_worktree_sparse(Path("repo"), Path("repo/.worktrees/t_33333333"))
    assert calls[-1][:2] == ["sparse-checkout", "set"] and "--cone" not in calls[-1]
