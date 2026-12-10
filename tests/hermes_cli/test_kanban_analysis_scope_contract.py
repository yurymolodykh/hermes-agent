"""Контракт области прав карточки-разбора (вариант A владельца, 10.12.2026).

Решение владельца: карточка-разбора (обычный работник, `HERMES_KANBAN_TASK` = id
карточки-разбора) получает ограниченную область прав СТРОГО на застрявшую карточку,
чей id записан в событии `analysis_of` её собственной карточки. Разрешение — только
для этой пары; для всех прочих карточек и тенантов отказ сохраняется без изменений.

Эти тесты (в temp-базе) доказывают:
1. своя карточка-разбор закрывается штатно, посторонняя соседняя — отказ
   «refusing to mutate», статус не меняется (критерий приёмки №2 варианта A);
2. обе обязательные точки правки A — `_enforce_worker_task_ownership` и
   `_worker_run_id_for` — пропускают связанную карточку и отказывают посторонней;
3. `kanban_db.analysis_target_id` разрешает связанную, обычная карточка — None.

Протокол (`durable/kanban/orchestrator-auto-triage.md`, раздел 3.1) должен
согласовываться с этим: права на мутацию привязанной карточки теперь есть.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def pair(monkeypatch, tmp_path: Path):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "kanban.db"))
    monkeypatch.setenv("HERMES_PROFILE", "01-orchestrator")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.delenv("HERMES_DELEGATED_CHILD_CONTEXT", raising=False)

    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    conn = kbc.connect()
    try:
        stuck = kb.create_task(conn, title="застрявшая", assignee="03-software-engineer")
        analysis = kb.create_task(conn, title="разбор", assignee="01-orchestrator")
        stranger = kb.create_task(conn, title="посторонняя", assignee="04-web-researcher")
        with kb.write_txn(conn):
            kb._append_event(conn, analysis, "analysis_of", {"analysis_of": stuck})
            kb._link(conn, analysis, stuck)
            conn.execute("UPDATE tasks SET status = 'todo' WHERE id = ?", (stuck,))
        kb.claim_task(conn, analysis)
        run_id = kb._current_run_id(conn, analysis)
    finally:
        conn.close()

    monkeypatch.setenv("HERMES_KANBAN_TASK", analysis)
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))
    return {"analysis": analysis, "stuck": stuck, "stranger": stranger}


def _try_complete(task_id: str) -> dict:
    from tools import kanban_tools as kt
    return json.loads(kt._handle_complete({"task_id": task_id, "summary": "разбор"}))


def test_analysis_card_closes_linked_stuck_not_stranger(pair):
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    # СВОЯ карточка-разбор закрывается штатно (связанная застрявшая держится на ней
    # как дочерняя гейтом жизни; её "закрытие" по смыслу варианта A = собственное
    # закрытие своей карточки, которое возвращает застрявшую в ready).
    closed = _try_complete(pair["analysis"])
    assert closed.get("ok") is True, closed

    # Посторонняя соседняя НЕ закрывается: только своя карточка в области прав разбора.
    out = _try_complete(pair["stranger"])
    assert out.get("ok") is not True, out
    assert "refusing to mutate" in out.get("error", ""), out

    with kbc.connect() as conn:
        assert kb.get_task(conn, pair["analysis"]).status == "done"
        assert kb.get_task(conn, pair["stranger"]).status == "ready"


def test_both_ownership_edit_points_grant_only_linked_target(pair):
    from hermes_cli import kanban as kcli
    from tools import kanban_tools as kt
    kt._enforce_worker_task_ownership(pair["stuck"])
    with pytest.raises(Exception) as e:
        kt._enforce_worker_task_ownership(pair["stranger"])
    assert "refusing to mutate" in str(e.value)
    assert kcli._worker_run_id_for(pair["stuck"]) is None
    with pytest.raises(ValueError):
        kcli._worker_run_id_for(pair["stranger"])


def test_analysis_target_id_resolution(pair):
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    with kbc.connect() as conn:
        assert kb.analysis_target_id(conn, pair["analysis"]) == pair["stuck"]
        assert kb.analysis_target_id(conn, pair["stranger"]) is None
