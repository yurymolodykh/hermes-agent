#!/usr/bin/env python3
"""Проба критерия 4 на ДЕСКТОПНОЙ карточке: не просачиваются ли служебные расширения.

Правило владельца (t_bb0b19fc): в личный Telegram идут ТОЛЬКО итоговые артефакты,
«без каких-то джейсонов, промежуточных скриптов на питоне». Политика
(`owner_delivery_policy`) покрывает платформу `telegram`; на карточке с `local`-подпиской
полезная нагрузка политикой не сужается, но зеркало всё равно шлёт файлы в Telegram.
Эта проба отвечает на вопрос: что фактически уходит в Telegram с десктопной карточки.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

HOME = Path(tempfile.mkdtemp(prefix="t_c608971e-c4-"))
(HOME / "config.yaml").write_text("{}\n", encoding="utf-8")
(HOME / ".env").write_text("", encoding="utf-8")
(HOME / "state.db").write_text("", encoding="utf-8")
(HOME / "logs").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(HOME)
for _var in ("HERMES_DELEGATED_CHILD_CONTEXT", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK",
             "HERMES_KANBAN_WORKSPACE", "HERMES_KANBAN_CLAIM_TTL_SECONDS"):
    os.environ.pop(_var, None)
os.environ["HERMES_KANBAN_DB"] = str(HOME / "kanban.db")
os.environ["HOME"] = str(HOME / "user")
Path(os.environ["HOME"]).mkdir(parents=True, exist_ok=True)

from gateway import kanban_owner_mirror as mirror  # noqa: E402
from gateway.config import GatewayConfig, Platform  # noqa: E402
from gateway.kanban_watchers_notifier import _KanbanNotification, _notifier_collect  # noqa: E402
from gateway.platforms.base import SendResult  # noqa: E402
from gateway.run import GatewayRunner  # noqa: E402
from hermes_cli import kanban_db as kb  # noqa: E402
from hermes_cli import kanban_db_connect as kbc  # noqa: E402
from hermes_cli import kanban_db_notify as kbn  # noqa: E402

OWNChat = "125805788"
SERVICE = (".py", ".json", ".md", ".sh", ".log", ".slice")


class DesktopAdapter:
    async def send(self, chat_id, text, metadata=None):
        pass

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        return SendResult(success=False, error="native file send unavailable")


class TelegramAdapter:
    def __init__(self):
        self.documents = []

    async def send(self, chat_id, text, metadata=None):
        pass

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        self.documents.append(file_path)
        return SendResult(success=True, message_id="1")

    async def send_multiple_images(self, chat_id, images, metadata=None, human_delay=0.0):
        for url, _cap in images:
            self.documents.append(url)
        return SendResult(success=True, message_id="2")


kb.init_db()
for _name in ("owner_telegram_chat_ids", "owner_telegram_chat_id"):
    if hasattr(mirror, _name):
        setattr(mirror, _name, (lambda: [OWNChat]) if _name.endswith("ids") else (lambda: OWNChat))
mirror.owner_subject = lambda: ""


def main() -> int:
    art = HOME / "report.html"
    art.write_text("<html>ok</html>", encoding="utf-8")
    svc = [HOME / f"side{s}" for s in SERVICE]
    for p in svc:
        p.write_text("x", encoding="utf-8")
    files = [art, *svc]

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="Инфографика СНО", assignee="02-hermes-platform")
        kbn.add_notify_sub(conn, task_id=task_id, platform="local", chat_id="local-f80f324f",
                           notifier_profile=None)
        kb.complete_task(conn, task_id, summary="готово",
                         metadata={"artifacts": [str(p) for p in files]})

    r = GatewayRunner.__new__(GatewayRunner)
    tg = TelegramAdapter()
    r.adapters = {Platform.LOCAL: DesktopAdapter(), Platform.TELEGRAM: tg}
    r._profile_adapters = {}
    r._primary_profile_name = "default"
    r._kanban_notifier_profile = "default"
    r._kanban_dispatcher_lock_handle = object()
    r._kanban_sub_fail_counts = {}
    r.config = GatewayConfig(multiplex_profiles=False, profile_routes=[])

    rows = _notifier_collect(r, kb, notifier_profile="default", gc_due=False, gc_retention_days=30)
    for row in rows:
        asyncio.run(_KanbanNotification(r, row, platform_cls=Platform, sub_fail_counts={}).deliver())

    sent = [Path(p).name for p in tg.documents]
    leaked = [n for n in sent if Path(n).suffix.lower() in SERVICE]
    print("task:", task_id)
    print("доставлено в Telegram:", sent)
    print("служебных файлов в Telegram:", leaked)
    jp = HOME / "logs" / "delivery-journal.log"
    if jp.exists():
        print("delivery-journal.log:")
        for line in jp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                print("  " + line)
    sp = HOME / "logs" / "delivery-policy-suppressed.log"
    if sp.exists():
        print("delivery-policy-suppressed.log:")
        for line in sp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                print("  " + line)
    print("\nКРИТЕРИЙ 4 (десктопная карточка):",
          "ПРОЙДЕНО" if not leaked else "НЕ ПРОЙДЕНО — служебные файлы ушли в Telegram")
    return 0 if not leaked else 1


if __name__ == "__main__":
    raise SystemExit(main())
