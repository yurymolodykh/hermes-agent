"""Can a *realistic* (not injected) input make the holder probe raise a non-OSError?

If yes, the narrowed `except OSError` in tools/checkpoint_locks._holder is a live defect.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

WT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209")
sys.path.insert(0, str(WT))

from tools.checkpoint_locks import sweep_index_locks

out = {}


def case(name, build):
    root = Path(tempfile.mkdtemp(prefix=f"edge-{name}-", dir=os.environ["TMPDIR"]))
    store = root / "store"
    (store / "indexes").mkdir(parents=True)
    try:
        build(store / "indexes", root)
        res = sweep_index_locks(store, journal=False)
        out[name] = {"ok": True, "scanned": res.scanned,
                     "removed": len(res.removed), "kept": [d.reason for d in res.kept]}
    except BaseException as exc:
        out[name] = {"raised": f"{type(exc).__name__}: {exc}"}


def aged(p: Path) -> Path:
    stamp = time.time() - 7200
    os.utime(p, (stamp, stamp), follow_symlinks=False)
    return p


def broken_symlink(indexes, root):
    link = indexes / "abc.lock"
    link.symlink_to(indexes / "does-not-exist")
    aged(link)


def dir_named_lock(indexes, root):
    (indexes / "dirlock.lock").mkdir()


def weird_name(indexes, root):
    p = indexes / "a b\tc«.lock"
    p.write_bytes(b"")
    aged(p)


def fifo_lock(indexes, root):
    os.mkfifo(indexes / "fifo.lock")


def unreadable_indexes(indexes, root):
    p = indexes / "x.lock"
    p.write_bytes(b"")
    aged(p)
    os.chmod(indexes, 0o300)


for name, fn in (("broken_symlink", broken_symlink), ("dir_named_lock", dir_named_lock),
                 ("weird_name", weird_name), ("fifo_lock", fifo_lock),
                 ("unreadable_indexes", unreadable_indexes)):
    case(name, fn)

print(out)
