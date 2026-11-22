"""Does the *notice* path still never raise? Round-1 wrapped the checkpoint_notice import
inside the try; the branch hoisted it above the try.  Two reachable consequences:
(a) _notify raises ImportError, (b) ensure_checkpoint's own except-handler calls _notify again.
"""
import os
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, "/var/tmp/wt-review")

# Make `from tools.checkpoint_notice import post_worker_notice` fail the way a broken
# install would: the module exists but lacks the symbol.
import tools.checkpoint_notice as real_notice  # noqa: E402
stub = types.ModuleType("tools.checkpoint_notice")
stub.__dict__["__all__"] = []
sys.modules["tools.checkpoint_notice"] = stub

import tools.checkpoint_manager as cpm  # noqa: E402

base = Path(tempfile.mkdtemp(prefix="ng-", dir=os.environ["TMPDIR"])) / "checkpoints"
cpm.CHECKPOINT_BASE = base
work = Path(tempfile.mkdtemp(prefix="ngw-", dir=os.environ["TMPDIR"]))
(work / "a.txt").write_text("x\n", encoding="utf-8")
store = cpm._store_path(base)
(store / "indexes").mkdir(parents=True, exist_ok=True)

mgr = cpm.CheckpointManager(enabled=True)
out = {}

# (a) direct _notify
try:
    mgr._notify("direct")
    out["notify_direct"] = "no raise"
except BaseException as exc:
    out["notify_direct"] = f"{type(exc).__name__}: {exc}"

# (b) full ensure_checkpoint with an injected stage failure (so the except/failure path runs)
mgr2 = cpm.CheckpointManager(enabled=True)
orig = cpm._run_git


def boom(args, *rest, **kw):
    if list(args)[:1] in (["write-tree"],):
        return False, "", "injected"
    return orig(args, *rest, **kw)


cpm._run_git = boom
try:
    taken = mgr2.ensure_checkpoint(str(work), "notice-guard probe")
    out["ensure_checkpoint"] = f"returned {taken}"
except BaseException as exc:
    out["ensure_checkpoint"] = f"{type(exc).__name__}: {exc}"
finally:
    cpm._run_git = orig
    sys.modules["tools.checkpoint_notice"] = real_notice

out["last_failure"] = (mgr2.lock_report() or {}).get("last_failure", {}).get("stage")
print(out)
