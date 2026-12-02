"""Same probe as reviewer_probe_mirror_extension_bypass, but importable root via ROOT env.

Used to run the identical scenario against the BASE revision (live checkout at 307a711dbe1ac)
so a pre-existing defect is not attributed to this change.
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.environ.get("ROOT", "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
sys.path.insert(0, ROOT)
from gateway import kanban_owner_mirror as mirror  # noqa: E402

tmp = Path(tempfile.mkdtemp())


class FakeTelegram:
    def __init__(self):
        self.documents = []

    async def send_document(self, chat_id, file_path, caption=None, **kw):
        self.documents.append((chat_id, Path(file_path).name))

    async def send_multiple_images(self, chat_id, images, metadata=None, **kw):
        from gateway.platforms.base import SendResult
        return SendResult(success=True)


adapter = FakeTelegram()
mirror.owner_telegram_chat_ids = getattr(mirror, "owner_telegram_chat_ids", lambda: ["125805788"])
if hasattr(mirror, "owner_telegram_chat_id"):
    mirror.owner_telegram_chat_id = lambda: "125805788"
mirror.owner_subject = lambda: ""
if hasattr(mirror, "owner_telegram_subscription_chats"):
    mirror.owner_telegram_subscription_chats = lambda **kw: []
if hasattr(mirror, "has_telegram_subscription"):
    mirror.has_telegram_subscription = lambda **kw: False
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


class NoAttach:
    """A source adapter without a native file transport (desktop local shape)."""


kwargs = dict(runner=Runner(), task=Task(), source_adapter=NoAttach(), source_platform="local",
              source_chat_id="local-x", event_payload={"artifacts": paths},
              board=None, journal=tmp / "d.log", notify_journal=tmp / "n.jsonl")
if "source_attachment_outcome" in mirror.mirror_final_artifacts.__code__.co_varnames:
    kwargs["source_attachment_outcome"] = "unconfirmed:1/1"
reason = asyncio.run(mirror.mirror_final_artifacts(**kwargs))
print("ROOT:", ROOT)
print("reason:", reason)
print("sent:", adapter.documents)
