"""Independent probe: the terminal-worker reaper must never signal a live worker.

Own probe (written here, not copied from the candidate's evidence). Builds a throwaway
board and two REAL worker processes — one alive, one exited — with closed run rows whose
grace window has passed, then calls the PRODUCT entry point ``reap_terminal_workers``.

  LIVE  -> no signal may be sent, no ``terminal_worker_reaped`` event, evidence kept.
  DEAD  -> evidence (worker_pid/worker_started_at) retired, still no signal.

Also records the two things the fix promised not to touch: the value of
TERMINAL_WORKER_REAP_GRACE_SECONDS and whether reclaim's own logic mentions it.

Usage: python probe_reaper.py --tree <dir>
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def isolate() -> Path:
    root = Path(tempfile.mkdtemp(prefix="reaper-"))
    (root / ".hermes").mkdir()
    (root / ".hermes" / "config.yaml").write_text("kanban:\n  max_spawn: 4\n", encoding="utf-8")
    os.environ["HERMES_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_WORKSPACES_ROOT"] = str(root / "workspaces")
    os.environ.pop("HERMES_KANBAN_DB", None)
    os.environ.pop("HERMES_KANBAN_BOARD", None)
    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    Path.home = lambda: root  # type: ignore[assignment]
    return root


def sleeper():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    time.sleep(0.2)
    return p


def stop(p):
    if p.poll() is None:
        p.kill()
    p.wait()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", required=True)
    args = ap.parse_args()
    sys.path.insert(0, args.tree)
    root = isolate()

    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    kb.init_db()
    conn = kbc.connect()
    grace = kbd.TERMINAL_WORKER_REAP_GRACE_SECONDS
    out = {"tree": args.tree, "temp_root": str(root), "grace_seconds": grace}

    def closed_card(proc) -> tuple[str, str]:
        tid = kb.create_task(conn, title="finished", assignee="coder")
        kb.claim_task(conn, tid, claimer=kb._claimer_id())
        run_id = kb._current_run_id(conn, tid)
        kbd._set_worker_pid(conn, tid, proc.pid)
        assert kb.complete_task(conn, tid, result="done", expected_run_id=run_id) is True
        conn.execute("UPDATE task_runs SET ended_at = ended_at - ? WHERE id = ?", (600, run_id))
        conn.commit()
        return tid, run_id

    def row(run_id):
        r = conn.execute("SELECT worker_pid, worker_started_at FROM task_runs WHERE id = ?",
                         (run_id,)).fetchone()
        return dict(r) if r is not None else None

    def events(tid):
        return [r["kind"] for r in conn.execute(
            "SELECT kind FROM task_events WHERE task_id = ?", (tid,))]

    live = sleeper()
    dead = sleeper()
    try:
        live_tid, live_run = closed_card(live)
        dead_tid, dead_run = closed_card(dead)
        stop(dead)  # the second worker has now exited

        out["before"] = {"live_row": row(live_run), "live_alive": live.poll() is None,
                         "dead_row": row(dead_run), "dead_alive": dead.poll() is None}
        reported = kbd.reap_terminal_workers(conn)
        out["after"] = {
            "reported_reaped": reported,
            "live_row": row(live_run), "live_alive": live.poll() is None,
            "live_events": events(live_tid),
            "dead_row": row(dead_run),
        }
    finally:
        stop(live)
        stop(dead)

    import inspect
    for name in ("_run_reclaim_phase", "_terminate_reclaimed_worker", "_worker_survived_termination"):
        fn = getattr(kbd, name, None)
        out[name] = None if fn is None else len(inspect.getsource(fn).splitlines())
    reclaim_src = inspect.getsource(kbd._run_reclaim_phase)
    out["reclaim_mentions_grace"] = "TERMINAL_WORKER_REAP_GRACE_SECONDS" in reclaim_src
    out["reclaim_lines"] = len(reclaim_src.splitlines())
    out["reclaim_calls_reaper"] = "reap_terminal_workers" in reclaim_src
    conn.close()

    print(f"tree                     : {args.tree}")
    print(f"TERMINAL_WORKER_REAP_GRACE_SECONDS = {grace}")
    print(f"before: live_row={out['before']['live_row']} alive={out['before']['live_alive']}")
    print(f"before: dead_row={out['before']['dead_row']} alive={out['before']['dead_alive']}")
    print(f"reaped reported          : {out['after']['reported_reaped']}")
    print(f"after : live_row={out['after']['live_row']} alive={out['after']['live_alive']}")
    print(f"after : live_events={out['after']['live_events']}")
    print(f"after : dead_row={out['after']['dead_row']}")
    print(f"reclaim mentions grace   : {out['reclaim_mentions_grace']} ({out['reclaim_lines']} lines)")
    ok = (
        out["after"]["live_alive"] is True
        and out["after"]["live_row"] == out["before"]["live_row"]
        and "terminal_worker_reaped" not in out["after"]["live_events"]
        and out["after"]["dead_row"]["worker_pid"] is None
        and out["after"]["dead_row"]["worker_started_at"] is None
        and out["after"]["reported_reaped"] == []
    )
    print("VERDICT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
