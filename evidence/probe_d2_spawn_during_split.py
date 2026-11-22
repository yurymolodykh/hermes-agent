"""Independent probe (Д-2, forward direction): a slow decomposer must NOT freeze the board.

Own probe, no reuse of the candidate's evidence. Process A runs one production ``dispatch_once``
whose split phase sleeps; the parent then runs a second tick with a ready card and a recording
``spawn_fn`` and measures how long the spawn takes. If the split phase sat under the single-writer
lock, the parent tick either skips (``skipped_locked``) or blocks for the whole sleep.

Reported: parent tick duration, whether it was skipped, and whether the card was spawned while the
split was still in flight.

Usage: python probe_d2_spawn_during_split.py --tree <dir> [--sleep 5]
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path


def isolate() -> Path:
    root = Path(tempfile.mkdtemp(prefix="spawnduringsplit-"))
    (root / ".hermes").mkdir()
    (root / ".hermes" / "config.yaml").write_text(
        "kanban:\n  failure_limit: 3\n  dispatch_interval_seconds: 60\n"
        "  auto_continue: true\n  auto_continue_max_splits: 3\n", encoding="utf-8")
    os.environ["HERMES_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_WORKSPACES_ROOT"] = str(root / "workspaces")
    for k in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_DELEGATED_CHILD_CONTEXT"):
        os.environ.pop(k, None)
    Path.home = lambda: root  # type: ignore[assignment]
    return root


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", required=True)
    ap.add_argument("--sleep", type=float, default=5.0)
    args = ap.parse_args()
    sys.path.insert(0, args.tree)
    root = isolate()

    from hermes_cli import kanban_auto_continue as kac
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    kbd._profile_exists_fn = lambda: (lambda name: True)
    kac.resolve_settings = lambda: kac.AutoContinueSettings(enabled=True, max_splits=3)
    kb.init_db()
    conn = kbc.connect()

    split_card = kb.create_task(conn, title="needs a split", assignee="w")
    ready_card = kb.create_task(conn, title="spawn me now", assignee="w")
    for tid in (split_card, ready_card):
        conn.execute("UPDATE tasks SET workspace_path = ? WHERE id = ?", (f"/tmp/ws/{tid}", tid))
    kb._append_event(conn, split_card, "auto_continued", {"reason": "timed_out", "attempt": 1})
    kb._append_event(conn, split_card, "auto_split_queued", {"generation": 1})
    conn.commit()
    assert kac.read_state(conn, split_card).split_pending

    def _slow_split(conn_, **_kw):
        time.sleep(args.sleep)  # health: allow HX013 -- the slow LLM is the condition under test
        return [split_card], []

    kbd._kac.run_split_phase = _slow_split

    pid = os.fork()
    if pid == 0:  # pragma: no cover - child: the long split
        try:
            c = kbc.connect()
            kbd.dispatch_once(c, spawn_fn=lambda *a, **k: None)
            c.close()
        finally:
            os._exit(0)
    time.sleep(0.6)  # let the child enter the decomposer

    spawned: list[str] = []
    t0 = time.monotonic()
    result = kbd.dispatch_once(conn, spawn_fn=lambda task, ws, **k: spawned.append(task.id))
    parent_seconds = time.monotonic() - t0
    in_flight = time.monotonic() - t0 < args.sleep
    os.waitpid(pid, 0)

    out = {
        "tree": args.tree,
        "decomposer_sleep": args.sleep,
        "parent_tick_seconds": round(parent_seconds, 2),
        "parent_skipped_locked": bool(getattr(result, "skipped_locked", False)),
        "parent_spawned": spawned,
        "spawned_while_split_in_flight": bool(spawned) and in_flight,
        "ready_card_status": conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (ready_card,)).fetchone()[0],
    }
    conn.close()
    for k, v in out.items():
        print(f"{k:32}: {v}")
    ok = bool(spawned) and in_flight and not out["parent_skipped_locked"]
    print("VERDICT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
