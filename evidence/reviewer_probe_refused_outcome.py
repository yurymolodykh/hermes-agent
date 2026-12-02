"""Probe (reviewer): a REFUSED source attachment must not silence the owner mirror."""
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
mirror.owner_telegram_subscription_chats = lambda **kw: []
mirror.already_mirrored = lambda task_id, journal=None: False


class Task:
    id = "t_probe_refused"
    title = "Инфографика СНО"


class Runner:
    adapters = {}

    def _authorization_adapter(self, platform, profile=None):
        return adapter


html = tmp / "report.html"
html.write_text("<html/>", encoding="utf-8")

for outcome in ("refused:recipient-not-on-card; materials-not-shared", "no-artifacts"):
    out = asyncio.run(mirror.mirror_final_artifacts(
        runner=Runner(), task=Task(), source_adapter=object(), source_platform="local",
        source_chat_id="local-x", event_payload={"artifacts": [str(html)]},
        board=None, journal=tmp / f"{outcome[:8]}-d.log",
        notify_journal=tmp / f"{outcome[:8]}-n.jsonl",
        source_profile=None, source_attachment_outcome=outcome))
    print(f"outcome={outcome!r:60} -> mirror returned {out!r}, sent={adapter.documents}")
