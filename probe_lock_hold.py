"""Measure how long store_lock is held and which stage inside it costs the time.

Usage: python probe_lock_hold.py <tree> [<tree2> ...]
Uses a temp HERMES_HOME so no live profile store is touched.
"""
import os
import sys
import time
import tempfile
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="cplock-")
os.environ["HERMES_HOME"] = TMP
os.environ["HERMES_KANBAN_HOME"] = TMP + "/kb"

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

from tools import checkpoint_pruning as cp
from tools import checkpoint_manager as cm

# --- instrument store_lock: record acquire/release per call site -------------
_orig_store_lock = cp.store_lock
events = []


class _Timer:
    def __init__(self, site):
        self.site = site
        self.t0 = None
        self.t1 = None


def patched_store_lock(base):
    import traceback
    frame = traceback.extract_stack()[-3]
    site = f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
    t = _Timer(site)
    events.append(t)
    gen = _orig_store_lock(base)
    class Ctx:
        def __enter__(self):
            t.t0 = time.monotonic()
            return gen.__enter__()
        def __exit__(self, *a):
            t.t1 = time.monotonic()
            return gen.__exit__(*a)
    return Ctx()


cp.store_lock = patched_store_lock
cm.store_lock = patched_store_lock  # late imports inside functions read module attr

# --- instrument _take stages via _run_git timing ----------------------------
# _git call wrappers are not needed: we measure _take sub-steps by patching names.

def measure(tree: str, label: str):
    mgr = cm.CheckpointManager(enabled=True, max_snapshots=20, max_total_size_mb=500,
                               max_file_size_mb=10)
    for i in range(2):
        events.clear()
        t0 = time.monotonic()
        ok = mgr.ensure_checkpoint(tree, f"probe {label} #{i}")
        wall = time.monotonic() - t0
        held = sum((e.t1 - e.t0) for e in events if e.t0 and e.t1)
        sites = [f"{e.site}={e.t1-e.t0:.2f}s" for e in events if e.t0 and e.t1]
        print(f"[{label} #{i}] ok={ok} wall={wall:.2f}s lock_held_total={held:.2f}s sites={sites}")
        print(f"    failure={mgr._last_failure}")


if __name__ == "__main__":
    trees = sys.argv[1:] or [str(REPO)]
    for t in trees:
        measure(t, Path(t).name)
    print("HERMES_HOME(temp) =", TMP)
