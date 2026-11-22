"""Does an unexpected (non-OSError) probe exception escape the startup sweep?

The round-1 snapshot guarded the holder probe with ``except Exception``; the rebuilt branch
narrows it to ``except ImportError`` / ``except OSError``.  ``ensure_checkpoint`` calls
``_sweep_index_locks_once()`` BEFORE its own ``try`` block, so any escaping exception
would violate "ensure_checkpoint never raises".
"""
import os
import sys
import tempfile
from pathlib import Path

WT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209")
sys.path.insert(0, str(WT))

import tools.checkpoint_manager as cpm
import tools.checkpoint_locks as clk
import hermes_cli._early_recovery as er

base = Path(tempfile.mkdtemp(prefix="esc-", dir=os.environ["TMPDIR"])) / "checkpoints"
cpm.CHECKPOINT_BASE = base
work = Path(tempfile.mkdtemp(prefix="escw-", dir=os.environ["TMPDIR"]))
(work / "a.txt").write_text("x\n", encoding="utf-8")

# seed a store with an indexes/ dir and one aged dead lock so the sweep actually probes
store = cpm._store_path(base)
(store / "indexes").mkdir(parents=True, exist_ok=True)
lock = store / "indexes" / "dead.lock"
lock.write_bytes(b"")
import time
old = time.time() - 7200
os.utime(lock, (old, old))

mgr = cpm.CheckpointManager(enabled=True)
notes = []
mgr.notice_callback = notes.append

real = er._held_open
er._held_open = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom from probe"))
try:
    taken = mgr.ensure_checkpoint(str(work), "escape")
    outcome = {"raised": None, "taken": taken}
except BaseException as exc:
    outcome = {"raised": f"{type(exc).__name__}: {exc}"}
finally:
    er._held_open = real

outcome["lock_still_present"] = lock.exists()
outcome["notices"] = notes
print(outcome)
