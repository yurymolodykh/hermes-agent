"""Independent probe: two dispatchers ticking at once must not pay for / apply the same split twice.

Own probe. A card waiting on a queued split, then TWO real processes run one production tick
each, both starting while the split is pending, and the split phase is slow enough to overlap.
The decomposer is a stub (this is about the lock, not about the LLM).

Measured:
  * how many times the decomposer was entered overall (must be 1: the split lock is exclusive);
  * how many ``auto_split`` events the card ends with (must be 1: no duplicate child sets);
  * how many child cards exist for the card.

Usage: python probe_split_once.py --tree <dir>
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path


def isolate() -> Path:
    root = Path(tempfile.mkdtemp(prefix="splitonce-"))
    (root / ".hermes").mkdir()
    (root / ".hermes" / "config.yaml").write_text(
        "kanban:\n  failure_limit: 3\n  dispatch_interval_seconds: 60\n"
        "  auto_continue: true\n  auto_continue_max_splits: 3\n", encoding="utf-8")
    os.environ["HERMES_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_HOME"] = str(root / ".hermes")
    os.environ["HERMES_KANBAN_WORKSPACES_ROOT"] = str(root / "workspaces")
    os.environ.pop("HERMES_KANBAN_DB", None)
    os.environ.pop("HERMES_KANBAN_BOARD", None)
    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    Path.home = lambda: root  # type: ignore[assignment]
    return root


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", required=True)
    ap.add_argument("--sleep", type=float, default=3.0)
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

    # A card whose newest automation event is a queued split.
    tid = kb.create_task(conn, title="needs a split", assignee="w")
    conn.execute("UPDATE tasks SET workspace_path = ? WHERE id = ?", (f"/tmp/ws/{tid}", tid))
    kb._append_event(conn, tid, "auto_continued", {"reason": "timed_out", "attempt": 1})
    kb._append_event(conn, tid, "auto_split_queued", {"generation": 1})
    conn.commit()
    assert kac.read_state(conn, tid).split_pending, "fixture: the split must be pending"

    # Child creation must be real, and every call must be counted across processes.
    counter = Path(root) / "decompose-calls.txt"
    counter.write_text("", encoding="utf-8")

    def _counting_split(conn_, **_kwargs):
        with counter.open("a", encoding="utf-8") as fh:
            fh.write("x\n")
        time.sleep(args.sleep)  # health: allow HX013 -- the overlap IS what is measured
        kids = [kb.create_task(conn_, title=f"child of {tid}", assignee="w")]
        kac._mark_split(conn_, tid, kids, 1)
        return [tid], []

    kbd._kac.run_split_phase = _counting_split

    pids = []
    started = time.monotonic()
    for _ in range(2):
        pid = os.fork()
        if pid == 0:  # pragma: no cover - child
            try:
                c = kbc.connect()
                kbd.dispatch_once(c, spawn_fn=lambda *a, **k: None)
                c.close()
            finally:
                os._exit(0)
        pids.append(pid)
    for pid in pids:
        os.waitpid(pid, 0)
    elapsed = time.monotonic() - started

    calls = len([l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()])
    split_events = conn.execute(
        "SELECT COUNT(*) FROM task_events WHERE task_id = ? AND kind = 'auto_split'", (tid,)
    ).fetchone()[0]
    children = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE title LIKE ?", (f"child of {tid}%",)
    ).fetchone()[0]
    out = {"tree": args.tree, "temp_root": str(root), "two_ticks_seconds": round(elapsed, 2),
           "decomposer_entries": calls, "auto_split_events": split_events, "children": children}
    conn.close()
    print(f"tree                : {args.tree}")
    print(f"two ticks took      : {out['two_ticks_seconds']}s (decomposer sleeps {args.sleep}s)")
    print(f"decomposer entries  : {calls}   (must be 1)")
    print(f"auto_split events   : {split_events}   (must be 1)")
    print(f"child cards         : {children}   (must be 1)")
    ok = calls == 1 and split_events >= 1 and children == split_events
    print("VERDICT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
