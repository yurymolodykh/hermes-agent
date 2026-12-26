"""Гейт допуска к производству после разведки — «гейт синтеза» (t_053078e3).

Спецификация контура: `analysis/orchestration-depth-spec.md` (Т-4, §4 переходы
SYNTHESIZED → DECOMPOSED / SYNTHESIZED → RECON, §5 исключения). Один механизм перехода —
декомпозиция карточки (`kanban_decompose.decompose_task`):
  * сложная миссия без синтеза → отказ с причиной;
  * синтез с решением по каждому пробелу карты пробелов → детей создаёт;
  * новое существенное противоречие → возврат к разведке (допуск не выдан);
  * простая атомарная задача и INTERNAL-DOMAIN → проходят без синтеза.
"""
from __future__ import annotations

import json as jsonlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_decompose as decomp
from hermes_cli.card_synthesis_gate import (
    check_recon_synthesis,
    gap_items,
    new_contradictions,
    synthesis_decision_problems,
)


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _fake_aux_response(content: str):
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    return resp


def _patch_aux_client(content: str):
    return patch("agent.auxiliary_client.call_llm", return_value=_fake_aux_response(content))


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


# Сложная миссия: бриф и карта покрытия есть (гейт брифа пройден), синтеза нет.
COMPLEX_NO_SYNTH = """## Замысел и границы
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
"""

GAP_MAP = """
## Карта пробелов
| пробел | причина | вариант | ответственный |
|---|---|---|---|
| нет данных по тарифам | канал закрыт | добор отдельной задачей | 04-web-researcher |
| спор о датах выпуска | конфликт источников | принять как есть | синтез |
"""

SYNTHESIS_OK = """
## Синтез
Сводка собирается по трём направлениям, допуск к производству дан.

| пробел | решение |
|---|---|
| нет данных по тарифам | добор отдельной поисковой карточкой, 3 первоисточника |
| спор о датах выпуска | принять дату первоисточника, дату СМИ отбросить |
"""

COMPLEX_SYNTHESIZED = COMPLEX_NO_SYNTH + GAP_MAP + SYNTHESIS_OK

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


def _child_count(tid: str) -> int:
    with kbc.connect() as conn:
        return conn.execute(
            "SELECT count(*) FROM task_links WHERE parent_id = ?", (tid,)
        ).fetchone()[0]


# ---------------------------------------------------------------------------
# Критерий 1а: без синтеза — отказ
# ---------------------------------------------------------------------------

def test_complex_without_synthesis_refused_with_reason():
    v = check_recon_synthesis(COMPLEX_NO_SYNTH, children_count=3)
    assert v.blocked is True and v.complex is True and v.return_to_recon is False
    assert "синтеза нет" in v.reason and "Синтез" in v.reason


def test_synthesis_without_gap_decisions_refused():
    body = COMPLEX_NO_SYNTH + GAP_MAP + """
## Синтез
Сводка собирается по трём направлениям.

| пробел | решение |
|---|---|
| нет данных по тарифам | добор отдельной поисковой карточкой |
| спор о датах выпуска | нет |
"""
    assert gap_items(body) == ["нет данных по тарифам", "спор о датах выпуска"]
    problems = synthesis_decision_problems(body)
    assert len(problems) == 1 and "спор о датах выпуска" in problems[0]
    v = check_recon_synthesis(body, children_count=3)
    assert v.blocked is True and "спор о датах выпуска" in v.reason


def test_gap_map_without_synthesis_section_refused():
    v = check_recon_synthesis(COMPLEX_NO_SYNTH + GAP_MAP, children_count=3)
    assert v.blocked is True and "синтеза нет" in v.reason


def test_missing_gap_map_needs_explicit_no_gaps_line():
    body = COMPLEX_NO_SYNTH + "\n## Синтез\nСводка по трём направлениям, противоречий нет.\n"
    v = check_recon_synthesis(body, children_count=3)
    assert v.blocked is True and "Карты пробелов" in v.reason

    body_ok = COMPLEX_NO_SYNTH + "\n## Синтез\nПробелов нет: задача идёт по известным фактам.\n"
    assert check_recon_synthesis(body_ok, children_count=3).blocked is False


# ---------------------------------------------------------------------------
# Критерий 1б: синтез с решением по каждому пробелу — допуск
# ---------------------------------------------------------------------------

def test_complex_with_synthesis_and_gap_decisions_allowed():
    v = check_recon_synthesis(COMPLEX_SYNTHESIZED, children_count=3)
    assert v.blocked is False and v.complex is True and v.reason == ""
    assert synthesis_decision_problems(COMPLEX_SYNTHESIZED) == []


def test_gap_decisions_as_bullets_are_accepted():
    body = COMPLEX_NO_SYNTH + GAP_MAP + """
## Синтез
- нет данных по тарифам → добор отдельной поисковой карточкой
- спор о датах выпуска → принять дату первоисточника
"""
    assert check_recon_synthesis(body, children_count=3).blocked is False


def test_simple_atomic_passes_without_synthesis():
    v = check_recon_synthesis(SIMPLE_ATOMIC, children_count=1)
    assert v.blocked is False and v.complex is False and v.reason == ""


