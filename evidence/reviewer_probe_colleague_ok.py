"""Probe (reviewer): a successful attach to a COLLEAGUE suppresses the owner copy.

Source = telegram, upload succeeded to a colleague's chat (outcome delivered:1).
Question: does the owner still receive the final artifact?
"""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
from gateway import kanban_owner_mirror as mirror

tmp = Path(tempfile.mkdtemp())


class Tg:
    def __init__(self):
        self.documents = []

    async def send_document(self, chat_id, file_path, caption=None, **kw):
        self.documents.append((chat_id, Path(file_path).name))

    async def send_multiple_images(self, chat_id, images, metadata=None, **kw):
        from gateway.platforms.base import SendResult
        return SendResult(success=True)


adapter = Tg()
mirror.owner_telegram_chat_ids = lambda: ["125805788"]
mirror.owner_subject = lambda: ""
mirror.owner_telegram_subscription_chats = lambda **kw: []   # colleague sub only, no owner sub
mirror.already_mirrored = lambda task_id, journal=None: False


class Task:
    id = "t_probe_colleague_ok"
    title = "Инфографика СНО"


class Runner:
    adapters = {}

    def _authorization_adapter(self, platform, profile=None):
        return adapter


html = tmp / "report.html"
html.write_text("<html/>", encoding="utf-8")

for outcome in ("delivered:1", "unconfirmed:1/1", None):
    adapter.documents.clear()
    out = asyncio.run(mirror.mirror_final_artifacts(
        runner=Runner(), task=Task(), source_adapter=object(), source_platform="telegram",
        source_chat_id="320318064", event_payload={"artifacts": [str(html)]},
        board=None, journal=tmp / f"d-{outcome}.log", notify_journal=tmp / f"n-{outcome}.jsonl",
        source_attachment_outcome=outcome))
    print(f"outcome={str(outcome):16} -> returns {out!r:45} owner copies: {adapter.documents}")
