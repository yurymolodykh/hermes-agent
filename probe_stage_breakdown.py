"""Breakdown of the critical section: which sub-step inside _take costs the time.

Usage: python probe_stage_breakdown.py <tree>
"""
import os
import sys
import time
import tempfile
from collections import defaultdict
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="cpstage-")
os.environ["HERMES_HOME"] = TMP
os.environ["HERMES_KANBAN_HOME"] = TMP + "/kb"

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

from tools import checkpoint_manager as cm

timings = defaultdict(float)
counts = defaultdict(int)
_orig_run_git = cm._run_git


def timed_run_git(args, *a, **kw):
    key = args[0] if args else "?"
    if key == "add":
        key = "add (" + ("pathspec-file" if any("pathspec-from-file" in x for x in args) else "plain") + ")"
    t0 = time.monotonic()
    try:
        return _orig_run_git(args, *a, **kw)
    finally:
        timings[key] += time.monotonic() - t0
        counts[key] += 1


cm._run_git = timed_run_git

tree = sys.argv[1] if len(sys.argv) > 1 else str(REPO)
mgr = cm.CheckpointManager(enabled=True, max_snapshots=20, max_total_size_mb=500,
                           max_file_size_mb=10)
t0 = time.monotonic()
ok = mgr.ensure_checkpoint(tree, "breakdown")
wall = time.monotonic() - t0
print(f"ensure_checkpoint ok={ok} wall={wall:.2f}s  tree={tree}")
total = sum(timings.values())
print(f"git inside section total={total:.2f}s ({100*total/wall:.0f}% of wall)")
for k, v in sorted(timings.items(), key=lambda kv: -kv[1]):
    print(f"  {k:28s} n={counts[k]:3d}  {v:7.2f}s")
