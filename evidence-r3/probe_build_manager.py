"""Equivalence of the round-2 refactor: build_manager + LockHygiene mixin vs the
round-1 shape (CheckpointManager(**kw) then notice_callback = notice)."""
import sys
from pathlib import Path

WT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209")
sys.path.insert(0, str(WT))

from tools.checkpoint_locks import LockHygiene, build_manager
from tools.checkpoint_manager import CheckpointManager

seen = []
m = build_manager(True, 7, 8, 9, notice=seen.append)
out = {
    "type": type(m).__name__,
    "is_manager": isinstance(m, CheckpointManager),
    "is_hygiene": isinstance(m, LockHygiene),
    "params": [m.enabled, m.max_snapshots, m.max_total_size_mb, m.max_file_size_mb],
    "notice_is_cb": m.notice_callback is seen.append,
    "has_state": all(hasattr(m, a) for a in
                     ("_last_failure", "_notified_failures", "released_locks", "_store_swept")),
}
m._notify("probe line")
out["notify_reaches_callback"] = seen == ["probe line"]
out["notify_dedupes"] = (m._notify("probe line"), seen)[1] == ["probe line"]
# a manager built without a notice hook must still work (tests / gateway callers)
plain = CheckpointManager(enabled=True)
out["plain_ok"] = plain.notice_callback is None and plain.lock_report()["released"] == []
# disable case: notices never fire when the manager is off
off = build_manager(False, notice=seen.append)
off._notify("off line")
out["off_notify_ignored"] = "off line" not in seen
print(out)
