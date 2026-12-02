"""Probe (reviewer): dedup by RECIPIENT — colleague's telegram sub must not suppress the owner's copy."""
import asyncio, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
from gateway import kanban_owner_mirror as mirror

tmp = Path(tempfile.mkdtemp())
home = tmp / ".hermes"
(home / "logs").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(home)
os.environ["HERMES_KANBAN_HOME"] = str(home)
for v in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_DELEGATED_CHILD_CONTEXT"):
    os.environ.pop(v, None)
class Tg:
    def __init__(self): self.documents = []
    async def send_document(self, chat_id, file_path, caption=None, **kw):
        self.documents.append((chat_id, Path(file_path).name, caption))
    async def send_multiple_images(self, chat_id, images, metadata=None, **kw):
        from gateway.platforms.base import SendResult
        return SendResult(success=True)

adapter = Tg()
mirror.owner_telegram_chat_ids = lambda: ["125805788"]
mirror.owner_subject = lambda: ""
mirror.already_mirrored = lambda task_id, journal=None: False

class Task: id = "t_probe_colleague"; title = "T"
class Runner:
    adapters = {}
    def _authorization_adapter(self, platform, profile=None): return adapter

html = tmp / "report.html"; html.write_text("<html/>", encoding="utf-8")

# owner_telegram_subscription_chats returns [] for a colleague's chat — simulate the real
# function over a real subscription row instead of patching, to prove the predicate.
from hermes_cli import kanban_db as kb, kanban_db_connect as kbc, kanban_db_notify as kbn
kb.init_db()
stamps = mirror.owner_identity_stamps()
with kbc.connect() as conn:
    tid = kb.create_task(conn, title="T", assignee="x")
    kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="320318064")
class Task2: id = tid; title = "T"
print("owner stamps:", sorted(stamps))
print("owner chats on this card:", mirror.owner_telegram_subscription_chats(board=None, task_id=tid))
reason = asyncio.run(mirror.mirror_final_artifacts(
    runner=Runner(), task=Task2(), source_adapter=object(), source_platform="local",
    source_chat_id="local-x", event_payload={"artifacts": [str(html)]},
    board=None, journal=tmp/"d.log", notify_journal=tmp/"n.jsonl",
    source_profile=None, source_attachment_outcome="unconfirmed:1/1"))
print("reason:", reason)
print("sent:", adapter.documents)
