"""The owner-chat mirror: a card's report also lands in the chat the owner works in.

Owner rule 2026-12-11 («отчёты в Telegram и в тот чат, где работаю»). The notifier keeps
delivering to the subscription's own chat; this mirror adds a second copy in the freshest live
local-surface chat. What must hold:

* the report reaches the owner chat when the subscription points somewhere else;
* nothing is written when the subscription IS that chat (no double bubble);
* the address rule accepts ``gui`` chats — the desktop app's surface — not only ``local``
  (the 11.12 blind spot: 28 gui sessions, not one service message ever);
* a mirror failure never escapes into the delivery tick.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from gateway.kanban_watchers_notifier import _KanbanNotification


def _notification(chat_id: str, *, diagnostic: bool = False) -> _KanbanNotification:
    n = object.__new__(_KanbanNotification)
    n.sub = {"task_id": "t_mirror01", "platform": "telegram", "chat_id": chat_id}
    n.task_id = "t_mirror01"
    n.sub_profile = ""
    n.wake_diagnostic = diagnostic
    n.runner = object()
    return n


def _capture(monkeypatch, sink):
    from gateway import wake

    async def _fake(runner, *, text, session_id, notify_category="result"):
        sink.append({"session_id": session_id, "text": text, "category": notify_category})

    monkeypatch.setattr(wake, "persist_kanban_passive_delivery", _fake)


def test_report_is_mirrored_into_the_owner_chat(monkeypatch):
    sink = []
    _capture(monkeypatch, sink)
    n = _notification("125805788")
    monkeypatch.setattr(n, "_owner_live_chat", lambda: "local-owner-chat")
    asyncio.run(n._mirror_to_owner_chat("Задача завершена"))
    assert sink == [{"session_id": "local-owner-chat", "text": "Задача завершена", "category": "result"}]


def test_no_second_copy_when_the_subscription_is_that_chat(monkeypatch):
    sink = []
    _capture(monkeypatch, sink)
    n = _notification("local-owner-chat")
    monkeypatch.setattr(n, "_owner_live_chat", lambda: "local-owner-chat")
    asyncio.run(n._mirror_to_owner_chat("Задача завершена"))
    assert sink == []


def test_empty_text_is_never_written(monkeypatch):
    sink = []
    _capture(monkeypatch, sink)
    n = _notification("125805788")
    monkeypatch.setattr(n, "_owner_live_chat", lambda: "local-owner-chat")
    asyncio.run(n._mirror_to_owner_chat("   "))
    assert sink == []


def test_a_failing_mirror_never_raises(monkeypatch):
    from gateway import wake

    async def _boom(runner, *, text, session_id, notify_category="result"):
        raise RuntimeError("no session store")

    monkeypatch.setattr(wake, "persist_kanban_passive_delivery", _boom)
    n = _notification("125805788")
    monkeypatch.setattr(n, "_owner_live_chat", lambda: "local-owner-chat")
    asyncio.run(n._mirror_to_owner_chat("Задача завершена"))  # must not raise


@pytest.mark.parametrize("source", ["local", "gui", "tui", "cli", "desktop"])
def test_address_rule_sees_every_local_surface(tmp_path, monkeypatch, source):
    """The freshest live chat wins whatever the app called the surface."""
    home = tmp_path / ".hermes"
    home.mkdir()
    db = sqlite3.connect(home / "state.db")
    db.execute(
        "CREATE TABLE sessions (id TEXT, source TEXT, ended_at REAL, archived INTEGER,"
        " chat_type TEXT, last_activity_at REAL)")
    db.execute("INSERT INTO sessions VALUES ('local-old', 'local', NULL, 0, NULL, 100)")
    db.execute("INSERT INTO sessions VALUES (?, ?, NULL, 0, NULL, 900)",
               (f"{source}-new", source))
    db.execute("INSERT INTO sessions VALUES ('local-dead', 'local', 5.0, 0, NULL, 9999)")
    db.execute("INSERT INTO sessions VALUES ('local-arch', 'local', NULL, 1, NULL, 9998)")
    db.commit()
    db.close()

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(home))
    n = _notification("125805788")
    assert n._owner_live_chat() == f"{source}-new"
