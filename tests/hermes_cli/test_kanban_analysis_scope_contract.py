"""Контракт области прав карточки-разбора (вариант A владельца, 10.12.2026).

Решение владельца: карточка-разбора (обычный работник, `HERMES_KANBAN_TASK` = id
карточки-разбора) получает ограниченную область прав СТРОГО на застрявшую карточку,
чей id записан в событии `analysis_of` её собственной карточки. Разрешение — только
для этой пары; для всех прочих карточек и тенантов отказ сохраняется без изменений.

Эти тесты на временной базе доказывают:
1. разбор закрывает союзную (связанную `analysis_of`) карточку — `kanban_complete`
   по ней проходит, она уходит в `done`;
2. разбор НЕ закрывает постороннюю соседнюю карточку — `kanban_complete` по ней
   отвечает «refusing to mutate», статус не изменился;
3. при этом своя карточка-разбор по-прежнему закрывается штатно.

Протокол (`durable/kanban/orchestrator-auto-triage.md`, раздел 3.1) должен
согласовываться с этим: права на мутацию связанной карточки теперь есть.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def analysis_pair(monkeypatch, tmp_path: Path):
    """Карточка-разбор с `analysis_of` на застрявшую + посторонняя соседняя карточка."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_PROFILE", "01-orchestrator")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.delenv("HERMES_DELEGATED_CHILD_CONTEXT", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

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
        with kbc.connect() as c:
            run_id = kb._current_run_id(c, analysis)
    finally:
        conn.close()

    # Рабочая среда карточки-разбора: диспетчер ставит оба id работника.
    monkeypatch.setenv("HERMES_KANBAN_TASK", analysis)
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))
    return {"analysis": analysis, "stuck": stuck, "stranger": stranger}


def _try_complete(task_id: str) -> dict:
    from tools import kanban_tools as kt

    return json.loads(kt._handle_complete({"task_id": task_id, "summary": "разбор"}))


def test_analysis_card_can_close_its_linked_stuck_card_not_the_stranger(analysis_pair):
    """Разбор закрывает союзную (связанную analysis_of) карточку и НЕ постороннюю."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    closed = _try_complete(analysis_pair["stuck"])
    assert closed.get("ok") is True, closed

    # Посторонняя недоступна: только связанная карточка в области прав.
    out = _try_complete(analysis_pair["stranger"])
    assert out.get("ok") is not True, out
    assert "refusing to mutate" in out.get("error", ""), out

    with kbc.connect() as conn:
        assert kb.get_task(conn, analysis_pair["stuck"]).status == "done"
        assert kb.get_task(conn, analysis_pair["stranger"]).status == "ready"


def test_analysis_card_still_closes_its_own_card(analysis_pair):
    """Своя карточка-разбор по-прежнему закрывается штатно (run id свой)."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    closed = _try_complete(analysis_pair["analysis"])
    assert closed.get("ok") is True, closed
    with kbc.connect() as conn:
        assert kb.get_task(conn, analysis_pair["analysis"]).status == "done"


def test_both_ownership_edit_points_grant_only_the_linked_target(analysis_pair):
    """Обе обязательные точки правки A пропускают связанную карточку и отказывают чужой:
    `tools.kanban_tools._enforce_worker_task_ownership` и `hermes_cli.kanban._worker_run_id_for`."""
    from hermes_cli import kanban as kcli
    from tools import kanban_tools as kt

    # tools-точка: связанная — проходит, посторонняя — отказ.
    kt._enforce_worker_task_ownership(analysis_pair["stuck"])  # не бросает
    with pytest.raises(Exception) as e:
        kt._enforce_worker_task_ownership(analysis_pair["stranger"])
    assert "refusing to mutate" in str(e.value)

    # CLI-точка: связанная — даёт None (без run CAS на чужой), посторонняя — ValueError.
    assert kcli._worker_run_id_for(analysis_pair["stuck"]) is None
    with pytest.raises(ValueError):
        kcli._worker_run_id_for(analysis_pair["stranger"])


def test_analysis_target_id_resolution(analysis_pair):
    """`kanban_db.analysis_target_id` находит застрявшую по событию analysis_of."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    with kbc.connect() as conn:
        assert kb.analysis_target_id(conn, analysis_pair["analysis"]) == analysis_pair["stuck"]
        # Обычная карточка без события analysis_of — вне области разрешения.
        assert kb.analysis_target_id(conn, analysis_pair["stranger"]) is None