def test_internal_domain_passes_without_synthesis():
    body = COMPLEX_NO_SYNTH + "\n## Отчёт разведки\nINTERNAL-DOMAIN: поиск внешним каналом запрещён владельцем.\n"
    v = check_recon_synthesis(body, children_count=3)
    assert v.blocked is False and v.reason == ""


# ---------------------------------------------------------------------------
# Критерий 1в: новое существенное противоречие — возврат к поиску
# ---------------------------------------------------------------------------

def test_new_contradiction_returns_to_recon():
    body = COMPLEX_SYNTHESIZED + """
## Новые противоречия
| источник А | источник Б | следствие |
|---|---|---|
| реестр: 2024 | СМИ: 2025 | вывод о серии выпуска неверен |
"""
    assert new_contradictions(body) and "вывод о серии выпуска неверен" in new_contradictions(body)[0]
    v = check_recon_synthesis(body, children_count=3)
    assert v.blocked is True and v.return_to_recon is True
    assert "возврат к разведке" in v.reason


def test_return_marker_in_synthesis_returns_to_recon():
    body = COMPLEX_SYNTHESIZED + "\n## Итог синтеза\n- Возврат: разведка — новое противоречие по датам.\n"
    v = check_recon_synthesis(body, children_count=3)
    assert v.return_to_recon is True and v.blocked is True


def test_empty_contradiction_section_is_not_a_return():
    body = COMPLEX_SYNTHESIZED + """
## Новые противоречия
| источник А | источник Б | следствие |
|---|---|---|
| нет | нет | нет |
"""
    assert new_contradictions(body) == []
    assert check_recon_synthesis(body, children_count=3).blocked is False


def test_negated_return_marker_is_not_a_return():
    body = COMPLEX_SYNTHESIZED + "\n## Итог синтеза\nВозврат к разведке не требуется.\n"
    assert new_contradictions(body) == []
    assert check_recon_synthesis(body, children_count=3).blocked is False


def test_empty_contradiction_section_as_plain_negation_is_not_a_return():
    """Раздел «Новые противоречия» с отрицающей строкой — не противоречие.

    Строка «Противоречий нет» / «не выявлено» в этом разделе — законный способ
    сказать «противоречий нет»; без этой опоры честный синтез получал ложный
    возврат к разведке и допуск не выдавался.
    """
    for line in ("Противоречий нет — источники согласованы.",
                 "- не выявлено",
                 "Не выявлено новых противоречий."):
        body = COMPLEX_SYNTHESIZED + f"\n## Новые противоречия\n{line}\n"
        assert new_contradictions(body) == [], line
        v = check_recon_synthesis(body, children_count=3)
        assert v.blocked is False and v.return_to_recon is False, line


def test_contrasted_negation_still_counts_as_contradiction():
    """Отрицание с противопоставлением — противоречие: проверка не пропускает его."""
    body = COMPLEX_SYNTHESIZED + (
        "\n## Новые противоречия\n"
        "Противоречий нет по датам, но расходятся суммы: 100 против 200.\n"
    )
    v = check_recon_synthesis(body, children_count=3)
    assert v.blocked is True and v.return_to_recon is True


# ---------------------------------------------------------------------------
# Один механизм перехода: декомпозиция карточки
# ---------------------------------------------------------------------------

def test_decompose_complex_without_synthesis_refuses(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Три направления одной миссией",
                             body=COMPLEX_NO_SYNTH, triage=True)
    out = _decompose(tid, THREE_CHILD_PAYLOAD, ["orchestrator", "researcher"])
    assert out.ok is False and "синтеза нет" in out.reason
    with kbc.connect() as conn:
        root = kb.get_task(conn, tid)
        assert root is not None and root.status == "triage"
    assert _child_count(tid) == 0


def test_decompose_complex_with_synthesis_allows(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Три направления одной миссией",
                             body=COMPLEX_SYNTHESIZED, triage=True)
    out = _decompose(tid, THREE_CHILD_PAYLOAD, ["orchestrator", "researcher"])
    assert out.ok is True, out.reason
    assert out.fanout is True and len(out.child_ids or []) == 3


def test_decompose_new_contradiction_refuses_and_keeps_card(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Три направления одной миссией",
                             body=COMPLEX_SYNTHESIZED + "\n## Новые противоречия\n"
                                  "| А | Б |\n|---|---|\n| 2024 | 2025 |\n", triage=True)
    out = _decompose(tid, THREE_CHILD_PAYLOAD, ["orchestrator", "researcher"])
    assert out.ok is False and "возврат к разведке" in out.reason
    assert _child_count(tid) == 0


def test_decompose_simple_atomic_passes_without_synthesis(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Правка опечатки", body=SIMPLE_ATOMIC, triage=True)
    out = _decompose(tid, ONE_CHILD_PAYLOAD, ["orchestrator", "engineer"])
    assert out.ok is True, out.reason
    assert len(out.child_ids or []) == 1


def test_failed_split_of_complex_card_without_synthesis_is_refused(kanban_home):
    """Тот же гейт на переходе сплита упавшей карточки: один механизм перехода."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Миссия: три контура",
                             assignee="engineer", body=COMPLEX_NO_SYNTH)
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
    assert out.ok is False and "синтеза нет" in out.reason
    assert _child_count(tid) == 0
