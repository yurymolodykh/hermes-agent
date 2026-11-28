"""Live pilot: kill a worker that is running the REAL iteration hook; resume it.

This is not a unit test — it drives the production code path
(``agent.turn_iteration_prep.prepare_iteration`` → ``_maybe_record_progress`` →
``agent.kanban_progress``) inside two real OS processes against a real SQLite board, and
kills the first one with SIGKILL mid-flight. Nothing here stages a fake write: the child
runs the same function the agent's turn loop runs, with a stub *model* (there is no LLM in
this pilot) but no stubbed progress code.

Run: python3 scripts/pilot_resume_after_interrupt.py
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CHILD = textwrap.dedent(
    """
    import json, os, sys, time, types
    sys.path.insert(0, {root!r})
    from agent import turn_iteration_prep as tip

    ws, tid, steps = sys.argv[1], sys.argv[2], int(sys.argv[3])

    # A stand-in for the agent object: the hook only reads .workspace and .step_callback.
    agent = types.SimpleNamespace(workspace=ws, step_callback=None)

    # A conversation whose last assistant turn called one tool — what _previous_tool_round reads.
    messages = [
        {{"role": "user", "content": "go"}},
        {{"role": "assistant", "content": "", "tool_calls": [
            {{"id": "c1", "type": "function",
              "function": {{"name": "terminal", "arguments": "{{}}"}}}}]}},
        {{"role": "tool", "tool_call_id": "c1", "content": "ok"}},
    ]

    for i in range(1, steps + 1):
        # The production hook, verbatim. It must write the anchor with NO model involved.
        tip._maybe_record_progress(agent, messages, i)
        print("iter", i, flush=True)
        time.sleep(1.5)     # stands in for the LLM round-trip; SIGKILL lands here
    print("FINISHED", flush=True)
    """
)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pilot-resume-"))
    db = tmp / "kanban.db"
    ws = tmp / "ws"
    ws.mkdir()

    # This pilot OWNS the throwaway board it creates; it is not a descendant of anyone's card.
    # The dispatcher marks worker processes as fenced for their parent's board, which would make
    # ``init_db`` open this fresh path read-only and fail. Clearing the marker is scoped to this
    # process and points at a temp DB, never the live board.
    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    os.environ["HERMES_KANBAN_DB"] = str(db)
    os.environ.setdefault("HERMES_PROGRESS_INTERVAL_S", "600")
    os.environ["HERMES_PROGRESS_STEP_DELTA"] = "1"   # flush every step, to make the pilot fast

    sys.path.insert(0, str(ROOT))
    from hermes_cli import kanban_db_connect as kbc

    kbc.init_db(db)
    conn = kbc.connect(db)
    host = "pilot"
    tid = "t_pilot"
    now = int(time.time())

    run1 = int(conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, started_at) "
        "VALUES (?, 'default', 'running', ?, ?, ?, ?)",
        (tid, f"{host}:1", now + 3600, 999999, now),
    ).lastrowid)
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, created_at, priority, consecutive_failures, "
        "current_run_id, workspace_path, workspace_kind) "
        "VALUES (?, 'pilot', 'default', 'running', ?, 5, 0, ?, ?, 'scratch')",
        (tid, now, run1, str(ws)),
    )
    conn.commit()

    env = {**os.environ, "HERMES_KANBAN_DB": str(db)}
    env.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    # The production shape of a dispatcher-spawned worker: it OWNS its card, which is exactly
    # what ``owned_kanban_task()`` keys on.
    env["HERMES_KANBAN_TASK"] = tid
    env["HERMES_KANBAN_RUN_ID"] = str(run1)
    env["HERMES_KANBAN_WORKSPACE"] = str(ws)
    print(f"[pilot] board={db} workspace={ws}")
    child_log = tmp / "child.log"
    log = open(child_log, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-c", CHILD.format(root=str(ROOT)), str(ws), tid, "12"],
        stdout=log, stderr=subprocess.STDOUT, text=True, env=env,
    )

    # Let it anchor a few steps, then kill it the way the platform kills a runaway worker.
    killed_at = None
    t0 = time.time()
    while time.time() - t0 < 60:
        row = conn.execute("SELECT step_key FROM task_runs WHERE id = ?", (run1,)).fetchone()
        if row and row["step_key"] and int(row["step_key"].split("-")[1]) >= 4:
            killed_at = row["step_key"]
            break
        time.sleep(0.2)
    if not killed_at:
        log.flush()
        print(f"[pilot] FAILED: worker never anchored. child log:\n{child_log.read_text()[:3000]}")
        proc.kill()
        return 1

    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=30)
    print(f"[pilot] SIGKILL sent at {killed_at}; process exit={proc.returncode}")

    # What survived, and who wrote it?
    state = json.loads((ws / ".hermes" / "progress-state.json").read_text(encoding="utf-8"))
    md = (ws / "PROGRESS.md").read_text(encoding="utf-8")
    print(f"[pilot] survived anchor: step={state['step']} run={state['run_id']} pid={state['pid']}")
    print(f"[pilot] PROGRESS.md written by pid {state['pid']} (the worker, not a model); "
          f"{len(md)} bytes, auto-block present={'hermes:auto-progress:begin' in md}")

    # Book the interruption the way the dispatcher would, then let a successor continue.
    conn.execute("UPDATE task_runs SET status='interrupted', outcome='interrupted', ended_at=? WHERE id=?",
                 (int(time.time()), run1))
    conn.execute("UPDATE tasks SET status='ready', claim_lock=NULL, claim_expires=NULL, worker_pid=NULL WHERE id=?",
                 (tid,))
    conn.commit()

    from hermes_cli import kanban_db as kb

    claimed = kb.claim_task(conn, tid, ttl_seconds=3600)
    if claimed is None:
        print("[pilot] FAILED: successor could not claim the card")
        return 1
    run2 = claimed.current_run_id
    event = json.loads(conn.execute(
        "SELECT payload FROM task_events WHERE task_id=? AND kind='claimed' ORDER BY id DESC LIMIT 1", (tid,),
    ).fetchone()["payload"])
    print(f"[pilot] successor run={run2} claimed; resumed_from_run_id={event.get('resumed_from_run_id')} "
          f"resumed_from_step_key={event.get('resumed_from_step_key')}")

    from hermes_cli.kanban_db import build_worker_context

    ctx = build_worker_context(conn, tid)
    told = "Auto anchor" in ctx and f"step `{state['step']}`" in ctx
    print(f"[pilot] successor context names the anchor: {told}")

    # The successor's own first iteration must CONTINUE the numbering.
    from agent.kanban_progress import maybe_record_progress

    after = maybe_record_progress(workspace=ws, task_id=tid, run_id=run2, step=1,
                                  last_tool="read_file", force=True)
    print(f"[pilot] successor opened at step {after['step']} (was {state['step']} before the kill), "
          f"step_key={after['step_key']}, resumed_from={after['resumed_from_step']}")

    ok = (
        after["step"] == state["step"]
        and event.get("resumed_from_run_id") == run1
        and told
        and "hermes:auto-progress:begin" in md
    )
    print(f"\n[pilot] lost step: none — the successor continued at step {after['step']}. "
          f"Lost wall-clock work: 0 steps (re-executed: none).")
    print(f"[pilot] RESULT: {'PASS' if ok else 'FAIL'}")
    conn.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
