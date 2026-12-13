"""TTL sweep of closed-card worktrees (t_3e92d26d disk audit).

Closed cards' worktrees used to accumulate forever on local-only boards: the
completion/gc cleanup only removes clean trees whose commits are reachable from
a remote, and a board without a remote never satisfies that predicate. The TTL
sweep adds the age-gated backstop with a lossless archive:

* a terminal card closed >= ttl_days ago loses its copy — clean trees via the
  existing lossless cleanup, dirty/unpushed trees only after their work was
  archived (tracked diff, unpushed bundle, tar of small untracked files);
* a live card (running/blocked/ready) is never touched, no matter its age;
* a card closed more recently than the TTL is never touched;
* untracked build output above the cap is recorded in the manifest, not tarred.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db_sweep as kws
from hermes_cli import kanban_db_workspace as kbw


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd),
         "-c", "user.name=Test User", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    )


@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    db = home / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, "
        "status TEXT NOT NULL, created_at INTEGER NOT NULL, completed_at INTEGER, "
        "workspace_kind TEXT, workspace_path TEXT, branch_name TEXT)"
    )
    conn.commit()
    yield conn
    conn.close()


def _seed(conn, task_id, status, wt, closed_days_ago):
    now = int(time.time())
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at, completed_at, "
        "workspace_kind, workspace_path, branch_name) VALUES (?,?,?,?,?,?,?,?)",
        (task_id, "card", status, now - 10 * 86400,
         now - closed_days_ago * 86400, "worktree", str(wt), f"wt/{task_id}"),
    )
    conn.commit()


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)],
                   check=True, capture_output=True, text=True)
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _make_worktree(repo: Path, task_id: str) -> Path:
    target = (repo / ".worktrees" / task_id).resolve()
    kbw._ensure_git_worktree(repo, target, f"wt/{task_id}", conn=None)
    return target


def test_sweep_removes_old_clean_closed_worktree(tmp_path, board):
    repo = _make_repo(tmp_path)
    wt = _make_worktree(repo, "t_oldclean1")
    _seed(board, "t_oldclean1", "done", wt, closed_days_ago=5)
    reports = kws.sweep_closed_card_worktrees(board, ttl_days=3)
    assert [r["action"] for r in reports] == ["remove"]
    assert reports[0]["bytes_freed"] > 0
    assert not wt.exists() or not any(wt.iterdir())


def test_sweep_keeps_young_and_live_cards(tmp_path, board):
    repo = _make_repo(tmp_path)
    young = _make_worktree(repo, "t_young001")
    live = _make_worktree(repo, "t_live0001")
    _seed(board, "t_young001", "done", young, closed_days_ago=1)
    _seed(board, "t_live0001", "running", live, closed_days_ago=30)
    reports = kws.sweep_closed_card_worktrees(board, ttl_days=3)
    assert reports == []
    assert (young / "src" / "app.py").exists()
    assert (live / "src" / "app.py").exists()


def test_sweep_archives_dirty_closed_work_before_removal(tmp_path, board, monkeypatch):
    repo = _make_repo(tmp_path)
    wt = _make_worktree(repo, "t_dirty001")
    monkeypatch.setattr(kws, "archive_root", lambda: tmp_path / "archive")
    # tracked edit + local commit + untracked small file + oversized build dir
    (wt / "src" / "app.py").write_text("print('WORK')\n", encoding="utf-8")
    _git(wt, "add", "src/app.py")
    _git(wt, "commit", "-m", "card work")
    (wt / "notes.md").write_text("notes\n", encoding="utf-8")
    build = wt / "build"
    build.mkdir()
    (build / "blob.bin").write_bytes(b"x" * (1024 * 1024))
    _seed(board, "t_dirty001", "archived", wt, closed_days_ago=10)
    reports = kws.sweep_closed_card_worktrees(
        board, ttl_days=3, build_cap_bytes=512 * 1024)
    assert [r["action"] for r in reports] == ["archive+remove"]
    assert not wt.exists() or not any(wt.iterdir())
    arch = tmp_path / "archive" / "t_dirty001"
    manifest = json.loads((arch / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["ok"] is True
    assert (arch / "tracked.diff").exists() or any("unpushed.bundle" in a for a in manifest["archived"])
    assert any("untracked.tar" in a for a in manifest["archived"])
    assert any(d["path"].startswith("build") for d in manifest["dropped_large"])
    # the archived bundle really carries the card commit
    bundle = arch / "unpushed.bundle"
    if bundle.exists():
        listed = subprocess.run(
            ["git", "bundle", "list-heads", str(bundle)],
            capture_output=True, text=True, check=True)
        assert "HEAD" in listed.stdout
    # the branch is gone from the repo too
    branches = subprocess.run(["git", "-C", str(repo), "branch", "--list", "wt/t_dirty001"],
                              capture_output=True, text=True, check=True).stdout
    assert "wt/t_dirty001" not in branches


def test_sweep_dry_run_changes_nothing(tmp_path, board, monkeypatch):
    repo = _make_repo(tmp_path)
    wt = _make_worktree(repo, "t_dryrun01")
    (wt / "notes.md").write_text("keep me\n", encoding="utf-8")
    _seed(board, "t_dryrun01", "done", wt, closed_days_ago=9)
    reports = kws.sweep_closed_card_worktrees(board, ttl_days=3, dry_run=True)
    assert [r["action"] for r in reports] == ["archive+remove"]
    assert (wt / "notes.md").exists()


def test_sweep_never_touches_the_main_checkout(tmp_path, board):
    """A card whose workspace is the shared tree reports the repo root.

    Sweeping it would remove the live repository, so it must be skipped even
    when the row claims a terminal status and an old closure date.
    """
    repo = _make_repo(tmp_path)
    _seed(board, "t_sharedtree", "done", repo, closed_days_ago=30)
    reports = kws.sweep_closed_card_worktrees(board, ttl_days=3)
    assert reports == []
    assert (repo / "src" / "app.py").exists()
