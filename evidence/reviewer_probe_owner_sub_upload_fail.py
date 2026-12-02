"""Reviewer: owner IS subscribed and THEIR upload failed (unconfirmed). Is the file rescued?"""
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
# The OWNER holds a telegram subscription on this card (the common case: 40/44 live cards).
mirror.owner_telegram_subscription_chats = lambda **kw: ["125805788"]
mirror.already_mirrored = lambda task_id, journal=None: False


class Task:
    id = "t_probe_owner_sub_fail"
    title = "Инфографика СНО"


class Runner:
    adapters = {}

    def _authorization_adapter(self, platform, profile=None):
        return adapter


html = tmp / "report.html"
html.write_text("<html/>", encoding="utf-8")

for outcome in ("unconfirmed:1/1; report.html: upload failed", "error:adapter exploded", "delivered:1"):
    adapter.documents.clear()
    j = tmp / f"j-{outcome[:12]}.log"
    out = asyncio.run(mirror.mirror_final_artifacts(
        runner=Runner(), task=Task(), source_adapter=object(), source_platform="telegram",
        source_chat_id="125805788", event_payload={"artifacts": [str(html)]},
        board=None, journal=j, notify_journal=tmp / "n.jsonl",
        source_attachment_outcome=outcome))
    jrows = j.read_text(encoding="utf-8").strip() if j.exists() else "(no journal)"
    print(f"outcome={outcome[:32]:34} -> {out!r:48} sent={adapter.documents}")
    print(f"     journal: {jrows[:200]}")
