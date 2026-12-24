"""Owner rule 24.12.2026: a card's artifacts reach the owner's chat only once the whole
connected component (document + acceptance + delivery cards) is closed.

While any other card of the card's connected component (``task_links`` in both directions —
children, parents, siblings) is still open, the closing card's artifacts are a working draft:
they must NOT be uploaded to the chat nor turned into a desktop ``::preview``/``MEDIA`` line.
The status ping stays, and the refusal is journalled in ``notify-delivery.jsonl`` as
``verdict=refused`` / ``reason=awaiting-acceptance`` / ``artifacts=<n>``. The terminal card of
the component (the last acceptance or the delivery card) delivers the accepted file as before.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gateway import kanban_owner_mirror as mirror
from gateway import kanban_watchers_notifier as kwn
from gateway.config import GatewayConfig, Platform
from gateway.kanban_watchers_notifier import _KanbanNotification, _notifier_collect
from gateway.run import GatewayRunner
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


class DesktopAdapter:
    """The desktop channel: chat messages only, no native attachment transport."""

    def __init__(self):
        self.sent = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    def extract_local_files(self, text):
        return [], text


class TelegramAdapter:
    """A real Telegram-shaped transport: records the attachments it was asked to send."""

    def __init__(self):
        self.sent = []
        self.documents = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        from gateway.platforms.base import SendResult

        self.documents.append({"chat_id": chat_id, "path": file_path, "caption": caption})
        return SendResult(success=True, message_id="1")

    async def send_multiple_images(self, chat_id, images, metadata=None, human_delay=0.0):
        from gateway.platforms.base import SendResult

        for url, _caption in images:
            self.documents.append({"chat_id": chat_id, "path": url})
        return SendResult(success=True, message_id="1")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(home / "kanban.db"))
    (home / "logs").mkdir(parents=True)
    kb.init_db()
    # The owner mirror reads the owner identity; pin it without touching a real ACL file.
    monkeypatch.setattr(mirror, "owner_telegram_chat_ids", lambda: ["125805788"])
    monkeypatch.setattr(mirror, "owner_subject", lambda: "")
    return home


class _SessionStore:
    def __init__(self):
        self.rows = []

    def append_to_transcript(self, session_id, message):
        self.rows.append((session_id, message))


def _runner(*, desktop=None, telegram=None):
    r = GatewayRunner.__new__(GatewayRunner)
    r.session_store = _SessionStore()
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


def _rows(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _tick(runner, notifier_profile="default"):
    rows = _notifier_collect(runner, kb, notifier_profile=notifier_profile, gc_due=False,
                             gc_retention_days=30)
    for row in rows:
        asyncio.run(_KanbanNotification(runner, row, platform_cls=Platform,
                                        sub_fail_counts={}).deliver())
    return rows


def _new_card(title: str, parents=(), origin=None) -> str:
    with kbc.connect() as conn:
        return kb.create_task(conn, title=title, assignee="02-hermes-platform",
                              parents=list(parents),
                              origin=origin or {"platform": "telegram", "chat_id": "125805788"})


def _close_card(task_id: str, summary: str = "закрыто") -> None:
    """Close via the real ``complete_task`` when the graph allows it, else stamp done directly."""
    with kbc.connect() as conn:
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready' WHERE id=? AND status='todo'", (task_id,))
        if kb.complete_task(conn, task_id, summary=summary):
            return
        # A card whose parent is not done blocks complete_task (dependency gate); the test sets
        # a closed peer directly to render "every peer closed" without inventing a verdict.
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='done' WHERE id=?", (task_id,))


def _subscribe_and_complete(task_id: str, artifacts: list[Path], chat_id: str = "125805788"):
    with kbc.connect() as conn:
        kbn.add_notify_sub(conn, task_id=task_id, platform="telegram", chat_id=chat_id,
                           notifier_profile=None)
        kb.complete_task(conn, task_id, summary="готово",
                         metadata={"artifacts": [str(p) for p in artifacts]})


def test_card_with_open_child_withholds_artifacts_and_journals_refusal(home):
    """Кейс (а): у карточки открытый ребёнок (приёмка) — артефакт не доставлен в чат,
    в notify-delivery.jsonl строка verdict=refused / reason=awaiting-acceptance / artifacts=1."""
    report = home / "report.md"
    report.write_text("# черновик отчёта\n", encoding="utf-8")

    doc = _new_card("Документ миссии")
    acceptance = _new_card("Приёмка документа", parents=[doc])
    _subscribe_and_complete(doc, [report])

    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    _tick(_runner(desktop=desktop, telegram=telegram))

    assert telegram.documents == [], "черновик не уходит владельцу, пока приёмка открыта"
    assert telegram.sent or desktop.sent, "уведомление о смене статуса остаётся"
    rows = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == doc]
    refused = [r for r in rows if r["verdict"] == "refused" and r["reason"] == "awaiting-acceptance"]
    assert refused, f"в журнале должна быть строка refused/awaiting-acceptance: {rows}"
    assert len(refused) == 1, f"отказ журналируется один раз на уведомление: {refused}"
    assert refused[0]["artifacts"] == 1

    with kbc.connect() as conn:
        assert conn.execute("SELECT status FROM tasks WHERE id=?", (acceptance,)).fetchone()[0] != "done"


def test_lone_card_without_links_still_delivers_its_artifact(home):
    """Кейс (б): одиночная карточка без связей доставляется как раньше."""
    report = home / "report.md"
    report.write_text("# итог\n", encoding="utf-8")

    doc = _new_card("Одиночная карточка")
    _subscribe_and_complete(doc, [report])

    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [d["path"] for d in telegram.documents] == [str(report)], (
        "одиночная карточка доставляется как раньше")
    rows = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == doc]
    assert not any(r["reason"] == "awaiting-acceptance" for r in rows)


def test_card_with_all_peers_closed_delivers_its_artifact(home):
    """Кейс (в): связанные карточки существуют, но все closed (done/archived) — подавления нет."""
    report = home / "report.md"
    report.write_text("# принятый итог\n", encoding="utf-8")

    parent = _new_card("Родительская карточка")
    _close_card(parent, "родитель закрыт")
    doc = _new_card("Документ", parents=[parent])
    acceptance = _new_card("Приёмка", parents=[doc])
    _close_card(acceptance, "приёмка закрыта, вердикт: принято")
    _subscribe_and_complete(doc, [report])

    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [d["path"] for d in telegram.documents] == [str(report)], (
        "все связанные карточки закрыты — артефакт доставляется")
    rows = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == doc]
    assert not any(r["reason"] == "awaiting-acceptance" for r in rows)


def test_two_parallel_acceptances_first_verdict_withheld_last_delivered(home):
    """Кейс (г): две параллельные приёмки одного документа: вердикт первой при открытой
    второй подавлен, вердикт последней доставлен."""
    report = home / "report.md"
    report.write_text("# отчёт\n", encoding="utf-8")

    doc = _new_card("Документ с двумя приёмками")
    acc1 = _new_card("Приёмка раздела 1", parents=[doc])
    acc2 = _new_card("Приёмка раздела 2", parents=[doc])

    # Документ закрылся первым при двух открытых приёмках — черновик не уходит.
    _subscribe_and_complete(doc, [report])
    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    runner = _runner(desktop=desktop, telegram=telegram)
    _tick(runner)
    assert telegram.documents == [], "документ при открытых приёмках не доставляется"

    # Первая приёмка закрывается при открытой второй — её вердикт ещё не финал.
    _subscribe_and_complete(acc1, [report])
    _tick(runner)
    assert telegram.documents == [], "вердикт первой приёмки при открытой второй подавлен"
    rows1 = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == acc1]
    assert any(r["verdict"] == "refused" and r["reason"] == "awaiting-acceptance" for r in rows1)

    # Последняя приёмка закрывается — компонент терминален, принятый файл уходит владельцу.
    _subscribe_and_complete(acc2, [report])
    _tick(runner)
    assert [d["path"] for d in telegram.documents] == [str(report)], (
        "вердикт последней приёмки доставлен")
    rows2 = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == acc2]
    assert not any(r["reason"] == "awaiting-acceptance" for r in rows2)


def test_terminal_delivery_card_child_of_all_acceptances_is_delivered(home):
    """Кейс (д): карточка-доставка (ребёнок всех приёмок) доставлена."""
    report = home / "report.md"
    report.write_text("# итог для владельца\n", encoding="utf-8")

    doc = _new_card("Документ")
    acc1 = _new_card("Приёмка 1", parents=[doc])
    acc2 = _new_card("Приёмка 2", parents=[doc])
    delivery = _new_card("Доставка владельцу", parents=[acc1, acc2])
    with kbc.connect() as conn:
        kb.complete_task(conn, doc, summary="документ готов")
        kb.complete_task(conn, acc1, summary="приёмка 1: принято")
        kb.complete_task(conn, acc2, summary="приёмка 2: принято")
    _subscribe_and_complete(delivery, [report])

    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [d["path"] for d in telegram.documents] == [str(report)], (
        "терминальная карточка-доставка доставляет принятый файл")
    rows = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == delivery]
    assert not any(r["reason"] == "awaiting-acceptance" for r in rows)


def test_passive_desktop_row_withholds_preview_directive_while_peer_open():
    """Десктопный passive-ряд: ::preview/MEDIA-строка и имена артефактов не выводятся, пока
    открыт член компонента; текст статуса остаётся."""
    from types import SimpleNamespace

    from gateway.owner_delivery_policy import CLASS_FINAL_ARTIFACT, OwnerDeliveryConfig

    note = kwn._KanbanNotification.__new__(kwn._KanbanNotification)
    ev = SimpleNamespace(id=1, kind="completed",
                         payload={"summary": "готово: отчёт собран",
                                  "artifacts": ["/tmp/report.md"]})
    note.d = {"events": [ev], "categories": {1: (CLASS_FINAL_ARTIFACT, "test")},
              "owner_policy": None}
    note.categories = note.d["categories"]
    note.task_id = "t_test"
    note.task = SimpleNamespace(session_id="local-session", result="итог", assignee="01-orchestrator")
    note.title = "карточка"
    note.board_slug = "default"
    note.sub = {"task_id": "t_test", "chat_id": "local-session", "platform": "local"}
    note.platform_str = "local"
    note.runner = SimpleNamespace(session_store=None)
    note.owner_policy = OwnerDeliveryConfig(enabled=False)
    note.policy_active = True

    text = note._passive_final_text(withhold_artifacts=True)
    assert "report.md" not in text, "имя артефакта не попадает в пассивный ряд черновика"
    assert "::preview" not in text and "MEDIA:" not in text, (
        "десктопная директива артефакта подавляется, пока открыт член компонента")
    assert "t_test" in text, "строка статуса остаётся"
