"""Probe: mirror_final_artifacts with the payload a LOCAL subscription actually passes.

On a ``local`` subscription ``policy_active`` is False (owner policy covers only telegram),
so ``_policy_artifact_payload`` never narrows the set. The mirror then forwards that raw set
to the owner's Telegram. This probe calls the mirror directly with such a payload.
"""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")

tmp = Path(tempfile.mkdtemp())
from gateway import kanban_owner_mirror as mirror

class FakeTelegram:
    platform = None
    def __init__(self):
        self.documents = []
    async def send_document(self, chat_id, file_path, caption=None, **kw):
        self.documents.append((chat_id, Path(file_path).name, caption))
    async def send_multiple_images(self, chat_id, images, metadata=None, **kw):
        from gateway.platforms.base import SendResult
        return SendResult(success=True)

adapter = FakeTelegram()
mirror.owner_telegram_chat_ids = lambda: ["125805788"]
mirror.owner_subject = lambda: ""
mirror.owner_telegram_subscription_chats = lambda *, board, task_id: []
mirror.already_mirrored = lambda task_id, journal=None: False

paths = []
for name, body in [("report.html", "<html/>"), ("tool.py", "print(1)"),
                   ("data.json", "{}"), ("notes.md", "# notes")]:
    p = tmp / name
    p.write_text(body, encoding="utf-8")
    paths.append(str(p))

class Task:
    id = "t_probe_ext_gate"
    title = "Инфографика СНО"

class Runner:
    adapters = {}
    def _authorization_adapter(self, platform, profile=None):
        return adapter

payload = {"artifacts": paths}
reason = asyncio.run(mirror.mirror_final_artifacts(
    runner=Runner(), task=Task(), source_adapter=object(), source_platform="local",
    source_chat_id="local-f80f324f", event_payload=payload,
    board=None, journal=tmp / "delivery-journal.log",
    notify_journal=tmp / "notify-delivery.jsonl",
    source_profile=None, source_attachment_outcome="unconfirmed:1/1",
))
print("reason:", reason)
print("sent to owner telegram:")
for chat, name, cap in adapter.documents:
    print("  ", name, "| caption:", repr(cap))
