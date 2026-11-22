"""Is the narrowed `except OSError` reachable with a *config* input (not an injected stub)?"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

WT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209")
PY = "/home/hermes/.hermes/installs/019d0d114d22b7e6/environments/4831fa747fdf4be5bdbe97803c50d69e/venv/bin/python"

code = r'''
import os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, %r)
import tools.checkpoint_manager as cpm
base = Path(tempfile.mkdtemp(dir=os.environ["TMPDIR"])) / "checkpoints"
cpm.CHECKPOINT_BASE = base
work = Path(tempfile.mkdtemp(dir=os.environ["TMPDIR"]))
(work / "a.txt").write_text("x\n", encoding="utf-8")
store = cpm._store_path(base)
(store / "indexes").mkdir(parents=True, exist_ok=True)
lock = store / "indexes" / "dead.lock"
lock.write_bytes(b"")
old = time.time() - 7200
os.utime(lock, (old, old))
mgr = cpm.CheckpointManager(enabled=True)
try:
    r = mgr.ensure_checkpoint(str(work), "env probe")
    print("RESULT ok", r, "lock_present", lock.exists())
except BaseException as exc:
    print("RESULT raised", type(exc).__name__, exc)
''' % str(WT)

for envvar, val in (("HERMES_CHECKPOINT_LOCK_MIN_AGE_SECONDS", "abc"),
                    ("HERMES_CHECKPOINT_LOCK_MIN_AGE", "abc"),
                    ("HERMES_CHECKPOINT_LOCK_AGE_SECONDS", "abc")):
    env = dict(os.environ)
    env.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    env[envvar] = val
    env["TMPDIR"] = os.environ["TMPDIR"]
    env["PYTHONPATH"] = "/home/hermes/t72venv/lib/python3.14/site-packages"
    p = subprocess.run([PY, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    print(envvar, "->", (p.stdout.strip().splitlines() or ["<no output>"])[-1], "|", p.stderr.strip().splitlines()[-1:] )
