"""Probe: does the owner mirror inherit the service-extension gate for a DESKTOP card?

The owner policy covers only ``telegram``. On a ``local`` subscription the payload is not
narrowed, so the mirror (which sends to the owner's Telegram) may push ``.py``/``.json``
service files there — the rule t_bb0b19fc exists to prevent.
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")

import pytest

tmp = Path(tempfile.mkdtemp())
(home := tmp / ".hermes").mkdir()
(home / "logs").mkdir()
os.environ["HERMES_HOME"] = str(home)
os.environ.pop("HERMES_KANBAN_DB", None)
os.environ.pop("HERMES_KANBAN_BOARD", None)
os.environ["HERMES_KANBAN_HOME"] = str(home)

from gateway import kanban_owner_mirror as mirror
from gateway.config import GatewayConfig, Platform
from gateway.kanban_watchers_notifier import _KanbanNotification, _notifier_collect
from gateway.run import GatewayRunner
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn

kb.init_db()

class DesktopAdapter:
    def __init__(self):
        self.sent = []
    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})
    def extract_local_files(self, text):
        return [], text

class TelegramAdapter:
    def __init__(self):
        self.sent = []
        self.documents = []
    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})
    def extract_local_files(self, text):
        return [], text
    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        self.documents.append({"chat_id": chat_id, "path": file_path, "caption": caption})
    async def send_multiple_images(self, chat_id, images, metadata=None, human_delay=0.0):
        from gateway.platforms.base import SendResult
        for url, _cap in images:
            self.documents.append({"chat_id": chat_id, "path": url, "caption": _cap})
        return SendResult(success=True, message_id="1")

runner = GatewayRunner.__new__(GatewayRunner)
runner.adapters = {Platform.LOCAL: DesktopAdapter(), Platform.TELEGRAM: TelegramAdapter()}
runner._profile_adapters = {}
runner._primary_profile_name = "default"
runner._kanban_notifier_profile = "default"
runner._kanban_dispatcher_lock_handle = object()
runner._kanban_sub_fail_counts = {}
runner.config = GatewayConfig(multiplex_profiles=False, profile_routes=[])

mirror.owner_telegram_chat_ids = lambda: ["125805788"]
mirror.owner_subject = lambda: ""

artifacts = []
for name, body in [("report.html", "<html/>"), ("tool.py", "print(1)"),
                   ("data.json", "{}"), ("notes.md", "# notes")]:
    p = home / name
    p.write_text(body, encoding="utf-8")
    artifacts.append(str(p))

with kbc.connect() as conn:
    tid = kb.create_task(conn, title="Инфографика СНО", assignee="02-hermes-platform")
    kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id="local-f80f324f",
                       notifier_profile=None)
    kb.complete_task(conn, tid, summary="готово", metadata={"artifacts": artifacts})

rows = _notifier_collect(runner, kb, notifier_profile="default", gc_due=False, gc_retention_days=30)
for row in rows:
    asyncio.run(_KanbanNotification(runner, row, platform_cls=Platform, sub_fail_counts={}).deliver())

print("task:", tid)
print("desktop ping:", len(runner.adapters[Platform.LOCAL].sent))
print("telegram documents:")
for d in runner.adapters[Platform.TELEGRAM].documents:
    print("  ", Path(d["path"]).name, "| caption:", repr(d["caption"]))
print("delivery journal:")
j = home / "logs" / "delivery-journal.log"
print(j.read_text(encoding="utf-8") if j.exists() else "(none)")
