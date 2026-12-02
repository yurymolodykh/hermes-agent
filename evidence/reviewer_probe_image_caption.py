"""Probe: does an IMAGE-only card deliverable carry the card id in the caption (criterion 6)?"""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
from gateway import kanban_owner_mirror as mirror

tmp = Path(tempfile.mkdtemp())

class FakeTelegram:
    def __init__(self):
        self.images = []
    async def send_document(self, chat_id, file_path, caption=None, **kw):
        pass
    async def send_multiple_images(self, chat_id, images, metadata=None, **kw):
        from gateway.platforms.base import SendResult
        self.images.extend(images)
        return SendResult(success=True)

adapter = FakeTelegram()
mirror.owner_telegram_chat_ids = lambda: ["125805788"]
mirror.owner_subject = lambda: ""
mirror.owner_telegram_subscription_chats = lambda *, board, task_id: []
mirror.already_mirrored = lambda task_id, journal=None: False

png = tmp / "infographic.png"
png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)

class Task:
    id = "t_probe_img"
    title = "Инфографика СНО"

class Runner:
    adapters = {}
    def _authorization_adapter(self, platform, profile=None):
        return adapter

reason = asyncio.run(mirror.mirror_final_artifacts(
    runner=Runner(), task=Task(), source_adapter=object(), source_platform="local",
    source_chat_id="local-x", event_payload={"artifacts": [str(png)]},
    board=None, journal=tmp / "d.log", notify_journal=tmp / "n.jsonl",
    source_profile=None, source_attachment_outcome="unconfirmed:1/1",
))
print("reason:", reason)
print("images sent as (url, alt/caption):", adapter.images)
