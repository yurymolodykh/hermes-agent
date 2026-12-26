"""Гейт предварительного аналитического брифа и карты покрытия (t_4680aa5f).

Спецификация контура: `analysis/orchestration-depth-spec.md` (Т-1, Г-3, Г-6).
Один механизм перехода — декомпозиция карточки (`kanban_decompose.decompose_task`):
  * сложная миссия (≥3 детей или ≥2 направлений заказа) без брифа → отказ с причиной;
  * сложная миссия с брифом (3 раздела Г-3) и картой покрытия Г-6 → детей создаёт;
  * простая атомарная задача → проходит без брифа и без лишней фазы.
"""
from __future__ import annotations

import json as jsonlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_decompose as decomp
from hermes_cli.card_brief_gate import (
    check_mission_brief,
    coverage_problems,
    declared_directions,
    is_complex,
    missing_brief_sections,
)


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _fake_aux_response(content: str):
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    return resp


def _patch_aux_client(content: str):
    return patch(
        "agent.auxiliary_client.call_llm",
        return_value=_fake_aux_response(content),
    )


def _patch_list_profiles(names: list[str]):
    from types import SimpleNamespace
    fake_profiles = [
        SimpleNamespace(
            name=n, is_default=(i == 0), description=f"desc for {n}",
            description_auto=False, model="m", provider="p", skill_count=1,
        )
        for i, n in enumerate(names)
    ]
    return [
        patch("hermes_cli.profiles.list_profiles", return_value=fake_profiles),
        patch("hermes_cli.profiles.profile_exists", side_effect=lambda x: x in names),
        patch("hermes_cli.profiles.get_active_profile_name", return_value=names[0] if names else "default"),
    ]


# «Синтез» в фикстуре нужен только потому, что декомпозицию сложной миссии держит ещё и
# отдельный гейт синтеза (Т-4, card_synthesis_gate) — гейт брифа его не проверяет.
COMPLEX_BRIEFED = """## Замысел и границы
Разобрать три направления заказа одной миссией и выдать сводку.

## Направления заказа
- правовой контур
- технический контур
- финансовый контур

## Источники
/home/hermes/.hermes/hermes-agent/analysis/orchestration-depth-spec.md

## Карта покрытия
| пункт заказа | карточка | критерий |
|---|---|---|
| правовой контур | ребёнок 1 | отчёт существует, rc=0 |
| технический контур | ребёнок 2 | тест зелёный |
| финансовый контур | ребёнок 3 | сводка содержит три строки |

## Критерии приёмки
1. три отчёта на диске → rc=0
2. сводка перечисляет три направления → grep находит три строки

## Синтез
Пробелов нет: все три направления закрыты источниками брифа, противоречий нет.
"""

COMPLEX_NO_BRIEF = """## Что сделать
Разобрать три направления заказа: правовой, технический, финансовый контуры и свести в сводку.

## Критерии приёмки
1. три отчёта на диске → rc=0
"""

SIMPLE_ATOMIC = """## Что сделать
Поправить опечатку в одном файле и прогнать lint.

## Критерии приёмки
1. `pytest` rc=0
"""


THREE_CHILD_PAYLOAD = jsonlib.dumps({
    "fanout": True,
    "rationale": "три направления",
    "tasks": [
        {"title": "правовой контур", "body": "разобрать право", "assignee": "researcher", "parents": []},
        {"title": "технический контур", "body": "разобрать технику", "assignee": "researcher", "parents": []},
        {"title": "финансовый контур", "body": "разобрать финансы", "assignee": "researcher", "parents": []},
    ],
})

ONE_CHILD_PAYLOAD = jsonlib.dumps({
    "fanout": True,
    "rationale": "атомарная задача",
    "tasks": [
        {"title": "поправить опечатку", "body": "одна правка", "assignee": "engineer", "parents": []},
    ],
})


def _decompose(tid: str, payload: str, profiles: list[str]):
    patches = _patch_list_profiles(profiles)
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(payload):
            return decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()


# ---------------------------------------------------------------------------
# Чистая проверка гейта
# ---------------------------------------------------------------------------

