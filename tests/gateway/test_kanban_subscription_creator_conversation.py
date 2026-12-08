"""Подписка на карточку привязывается к беседе-создателю и не достаётся чужой беседе.

Регрессия t_f3475ae2. Два сценария приёмки:
  1. Создание карточки в беседе A даёт РОВНО ОДНУ подписку на A
     (платформа + id беседы + режим доставки).
  2. `/kanban show` и инструменты просмотра из беседы B НЕ добавляют строку
     в подписки: запрос по базе до и после — с одинаковым результатом.
Плюс: повторное обращение из другой беседы идемпотентно — вторая подписка не пишется.

Механизм, который этот тест закрепляет: подписка создаётся ТОЛЬКО в момент
создания карточки (в беседе-создателе); просмотр/показ/упоминание подписку не
создаёт ни на одной из трёх поверхностей: gateway `/kanban`, tools и CLI.
"""
import json

import pytest


def _plain_source(**kw):
    """Namespace-источник события, как в соседних gateway-тестах."""
    from types import SimpleNamespace
    return SimpleNamespace(**kw)


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Изолированный HERMES_HOME + отдельная kanban.db (никаких живых данных)."""
    import os
    from pathlib import Path
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "kanban.db"))
    for var in ("HERMES_KANBAN_TASK", "HERMES_SESSION_PLATFORM", "HERMES_SESSION_CHAT_ID",
                "HERMES_SESSION_THREAD_ID", "HERMES_SESSION_ID", "HERMES_SESSION_KEY"):
        monkeypatch.delenv(var, raising=False)
    from hermes_cli import kanban_db as kb
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    return home


def _subs(conn, task_id=None):
    from hermes_cli import kanban_db_notify as kbn
    if task_id is None:
        return kbn.list_notify_subs(conn)
    return kbn.list_notify_subs(conn, task_id)


def _row_keys(subs):
    """(platform, chat_id, thread_id) кортежи — канон «карточка+чат»."""
    return [(s["platform"], s["chat_id"], s["thread_id"] or "") for s in subs]


@pytest.mark.asyncio
async def test_gateway_show_from_foreign_chat_does_not_add_subscription(kanban_home):
    """Критерий 1 + 2 на gateway-поверхности:

    `/kanban create "задача"` из беседы A -> ровно одна подписка на A.
    `/kanban show <id>` и из беседы A, и из чужой беседы B -> подписка остаётся
    одна (на A), строка для B не появляется (запрос по базе до == после).
    """
    from gateway.run import GatewayRunner
    from gateway.config import Platform
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc

    runner = object.__new__(GatewayRunner)
    runner._owns_kanban_dispatcher_lock = lambda: True
    runner._kanban_notifier_profile = "default"

    # --- создание из беседы A (DM-диалог на telegram) ---
    source_a = _plain_source(
        platform=Platform.TELEGRAM, chat_id="chatA", chat_type="dm",
        thread_id=None, user_id="uA", user_id_alt=None,
    )
    event_a = _plain_source(
        text='/kanban create "карточка в беседе A" --assignee alice',
        source=source_a, message_id="1", reply_to_message_id=None,
    )
    out = await GatewayRunner._handle_kanban_command(runner, event_a)
    assert "subscribed" in out.lower()

    with kbc.connect() as conn:
        subs_after_create = _subs(conn)
        tasks = kb.list_tasks(conn)
    topic_id = tasks[0].id
    # AC2: ровно одна подписка, на беседу создателя A.
    assert len(subs_after_create) == 1
    assert subs_after_create[0]["platform"] == "telegram"
    assert subs_after_create[0]["chat_id"] == "chatA"
    assert subs_after_create[0]["delivery_mode"] == "notify+wake"

    # --- просмотр из той же беседы A ---
    event_a_show = _plain_source(
        text=f"/kanban show {topic_id}", source=source_a, message_id="2",
        reply_to_message_id=None,
    )
    await GatewayRunner._handle_kanban_command(runner, event_a_show)
    with kbc.connect() as conn:
        before = _row_keys(_subs(conn))

    # --- просмотр из ЧУЖОЙ беседы B ---
    source_b = _plain_source(
        platform=Platform.TELEGRAM, chat_id="chatB", chat_type="dm",
        thread_id=None, user_id="uB", user_id_alt=None,
    )
    event_b_show = _plain_source(
        text=f"/kanban show {topic_id}", source=source_b, message_id="3",
        reply_to_message_id=None,
    )
    await GatewayRunner._handle_kanban_command(runner, event_b_show)
    # повторное обращение из B — идемпотентность
    await GatewayRunner._handle_kanban_command(runner, _plain_source(
        text="/kanban list", source=source_b, message_id="4", reply_to_message_id=None,
    ))

    with kbc.connect() as conn:
        after = _row_keys(_subs(conn))
        rows = _subs(conn)

    # AC1: запрос по базе до и после — одинаковый (ни одна строка не добавлена).
    assert after == before
    assert after == [("telegram", "chatA", "")]
    assert all(s["chat_id"] == "chatA" for s in rows)


def test_tools_show_from_foreign_chat_does_not_add_subscription(kanban_home):
    """Критерий 1 на tools-поверхности (tools/kanban_tools.py).

    `kanban_create` в сессии беседы A -> одна подписка на A; `kanban_show`
    из сессии беседы B строку не добавляет.
    """
    import os
    from tools import kanban_tools as kt
    from hermes_cli import kanban_db_connect as kbc

    # --- создание в беседе A: сессионные env указывают на A ---
    os.environ["HERMES_SESSION_PLATFORM"] = "telegram"
    os.environ["HERMES_SESSION_CHAT_ID"] = "chatA"
    os.environ.pop("HERMES_SESSION_KEY", None)
    out = kt._handle_create({"title": "tool card", "assignee": "alice"})
    topic_id = json.loads(out)["task_id"]

    with kbc.connect() as conn:
        subs_a = _row_keys(_subs(conn, topic_id))
    assert subs_a == [("telegram", "chatA", "")]

    # --- просмотр из чужой беседы B (env теперь B) ---
    os.environ["HERMES_SESSION_CHAT_ID"] = "chatB"
    try:
        kt._handle_show({"task_id": topic_id})
        kt._handle_show({"task_id": topic_id})
        kt._handle_list({})
    finally:
        os.environ["HERMES_SESSION_CHAT_ID"] = "chatA"

    with kbc.connect() as conn:
        subs_b = _row_keys(_subs(conn, topic_id))
    assert subs_b == [("telegram", "chatA", "")], (
        "kanban_show/kanban_list из чужой беседы не должны добавлять подписку "
        f"(до={subs_a}, после={subs_b})"
    )


def test_cli_show_from_foreign_chat_does_not_add_subscription(kanban_home):
    """Критерий 1 на CLI-поверхности (hermes_cli/kanban.py).

    `kanban create` в сессии A -> одна подписка на A; `kanban show` из сессии B
    строку не добавляет (запрос по базе до/после).
    """
    import os
    import argparse
    from hermes_cli import kanban as kc
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc, kanban_db_notify as kbn

    parser = argparse.ArgumentParser()
    kc.build_parser(parser.add_subparsers(dest="command"))

    os.environ["HERMES_SESSION_PLATFORM"] = "telegram"
    os.environ["HERMES_SESSION_CHAT_ID"] = "chatA"
    try:
        args = parser.parse_args(["kanban", "create", "cli card", "--assignee", "alice", "--json"])
        assert kc.kanban_command(args) == 0
    finally:
        os.environ["HERMES_SESSION_CHAT_ID"] = "chatA"

    with kbc.connect() as conn:
        tasks = kb.list_tasks(conn)
    topic_id = tasks[0].id
    with kbc.connect() as conn:
        before = _row_keys(_subs(conn, topic_id))
    assert before == [("telegram", "chatA", "")]

    # show из чужой беседы B
    os.environ["HERMES_SESSION_CHAT_ID"] = "chatB"
    try:
        args = parser.parse_args(["kanban", "show", topic_id, "--json"])
        assert kc.kanban_command(args) == 0
        args = parser.parse_args(["kanban", "list"])
        assert kc.kanban_command(args) == 0
    finally:
        os.environ["HERMES_SESSION_CHAT_ID"] = "chatA"

    with kbc.connect() as conn:
        after = _row_keys(_subs(conn, topic_id))
    assert after == before, (
        "kanban show/list из чужой беседы не должны добавлять подписку "
        f"(до={before}, после={after})"
    )
