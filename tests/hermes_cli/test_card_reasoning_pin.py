"""Проверяемый пин уровня размышления по классу карточки (t_5cd9f62c).

Матрица: `analysis/reasoning-pin-matrix.md` §3; спецификация — `analysis/orchestration-depth-spec.md`
(Т-9, Г-9): карточка объявляет класс строкой `КЛАСС-КАРТОЧКИ: <класс>` и получает минимально
достаточный `reasoning_effort`; неизвестный класс без явного значения не проходит; модель и
провайдер по-прежнему NULL (`model_override`/`provider_override`).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli.card_reasoning_pin import (
    CLASS_EFFORTS,
    allowed_classes,
    apply_reasoning_pin,
    canonical_class,
    declared_class,
)


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    return home


def _body(cls: str | None = None, extra: str = "") -> str:
    head = f"{cls}\n\n" if cls is not None else ""
    return head + (
        "## Что сделать\nПравка в одном файле.\n\n"
        "## Критерии приёмки\n1. `pytest` rc=0.\n" + extra
    )


# --- чистая проверка маркера и таблицы -------------------------------------


def test_marker_read_only_from_line_start():
    assert declared_class("КЛАСС-КАРТОЧКИ: synthesis\n\n## Что сделать") == "synthesis"
    assert declared_class("## КЛАСС-КАРТОЧКИ: simple-search\nтело") == "simple-search"
    # Упоминание в прозе карточку не пинит (тот же приём, что у «ОТКРЫТЫЕ ВХОДЫ»).
    assert declared_class("Тело упоминает КЛАСС-КАРТОЧКИ: synthesis в тексте.") is None
    assert declared_class(None) is None


def test_aliases_canonicalize():
    assert canonical_class("simple-search") == "simple"
    assert canonical_class("синтез") == "synthesis"
    assert canonical_class("unknown-class") is None
    assert set(CLASS_EFFORTS) >= {"simple", "research", "synthesis", "acceptance"}


def test_matrix_levels_are_minimal_and_not_max():
    assert CLASS_EFFORTS["simple"] == "low"
    assert CLASS_EFFORTS["research"] == "medium"
    assert CLASS_EFFORTS["synthesis"] == "high"
    assert CLASS_EFFORTS["acceptance"] == "high"
    assert CLASS_EFFORTS["orchestrator"] == "high"
    assert CLASS_EFFORTS["tech"] == "low"  # решение владельца 27.12.2026: техработам нельзя none
    assert "max" not in set(CLASS_EFFORTS.values()), "max не базовый уровень ни для одного класса"
    assert "none" not in set(CLASS_EFFORTS.values()), "none не базовый уровень ни для одного класса"


def test_apply_pin_simple_and_synthesis():
    assert apply_reasoning_pin(_body("КЛАСС-КАРТОЧКИ: simple")) == ("low", "simple")
    assert apply_reasoning_pin(_body("КЛАСС-КАРТОЧКИ: research")) == ("medium", "research")
    assert apply_reasoning_pin(_body("КЛАСС-КАРТОЧКИ: synthesis")) == ("high", "synthesis")


def test_explicit_value_wins_over_class():
    assert apply_reasoning_pin(_body("КЛАСС-КАРТОЧКИ: simple"), "medium") == ("medium", "simple")


def test_unknown_class_without_explicit_refuses():
    with pytest.raises(ValueError) as exc:
        apply_reasoning_pin(_body("КЛАСС-КАРТОЧКИ: rocket-science"))
    assert "rocket-science" in str(exc.value)
    assert allowed_classes()[0] in str(exc.value)
    assert "reasoning_effort" in str(exc.value)


def test_unknown_class_with_explicit_passes():
    assert apply_reasoning_pin(_body("КЛАСС-КАРТОЧКИ: rocket-science"), "low") == (
        "low", "rocket-science",
    )


def test_no_marker_keeps_previous_behaviour():
    assert apply_reasoning_pin(_body()) == (None, None)
    assert apply_reasoning_pin(_body(), "high") == ("high", None)


# --- путь постановки: create_task (единая точка CLI/tool/дашборд) ----------


def test_create_task_pins_simple_low_and_keeps_model_null(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="простой поиск", body=_body("КЛАСС-КАРТОЧКИ: simple-search"),
            assignee="04-web-researcher", workspace_kind="scratch",
        )
        row = kb.get_task(conn, tid)
        events = [e for e in kb.list_events(conn, tid) if e.kind == "created"]
    assert row.reasoning_effort == "low"
    assert row.model_override is None and row.provider_override is None
    assert events and events[-1].payload["reasoning_effort"] == "low"
    assert events[-1].payload["reasoning_class"] == "simple"


def test_create_task_pins_synthesis_high(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="синтез выводов", body=_body("КЛАСС-КАРТОЧКИ: synthesis"),
            assignee="03-software-engineer", workspace_kind="scratch",
        )
        row = kb.get_task(conn, tid)
    assert row.reasoning_effort == "high"
    assert row.model_override is None and row.provider_override is None


def test_create_task_refuses_unknown_class(kanban_home):
    with kbc.connect() as conn:
        with pytest.raises(ValueError) as exc:
            kb.create_task(
                conn, title="непонятный класс", body=_body("КЛАСС-КАРТОЧКИ: rocket-science"),
                assignee="03-software-engineer", workspace_kind="scratch",
            )
    assert "rocket-science" in str(exc.value)
    with kbc.connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM tasks WHERE title = ?", ("непонятный класс",)
        ).fetchone()[0] == 0


def test_create_task_unknown_class_passes_with_explicit_effort(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="явное значение", body=_body("КЛАСС-КАРТОЧКИ: rocket-science"),
            assignee="03-software-engineer", workspace_kind="scratch",
            reasoning_effort="medium",
        )
        row = kb.get_task(conn, tid)
    assert row.reasoning_effort == "medium"


def test_create_task_without_marker_stays_null(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="карточка без класса", body=_body(),
            assignee="03-software-engineer", workspace_kind="scratch",
        )
        row = kb.get_task(conn, tid)
    assert row.reasoning_effort is None


def test_explicit_effort_overrides_class_pin(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="подъём уровня", body=_body("КЛАСС-КАРТОЧКИ: implementation"),
            assignee="03-software-engineer", workspace_kind="scratch",
            reasoning_effort="high",
        )
        row = kb.get_task(conn, tid)
    assert row.reasoning_effort == "high"


# --- путь декомпозиции: класс ребёнка пинится тем же механизмом -------------


def test_decomposed_child_gets_pin_from_its_class(kanban_home):
    from hermes_cli.kanban_db_graph import decompose_triage_task

    with kbc.connect() as conn:
        root = kb.create_task(conn, title="миссия", body=_body(), triage=True)
        child_ids = decompose_triage_task(
            conn, root, root_assignee="01-orchestrator",
            children=[
                {"title": "поиск", "body": _body("КЛАСС-КАРТОЧКИ: simple"),
                 "assignee": "04-web-researcher", "parents": []},
                {"title": "синтез", "body": _body("КЛАСС-КАРТОЧКИ: synthesis"),
                 "assignee": "03-software-engineer", "parents": []},
            ],
            author="decomposer",
        )
        low = kb.get_task(conn, child_ids[0])
        high = kb.get_task(conn, child_ids[1])
    assert low.reasoning_effort == "low"
    assert high.reasoning_effort == "high"
    assert low.model_override is None and low.provider_override is None
    assert high.model_override is None and high.provider_override is None


def test_decomposed_child_unknown_class_refuses(kanban_home):
    from hermes_cli.kanban_db_graph import decompose_triage_task

    with kbc.connect() as conn:
        root = kb.create_task(conn, title="миссия", body=_body(), triage=True)
        with pytest.raises(ValueError):
            decompose_triage_task(
                conn, root, root_assignee="01-orchestrator",
                children=[{"title": "неясно", "body": _body("КЛАСС-КАРТОЧКИ: rocket-science"),
                           "assignee": "03-software-engineer", "parents": []}],
                author="decomposer",
            )


# --- tool kanban_create: явное значение доходит до строки карточки ---------


def test_kanban_create_tool_pins_by_class_and_reports_effort(kanban_home):
    import json

    from tools import kanban_tools as kt

    out = json.loads(kt._handle_create({
        "title": "простая проверка", "assignee": "03-software-engineer",
        "body": _body("КЛАСС-КАРТОЧКИ: simple"),
    }))
    assert out.get("ok") is True, out
    assert out["reasoning_effort"] == "low", out
    with kbc.connect() as conn:
        row = kb.get_task(conn, out["task_id"])
    assert row.reasoning_effort == "low"
    assert row.model_override is None and row.provider_override is None


def test_kanban_create_tool_explicit_reasoning_effort_wins(kanban_home):
    import json

    from tools import kanban_tools as kt

    out = json.loads(kt._handle_create({
        "title": "явный уровень", "assignee": "03-software-engineer",
        "body": _body("КЛАСС-КАРТОЧКИ: simple"), "reasoning_effort": "high",
    }))
    assert out.get("ok") is True, out
    assert out["reasoning_effort"] == "high", out
    with kbc.connect() as conn:
        row = kb.get_task(conn, out["task_id"])
    assert row.reasoning_effort == "high"
