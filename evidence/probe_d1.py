"""Independent probe Д-1: does kanban.failure_limit reach the TIMEOUT and CRASH sweeps?

Own probe (written from the previous verdict's method, not copied from the candidate's
evidence). Three variants per path, exactly as the acceptance card lists them:

    A: config only                     -> effective_limit=3, source=dispatcher
    B: per-task max_retries=3          -> effective_limit=3, source=task
    C: dispatch_once(failure_limit=3)  -> effective_limit=3, source=dispatcher

plus a no-config run: behaviour must stay DEFAULT_FAILURE_LIMIT.

Usage: python probe_d1.py --tree <dir> [--no-config] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path


def bootstrap(configured_limit: int | None = 3) -> Path:
    root = Path(tempfile.mkdtemp(prefix="d1probe-"))
    (root / ".hermes").mkdir()
    cfg = root / ".hermes" / "config.yaml"
    if configured_limit is None:
        cfg.write_text("kanban:\n  max_spawn: 4\n", encoding="utf-8")
    else:
        cfg.write_text(f"kanban:\n  failure_limit: {configured_limit}\n", encoding="utf-8")
    os.environ["HERMES_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_WORKSPACES_ROOT"] = str(root / "workspaces")
    os.environ.pop("HERMES_KANBAN_DB", None)
    os.environ.pop("HERMES_KANBAN_BOARD", None)
    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    os.environ["HERMES_KANBAN_CRASH_GRACE_SECONDS"] = "0"
    Path.home = lambda: root  # type: ignore[assignment]
    return root


def load():
    from hermes_cli import kanban_auto_continue as kac
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd
    return kac, kb, kbc, kbd


def continued(kb, conn, tid):
    return [e.payload or {} for e in kb.list_events(conn, tid) if e.kind == "auto_continued"]


def timeout_path(kb, kbd, kac, conn, *, variant, per_task=None, dispatch_limit=None):
    kbd._worker_alive = lambda pid, started_at=None: True
    kbd._poll_worker_exit = lambda pid, started_at=None: True
    kbd._kill_fn = lambda signal_fn: (lambda pid, sig: None)
    tid = kb.create_task(conn, title=f"overrun {variant}", assignee="w", max_runtime_seconds=1)
    conn.execute("UPDATE tasks SET workspace_path = ? WHERE id = ?", (f"/tmp/ws/{tid}", tid))
    if per_task is not None:
        conn.execute("UPDATE tasks SET max_retries = ? WHERE id = ?", (per_task, tid))
    conn.commit()
    for attempt in (1, 2, 3):
        if attempt > 1:
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
            conn.commit()
        claimed = kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:w{attempt}")
        if claimed is None:
            break
        kbd._set_worker_pid(conn, tid, 700_000 + attempt, run_id=claimed.current_run_id)
        old = int(time.time()) - 30
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET started_at = ? WHERE id = ?", (old, tid))
            conn.execute(
                "UPDATE task_runs SET started_at = ? WHERE id = "
                "(SELECT current_run_id FROM tasks WHERE id = ?)", (old, tid))
        if dispatch_limit is None:
            from hermes_cli.kanban_ops import _kanban_failure_limit_setting, _resolve_failure_limit
            limit = _resolve_failure_limit(None, _kanban_failure_limit_setting())
            result = kb.DispatchResult()
            kbd._run_reclaim_phase(conn, result, stale_timeout_seconds=0,
                                   failure_limit=limit, reconcile_orphans=False, board=None)
        else:
            kbd.dispatch_once(conn, failure_limit=dispatch_limit, spawn_fn=lambda *a, **k: None)
        ev = continued(kb, conn, tid)
        if ev:
            return {"variant": variant, "path": "timeout", "effective_limit": ev[-1].get("effective_limit"),
                    "limit_source": ev[-1].get("limit_source"), "failures": ev[-1].get("failures"),
                    "kinds": [e.kind for e in kb.list_events(conn, tid)]}
    return {"variant": variant, "path": "timeout", "effective_limit": None,
            "limit_source": None, "failures": None, "note": "never tripped in 3 attempts"}


def crash_path(kb, kbd, kac, conn, *, variant, dispatch_limit=None, per_task=None):
    kbd._worker_alive = lambda pid, started_at=None: False
    kbd._poll_worker_exit = lambda pid, started_at=None: True
    tid = kb.create_task(conn, title=f"crash {variant}", assignee="w")
    conn.execute("UPDATE tasks SET max_runtime_seconds = NULL WHERE id = ?", (tid,))
    conn.execute("UPDATE tasks SET workspace_path = ? WHERE id = ?", (f"/tmp/ws/{tid}", tid))
    if per_task is not None:
        conn.execute("UPDATE tasks SET max_retries = ? WHERE id = ?", (per_task, tid))
    conn.commit()
    for attempt in (1, 2, 3):
        if attempt > 1:
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
            conn.commit()
        if kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:c{attempt}") is None:
            break
        kbd._set_worker_pid(conn, tid, 800_000 + attempt)
        if dispatch_limit is None:
            from hermes_cli.kanban_ops import _kanban_failure_limit_setting, _resolve_failure_limit
            limit = _resolve_failure_limit(None, _kanban_failure_limit_setting())
            result = kb.DispatchResult()
            kbd._run_reclaim_phase(conn, result, stale_timeout_seconds=0,
                                   failure_limit=limit, reconcile_orphans=False, board=None)
        else:
            kbd.dispatch_once(conn, failure_limit=dispatch_limit, spawn_fn=lambda *a, **k: None)
        ev = continued(kb, conn, tid)
        if ev:
            return {"variant": variant, "path": "crash", "effective_limit": ev[-1].get("effective_limit"),
                    "limit_source": ev[-1].get("limit_source"), "failures": ev[-1].get("failures")}
    return {"variant": variant, "path": "crash", "effective_limit": None,
            "limit_source": None, "failures": None, "note": "never tripped in 3 attempts"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", required=True)
    ap.add_argument("--no-config", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    sys.path.insert(0, args.tree)

    root = bootstrap(None if args.no_config else 3)
    kac, kb, kbc, kbd = load()
    kac.resolve_settings = lambda: kac.AutoContinueSettings(enabled=True, max_splits=2)
    expected = kbd.DEFAULT_FAILURE_LIMIT if args.no_config else 3
    kb.init_db()
    conn = kbc.connect()
    out = {"tree": args.tree, "temp_root": str(root), "expected": expected,
           "default_limit": kbd.DEFAULT_FAILURE_LIMIT,
           "configured": None if args.no_config else kbd.DEFAULT_FAILURE_LIMIT, "results": []}
    try:
        out["results"].append(timeout_path(kb, kbd, kac, conn, variant="A: config only"))
        out["results"].append(timeout_path(kb, kbd, kac, conn, variant="B: per-task max_retries=3",
                                           per_task=3))
        if not args.no_config:
            out["results"].append(timeout_path(kb, kbd, kac, conn,
                                               variant="C: dispatch_once(failure_limit=3)",
                                               dispatch_limit=3))
        out["results"].append(crash_path(kb, kbd, kac, conn, variant="A: config only"))
        if not args.no_config:
            out["results"].append(crash_path(kb, kbd, kac, conn,
                                             variant="C: dispatch_once(failure_limit=3)",
                                             dispatch_limit=3))
            out["results"].append(crash_path(kb, kbd, kac, conn,
                                             variant="B: per-task max_retries=3",
                                             per_task=3))
    finally:
        conn.close()

    if args.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
    else:
        print(f"tree={args.tree}")
        print(f"expected effective_limit = {expected} (DEFAULT_FAILURE_LIMIT={kbd.DEFAULT_FAILURE_LIMIT})")
        for r in out["results"]:
            print(f"  {r['path']:8s} {r['variant']:42s} -> effective_limit={r['effective_limit']} "
                  f"source={r['limit_source']} failures={r['failures']}")
    ok = all(r["effective_limit"] == expected for r in out["results"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
