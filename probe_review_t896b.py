"""Reviewer probe B — remaining deletion paths that bypass the scratch guard, and
whether preservation provenance survives retention/board removal.

Fully isolated: every inherited HERMES_KANBAN_* pin is stripped before the import.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent
for _k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD",
           "HERMES_KANBAN_WORKSPACE", "HERMES_KANBAN_WORKSPACES_ROOT",
           "HERMES_DELEGATED_CHILD_CONTEXT", "HERMES_KANBAN_BRANCH"):
    os.environ.pop(_k, None)
HOME = tempfile.mkdtemp(prefix="r896b-home-")
KBN = tempfile.mkdtemp(prefix="r896b-kb-")
os.environ["HERMES_HOME"] = HOME
os.environ["HERMES_KANBAN_HOME"] = KBN
sys.path.insert(0, str(REPO))

from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402
from hermes_cli import kanban_db_workspace as kbw  # noqa: E402
from hermes_cli import kanban_ops  # noqa: E402

EVENT = "workspace_cleanup_preserved_unsaved_work"


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout


def make_repo(parent: Path) -> Path:
    repo = parent / "repo"
    repo.mkdir(parents=True)
    git("init", "-q", cwd=repo)
    git("config", "user.email", "p@e", cwd=repo)
    git("config", "user.name", "p", cwd=repo)
    (repo / "x.txt").write_text("UNSAVED\n", encoding="utf-8")
    git("add", "x.txt", cwd=repo)
    git("commit", "-qm", "unpushed", cwd=repo)
    return repo


def board_case(conn, board: str) -> dict:
    """Non-default board: does removing the BOARD delete a preserved workspace?"""
    tid = kb.create_task(conn, title="board removal", created_by="review-probe",
                         assignee="09-independent-reviewer", board=board)
    task = kb.get_task(conn, tid, board=board)
    ws = kbw.resolve_workspace(task, board=board)
    kbw.set_workspace_path(conn, tid, ws, board=board) if False else kbw.set_workspace_path(conn, tid, ws)
    repo = make_repo(ws)
    kb.complete_task(conn, tid, result="done", board=board)
    preserved = repo.is_dir()
    board_dir = kb.board_dir(board)
    inside_board = str(ws).startswith(str(board_dir))
    res = kb.remove_board(board, archive=False)
    return {
        "workspace_preserved_at_completion": preserved,
        "workspace_inside_board_dir": inside_board,
        "remove_board_result": res,
        "workspace_exists_after_board_delete": ws.exists(),
        "unsaved_file_exists_after_board_delete": (repo / "x.txt").exists(),
    }


def retention_case(conn) -> dict:
    """Does event retention erase the only record of a preserved directory?"""
    tid = kb.create_task(conn, title="retention", created_by="review-probe",
                         assignee="09-independent-reviewer")
    ws = kbw.resolve_workspace(kb.get_task(conn, tid))
    kbw.set_workspace_path(conn, tid, ws)
    repo = make_repo(ws)
    kb.complete_task(conn, tid, result="done")
    kb.archive_task(conn, tid)
    before = [r[0] for r in conn.execute(
        "SELECT kind FROM task_events WHERE task_id=?", (tid,))]
    # Pretend the row is old, then run the default 30-day retention.
    with kb.write_txn(conn):
        conn.execute("UPDATE task_events SET created_at=0 WHERE task_id=?", (tid,))
    removed = kb.gc_events(conn, older_than_seconds=30 * 24 * 3600)
    after = [r[0] for r in conn.execute(
        "SELECT kind FROM task_events WHERE task_id=?", (tid,))]
    return {
        "events_before": before,
        "event_rows_removed": removed,
        "events_after": after,
        "provenance_survives": EVENT in after,
        "dir_still_on_disk": repo.is_dir(),
    }


def hard_delete_case(conn) -> dict:
    """Hard-deleting the archived card: provenance gone, directory left behind."""
    tid = kb.create_task(conn, title="hard delete", created_by="review-probe",
                         assignee="09-independent-reviewer")
    ws = kbw.resolve_workspace(kb.get_task(conn, tid))
    kbw.set_workspace_path(conn, tid, ws)
    repo = make_repo(ws)
    kb.complete_task(conn, tid, result="done")
    kb.archive_task(conn, tid)
    deleted = kb.delete_archived_task(conn, tid)
    return {
        "card_deleted": deleted,
        "events_left": conn.execute(
            "SELECT count(*) FROM task_events WHERE task_id=?", (tid,)).fetchone()[0],
        "dir_still_on_disk": repo.is_dir(),
        "orphaned_without_provenance": repo.is_dir() and not conn.execute(
            "SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone(),
    }


def main() -> int:
    kb.init_db()
    report: dict = {"workspaces_root": str(kb.workspaces_root()),
                    "leaked_into_live_root": not str(kb.workspaces_root()).startswith(KBN)}
    with kbc.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO boards (slug, created_at) VALUES ('probe', 0)"
                     ) if False else None
        report["retention"] = retention_case(conn)
        report["hard_delete"] = hard_delete_case(conn)
        try:
            report["board_removal"] = board_case(conn, "probe")
        except Exception as exc:  # noqa: BLE001 - probe reports, does not fail
            report["board_removal"] = {"error": f"{type(exc).__name__}: {exc}"}
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
