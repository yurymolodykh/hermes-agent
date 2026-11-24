"""Two-process live proof: a holder keeps the store lock, a taker snapshots through it.

Runs against a temp HERMES_HOME so no live profile store is touched.

Usage: python probe_two_process.py [--purpose snapshot|restore]
Prints a timestamped log of both processes and the measured wait.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent
TMP = tempfile.mkdtemp(prefix="cptwo-")
ENV = {**os.environ, "HERMES_HOME": TMP, "PYTHONPATH": str(REPO), "PYTHONUNBUFFERED": "1"}
sys.path.insert(0, str(REPO))

HOLDER = r'''
import sys, time
from pathlib import Path
from tools.checkpoint_pruning import store_lock
base = Path(sys.argv[1]); hold = float(sys.argv[2])
t0 = time.time()
with store_lock(base):
    print(f"{time.time()-t0:7.3f} HOLDER acquired lock on {base}", flush=True)
    time.sleep(hold)
    print(f"{time.time()-t0:7.3f} HOLDER releasing after {hold:.1f}s", flush=True)
'''

TAKER = r'''
import sys, time, logging
from pathlib import Path
logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
from tools import checkpoint_manager as cm
cm.CHECKPOINT_BASE = Path(sys.argv[1])
t0 = time.time()
mgr = cm.CheckpointManager(enabled=True, max_snapshots=10, max_total_size_mb=0)
taken = mgr.ensure_checkpoint(sys.argv[2], "taker through holder lock")
print(f"{time.time()-t0:7.3f} TAKER ensure_checkpoint -> {taken}  failure={mgr._last_failure}", flush=True)
sys.exit(0 if taken else 3)
'''

if __name__ == "__main__":
    hold = float(sys.argv[1]) if len(sys.argv) > 1 else 12.0
    base = Path(TMP) / "checkpoints"
    store = base / "store"
    store.mkdir(parents=True, exist_ok=True)
    project = Path(TMP) / "project"
    project.mkdir()
    for i in range(300):
        (project / f"f{i:03d}.txt").write_text("x" * 200, encoding="utf-8")

    t_start = time.time()
    holder = subprocess.Popen([sys.executable, "-u", "-c", HOLDER, str(base), str(hold)],
                              env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    # Wait until the holder really holds the lock (independent probe, not a sleep guess).
    taker = None
    for line in holder.stdout:
        print(line.rstrip())
        if "acquired lock" in line:
            print(f"{time.time()-t_start:7.3f} MAIN holder confirmed locked; starting taker", flush=True)
            taker = subprocess.Popen([sys.executable, "-u", "-c", TAKER, str(base), str(project)],
                                     env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            break
    assert taker is not None, "holder never acquired"
    t_wait = time.time()
    out, _ = taker.communicate(timeout=600)
    print(out.rstrip())
    print(f"{time.time()-t_wait:7.3f} TAKER finished (rc={taker.returncode})", flush=True)
    rest, _ = holder.communicate(timeout=120)
    print(rest.rstrip())
    print(f"\nTOTAL wall={time.time()-t_start:.2f}s  holder_hold={hold:.1f}s  taker_rc={taker.returncode}")
    sys.exit(0 if taker.returncode == 0 else 1)
