"""A notice must land as a real comment row on the worker's card (read back), not just fire a callback."""
import json
import os
import sys
import tempfile
from pathlib import Path

WT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209")
sys.path.insert(0, str(WT))

tmp = Path(tempfile.mkdtemp(prefix="card-", dir=os.environ["TMPDIR"]))
os.environ["HERMES_KANBAN_HOME"] = str(tmp / "kanban")
(tmp / "kanban").mkdir(parents=True)
os.environ.pop("HERMES_KANBAN_DB", None)
os.environ.pop("HERMES_KANBAN_BOARD", None)

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
import tools.checkpoint_manager as cpm
from tools import checkpoint_notice

kbc.init_db()
conn = kbc.connect()
task_id = kb.create_task(conn, title="probe card", assignee="02-hermes-platform", created_by="reviewer")
os.environ["HERMES_KANBAN_TASK"] = task_id
checkpoint_notice._sent = set()

base = tmp / "checkpoints"
cpm.CHECKPOINT_BASE = base
work = tmp / "work"
work.mkdir()
(work / "a.txt").write_text("x\n", encoding="utf-8")

real = cpm._run_git


def fake(args, *rest, **kw):
    if list(args) == ["write-tree"]:
        return False, "", "injected write-tree refusal"
    return real(args, *rest, **kw)


cpm._run_git = fake
mgr = cpm.CheckpointManager(enabled=True)
assert mgr.ensure_checkpoint(str(work), "card probe") is False
cpm._run_git = real

rows = conn.execute("SELECT author, body FROM task_comments WHERE task_id = ?", (task_id,)).fetchall()
same = sum(1 for r in rows if "git write-tree" in (r["body"] or ""))
print(json.dumps({
    "task_id": task_id,
    "comments": [{"author": r["author"], "body": (r["body"] or "")[:120]} for r in rows],
    "notice_rows_naming_stage": same,
    "deduped_to_one": same == 1,
}, ensure_ascii=False, indent=1))
conn.close()
