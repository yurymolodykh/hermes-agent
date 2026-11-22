"""Independent reviewer probe — fail-open scan in _iter_scratch_repos, plus gc cost behaviour.

Runs against a pinned HERMES_HOME + HERMES_KANBAN_HOME *and* strips every inherited
HERMES_KANBAN_* pin (a dispatched worker's HERMES_KANBAN_WORKSPACES_ROOT outranks the
boards' own roots, which is how an ad-hoc probe lands in the live workspace root).

Usage: python probe_review_t896.py <out.json>
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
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
_HOME = tempfile.mkdtemp(prefix="r896-home-")
_KBN = tempfile.mkdtemp(prefix="r896-kb-")
os.environ["HERMES_HOME"] = _HOME
os.environ["HERMES_KANBAN_HOME"] = _KBN
sys.path.insert(0, str(REPO))

from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402
from hermes_cli import kanban_db_workspace as kbw  # noqa: E402
from hermes_cli import kanban_ops  # noqa: E402

EVENT = "workspace_cleanup_preserved_unsaved_work"


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout


def make_repo(parent: Path) -> Path:
    repo = parent / "repo"
    repo.mkdir()
    git("init", "-q", cwd=repo)
    git("config", "user.email", "probe@example.com", cwd=repo)
    git("config", "user.name", "probe", cwd=repo)
    (repo / "x.txt").write_text("UNIQUE UNSAVED WORK\n", encoding="utf-8")
    git("add", "x.txt", cwd=repo)
    git("commit", "-qm", "never pushed", cwd=repo)
    return repo


def new_card(conn, title: str):
    tid = kb.create_task(conn, title=title, created_by="review-probe",
                         assignee="09-independent-reviewer")
    ws = kbw.resolve_workspace(kb.get_task(conn, tid))
    kbw.set_workspace_path(conn, tid, ws)
    return tid, ws


def events(conn, tid):
    return [r[0] for r in conn.execute(
        "SELECT kind FROM task_events WHERE task_id=? ORDER BY id", (tid,))]


def case_unreadable_dir(conn) -> dict:
    """Root-level user file + an unreadable subdirectory holding an unpushed repo."""
    tid, ws = new_card(conn, "unreadable intermediate dir")
    (ws / "notes.md").write_text("root-level user notes\n", encoding="utf-8")
    secret = ws / "secret"
    secret.mkdir()
    repo = make_repo(secret)
    os.chmod(secret, 0o000)
    try:
        scan = kbw._iter_scratch_repos(ws)
        reason = kbw._scratch_workspace_unsaved_reason(ws)
        done = kb.complete_task(conn, tid, result="done")
    finally:
        os.chmod(secret, 0o755)
    return {
        "iter_scratch_repos": [str(p) for p in scan[0]],
        "truncated_flag": scan[1],
        "unsaved_reason": None if reason is None else [str(reason[0]), reason[1]],
        "complete_ok": done,
        "workspace_root_exists": ws.exists(),
        "root_level_notes_exists": (ws / "notes.md").exists(),
        "unreadable_subtree_repo_file_exists": (repo / "x.txt").exists(),
        "events": events(conn, tid),
        "preserve_event_emitted": EVENT in events(conn, tid),
    }


def case_depth_cap(conn) -> dict:
    """Contrast: a repo below the depth cap is *preserved* (the declared contract)."""
    tid, ws = new_card(conn, "depth cap")
    deep = ws
    for i in range(kbw._SCRATCH_REPO_SCAN_MAX_DEPTH + 2):
        deep = deep / f"d{i}"
        deep.mkdir()
    make_repo(deep)
    reason = kbw._scratch_workspace_unsaved_reason(ws)
    kb.complete_task(conn, tid, result="done")
    return {
        "unsaved_reason": None if reason is None else [str(reason[0]), reason[1]],
        "workspace_root_exists": ws.exists(),
        "events": events(conn, tid),
    }


def case_clean(conn) -> dict:
    """A clean, fully pushed clone is still deleted (no disk leak for the normal case)."""
    root = Path(tempfile.mkdtemp(prefix="r896-origin-"))
    origin = root / "origin.git"
    seed = root / "seed"
    git("init", "--bare", "-q", str(origin), cwd=root)
    git("clone", "-q", str(origin), str(seed), cwd=root)
    git("config", "user.email", "p@e", cwd=seed)
    git("config", "user.name", "p", cwd=seed)
    (seed / "a.txt").write_text("a\n", encoding="utf-8")
    git("add", "a.txt", cwd=seed)
    git("commit", "-qm", "init", cwd=seed)
    git("push", "-q", "origin", "HEAD", cwd=seed)
    tid, ws = new_card(conn, "clean pushed")
    git("clone", "-q", str(origin), str(ws / "clone"), cwd=root)
    reason = kbw._scratch_workspace_unsaved_reason(ws)
    kb.complete_task(conn, tid, result="done")
    out = {
        "unsaved_reason": None if reason is None else [str(reason[0]), reason[1]],
        "workspace_exists_after": ws.exists(),
        "events": events(conn, tid),
    }
    shutil.rmtree(root, ignore_errors=True)
    return out


def case_gc_cost(conn) -> dict:
    """Cost of the protection: does each gc run re-emit a preserve event, and is the
    preserved directory ever reclaimed automatically?"""
    tid, ws = new_card(conn, "gc cost")
    repo = make_repo(ws)
    kb.complete_task(conn, tid, result="done")
    kb.archive_task(conn, tid)
    before = events(conn, tid).count(EVENT)
    runs = []
    for _ in range(2):
        rc = kanban_ops._cmd_gc(argparse.Namespace(event_retention_days=0, log_retention_days=0))
        runs.append({"rc": rc, "preserve_events": events(conn, tid).count(EVENT),
                     "dir_exists": repo.is_dir()})
    # Retention: does an aggressive event gc erase the provenance of a dir it keeps?
    with kbc.connect_closing() as c2:
        removed = kb.gc_events(c2, older_than_seconds=1)
    return {
        "preserve_events_after_completion_and_archive": before,
        "gc_runs": runs,
        "event_rows_removed_by_retention": removed,
        "events_after_retention": events(conn, tid),
        "dir_still_on_disk": repo.is_dir(),
    }


def main() -> int:
    kb.init_db()
    report: dict = {
        "hermes_home": _HOME, "hermes_kanban_home": _KBN,
        "workspaces_root": str(kb.workspaces_root()),
        "leaked_into_live_root": not str(kb.workspaces_root()).startswith(_KBN),
    }
    with kbc.connect() as conn:
        report["case_unreadable_dir"] = case_unreadable_dir(conn)
        report["case_depth_cap"] = case_depth_cap(conn)
        report["case_clean_pushed"] = case_clean(conn)
        report["case_gc_cost"] = case_gc_cost(conn)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    out = sys.argv[1] if len(sys.argv) > 1 else None
    if out:
        Path(out).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
