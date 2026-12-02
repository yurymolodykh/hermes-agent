#!/usr/bin/env python3
"""Приёмочная проба t_c608971e: пять контрольных прогонов на РЕАЛЬНОМ пути нотификатора.

Гоняет `_notifier_collect` → `_KanbanNotification.deliver()` в изолированном HERMES_HOME
(временный каталог, настоящая sqlite-БД канбана), с адаптерами, которые записывают
фактические вызовы `send` / `send_document`, и печатает выдержки из
`delivery-journal.log` / `notify-delivery.jsonl` / `delivery-policy-suppressed.log`
по каждому пункту приёмки:

  A  десктопная карточка с итоговым .html → файл уходит владельцу в Telegram
  B  карточка из Telegram → ровно одна копия файла (зеркало не дублирует)
  C  негатив: адаптер возвращает SendResult(success=False) → строка с причиной, не тишина
  D  правило владельца: служебные расширения не доставляются (.py/.json/.md), пишутся в suppressed
  E  десктопный канал: своя нотификация доходит, файл из него не потерян (зеркало добирает)

Запуск из дерева карточки:
    PYTHONPATH=. python3 evidence/t_c608971e/probe_acceptance_5.py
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

HOME = Path(tempfile.mkdtemp(prefix="t_c608971e-accept-"))
(HOME / "config.yaml").write_text("{}\n", encoding="utf-8")
(HOME / ".env").write_text("", encoding="utf-8")
(HOME / "state.db").write_text("", encoding="utf-8")
(HOME / "logs").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(HOME)
# The card worker itself runs as a fenced kanban descendant; the probe owns its own board,
# so the fence marker must not follow it into this throwaway home.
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


class DesktopAdapter:
    """Десктопный канал в живом виде (`LocalSessionAdapter`): текст уходит в чат, а
    `send_document` отвечает НЕуспехом — именно так 28.11 терялись файлы (t_3829933f:
    ``[Local] send_document fallback: native file send unavailable``)."""

    def __init__(self):
        self.sent, self.documents = [], []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        # The real desktop channel cannot attach: the fallback returns a failed SendResult.
        return SendResult(success=False, error="native file send unavailable")


class TelegramAdapter:
    """Телеграм-транспорт: пишет фактически отправленные документы (как живой send_document)."""

    def __init__(self, fail=False):
        self.sent, self.documents, self.fail = [], [], fail

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        if self.fail:
            return SendResult(success=False, error="bot was blocked by the user")
        self.documents.append({"chat_id": chat_id, "path": file_path, "caption": caption})
        return SendResult(success=True, message_id="42")

    async def send_multiple_images(self, chat_id, images, metadata=None, human_delay=0.0):
        for url, _cap in images:
            self.documents.append({"chat_id": chat_id, "path": url})
        return SendResult(success=True, message_id="43")


kb.init_db()


def runner(*, desktop=None, telegram=None):
    r = GatewayRunner.__new__(GatewayRunner)
    r.adapters = {}
    if desktop is not None:
        r.adapters[Platform.LOCAL] = desktop
    if telegram is not None:
        r.adapters[Platform.TELEGRAM] = telegram
    r._profile_adapters = {}
    r._primary_profile_name = "default"
    r._kanban_notifier_profile = "default"
    r._kanban_dispatcher_lock_handle = object()
    r._kanban_sub_fail_counts = {}
    r.config = GatewayConfig(multiplex_profiles=False, profile_routes=[])
    return r


def card(sub_platform, chat_id, artifacts, title="Инфографика СНО"):
    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title=title, assignee="02-hermes-platform")
        kbn.add_notify_sub(conn, task_id=task_id, platform=sub_platform, chat_id=chat_id,
                           notifier_profile=None)
        kb.complete_task(conn, task_id, summary="готово",
                         metadata={"artifacts": [str(a) for a in artifacts]})
    return task_id


def tick(r):
    rows = _notifier_collect(r, kb, notifier_profile="default", gc_due=False, gc_retention_days=30)
    for row in rows:
        asyncio.run(_KanbanNotification(r, row, platform_cls=Platform, sub_fail_counts={}).deliver())
    return rows


def rows(name):
    p = HOME / "logs" / name
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def show(title, items):
    print(f"\n### {title}")
    if not items:
        print("  (нет записей)")
    for it in items:
        print("  " + json.dumps(it, ensure_ascii=False))


def main() -> int:
    # Both spellings: the pre-fix module exposes the singular resolver, the fix adds the
    # plural one. Patching both keeps the RED run comparing behaviour, not symbol names.
    for _name in ("owner_telegram_chat_ids", "owner_telegram_chat_id"):
        if hasattr(mirror, _name):
            setattr(mirror, _name, (lambda: [OWNChat]) if _name.endswith("ids") else (lambda: OWNChat))
    mirror.owner_subject = lambda: ""
    results = {}

    # --- A: десктопная карточка -------------------------------------------------
    art_a = HOME / "sno-infographic.html"
    art_a.write_text("<html>СНО</html>", encoding="utf-8")
    task_a = card("local", "local-f80f324f", [art_a])
    desk, tg = DesktopAdapter(), TelegramAdapter()
    tick(runner(desktop=desk, telegram=tg))
    j = [r for r in rows("delivery-journal.log") if r.get("task_id") == task_a]
    show(f"A: десктопная карточка {task_a} → владелец в Telegram", j)
    print("  documents:", json.dumps(tg.documents, ensure_ascii=False))
    print("  desktop notify sent:", bool(desk.sent))
    ok_a = (len(tg.documents) == 1 and tg.documents[0]["path"] == str(art_a)
            and tg.documents[0]["chat_id"] == OWNChat
            and any(r["reason"].startswith("owner-mirror:delivered") for r in j)
            and bool(desk.sent))
    results["A"] = ok_a

    # --- B: карточка из Telegram ------------------------------------------------
    art_b = HOME / "card-b.html"
    art_b.write_text("<html>B</html>", encoding="utf-8")
    task_b = card("telegram", OWNChat, [art_b], title="Инфографика из Telegram")
    desk_b, tg_b = DesktopAdapter(), TelegramAdapter()
    tick(runner(desktop=desk_b, telegram=tg_b))
    jb = [r for r in rows("delivery-journal.log") if r.get("task_id") == task_b]
    show(f"B: карточка из Telegram {task_b} → ровно одна копия", jb)
    print("  documents:", json.dumps(tg_b.documents, ensure_ascii=False))
    ok_b = (len(tg_b.documents) == 1
            and not any(r["reason"].startswith("owner-mirror:delivered") for r in jb))
    results["B"] = ok_b

    # --- C: негатив (недоставка) ------------------------------------------------
    art_c = HOME / "card-c.html"
    art_c.write_text("<html>C</html>", encoding="utf-8")
    task_c = card("local", "local-f80f324f", [art_c], title="Инфографика C")
    tick(runner(desktop=DesktopAdapter(), telegram=TelegramAdapter(fail=True)))
    jc = [r for r in rows("delivery-journal.log") if r.get("task_id") == task_c]
    nc = [r for r in rows("notify-delivery.jsonl") if r.get("task_id") == task_c]
    show(f"C: неудачная отправка {task_c} → причина в журнале", jc + nc)
    ok_c = (any("owner-mirror:failed" in r.get("reason", "") for r in jc + nc)
            and any("bot was blocked by the user" in r.get("reason", "") for r in jc + nc))
    results["C"] = ok_c

    # --- D: правило владельца — служебные расширения ---------------------------
    svc = [HOME / "tool.py", HOME / "data.json", HOME / "notes.md"]
    for p in svc:
        p.write_text("x", encoding="utf-8")
    task_d = card("telegram", OWNChat, svc, title="Служебные файлы")
    tg_d = TelegramAdapter()
    tick(runner(desktop=DesktopAdapter(), telegram=tg_d))
    jd = [r for r in rows("delivery-journal.log") if r.get("task_id") == task_d]
    sd = [r for r in rows("delivery-policy-suppressed.log") if r.get("task_id") == task_d]
    show(f"D: служебные расширения {task_d} → не доставлены, причина записана", jd + sd)
    print("  documents:", json.dumps(tg_d.documents, ensure_ascii=False))
    ok_d = (tg_d.documents == []
            and {r["reason"] for r in sd} == {"service:extension:.py", "service:extension:.json",
                                              "service:extension:.md"})
    results["D"] = ok_d

    # --- E: десктопный канал не сломан -----------------------------------------
    art_e = HOME / "card-e.html"
    art_e.write_text("<html>E</html>", encoding="utf-8")
    task_e = card("local", "local-f80f324f", [art_e], title="Десктоп E")
    desk_e, tg_e = DesktopAdapter(), TelegramAdapter()
    tick(runner(desktop=desk_e, telegram=tg_e))
    show(f"E: десктопный канал {task_e} — текст в чат + файл владельцу", [
        r for r in rows("delivery-journal.log") if r.get("task_id") == task_e])
    print("  desktop notify sent:", json.dumps(desk_e.sent, ensure_ascii=False)[:200])
    ok_e = (bool(desk_e.sent) and len(tg_e.documents) == 1
            and tg_e.documents[0]["path"] == str(art_e))
    results["E"] = ok_e

    print("\n=== ИТОГ")
    for k in "ABCDE":
        print(f"  {k}: {'ПРОЙДЕНО' if results[k] else 'НЕ ПРОЙДЕНО'}")
    print("  HERMES_HOME =", HOME)
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