def test_complex_without_brief_refused_with_reason():
    v = check_mission_brief(COMPLEX_NO_BRIEF, children_count=3)
    assert v.blocked is True and v.complex is True
    assert "Замысел и границы" in v.reason and "Карта покрытия" in v.reason


def test_complex_with_brief_and_coverage_allowed():
    v = check_mission_brief(COMPLEX_BRIEFED, children_count=3)
    assert v.blocked is False and v.complex is True and v.reason == ""
    assert missing_brief_sections(COMPLEX_BRIEFED) == []
    assert coverage_problems(COMPLEX_BRIEFED) == []


def test_simple_atomic_passes_without_brief():
    assert is_complex(SIMPLE_ATOMIC, children_count=1) is False
    v = check_mission_brief(SIMPLE_ATOMIC, children_count=1)
    assert v.blocked is False and v.complex is False and v.reason == ""


def test_two_directions_make_mission_complex_even_with_two_children():
    body = "## Направления заказа\n- первое\n- второе\n"
    assert declared_directions(body) == 2
    assert is_complex(body, children_count=2) is True
    assert check_mission_brief(body, children_count=2).blocked is True


def test_mission_title_is_complex_even_with_one_child():
    v = check_mission_brief(SIMPLE_ATOMIC, children_count=1, title="Миссия: сводка по трём контурам")
    assert v.blocked is True and v.complex is True
    assert check_mission_brief(COMPLEX_BRIEFED, children_count=1,
                               title="Миссия: сводка по трём контурам").blocked is False


def test_coverage_row_without_child_is_reported():
    body = COMPLEX_BRIEFED.replace(
        "| финансовый контур | ребёнок 3 | сводка содержит три строки |",
        "| финансовый контур | нет | нет |",
    )
    problems = coverage_problems(body)
    assert problems and "финансовый контур" in problems[0]


# ---------------------------------------------------------------------------
# Один механизм перехода: декомпозиция карточки
# ---------------------------------------------------------------------------

def test_decompose_complex_without_brief_refuses(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Три направления одной миссией",
                             body=COMPLEX_NO_BRIEF, triage=True)
    out = _decompose(tid, THREE_CHILD_PAYLOAD, ["orchestrator", "researcher"])
    assert out.ok is False
    assert "бриф" in out.reason
    assert "Замысел и границы" in out.reason
    with kbc.connect() as conn:
        root = kb.get_task(conn, tid)
        assert root is not None and root.status == "triage"
        assert conn.execute(
            "SELECT count(*) FROM task_links WHERE parent_id = ?", (tid,)
        ).fetchone()[0] == 0


def test_decompose_complex_with_brief_and_coverage_allows(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Три направления одной миссией",
                             body=COMPLEX_BRIEFED, triage=True)
    out = _decompose(tid, THREE_CHILD_PAYLOAD, ["orchestrator", "researcher"])
    assert out.ok is True, out.reason
    assert out.fanout is True and len(out.child_ids or []) == 3


def test_decompose_simple_atomic_passes_without_brief(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Правка опечатки", body=SIMPLE_ATOMIC, triage=True)
    out = _decompose(tid, ONE_CHILD_PAYLOAD, ["orchestrator", "engineer"])
    assert out.ok is True, out.reason
    assert len(out.child_ids or []) == 1


def test_failed_split_of_complex_card_without_brief_is_refused(kanban_home):
    """Тот же гейт на переходе сплита упавшей карточки: один механизм перехода."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Миссия: три контура",
                             assignee="engineer", body=COMPLEX_NO_BRIEF)
        conn.execute("UPDATE tasks SET consecutive_failures = 3, "
                     "last_failure_error = 'pid 42 exited with code 1' WHERE id = ?", (tid,))
        conn.commit()
    patches = _patch_list_profiles(["orchestrator", "researcher"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(THREE_CHILD_PAYLOAD):
            out = decomp.decompose_failed_card(tid, generation=1, author="dispatcher")
    finally:
        for p in patches:
            p.stop()
    assert out.ok is False and "бриф" in out.reason
    with kbc.connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM task_links WHERE parent_id = ?", (tid,)
        ).fetchone()[0] == 0

