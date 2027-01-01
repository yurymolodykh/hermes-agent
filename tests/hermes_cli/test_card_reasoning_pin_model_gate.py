"""Гейты конвейера постановки: модель на синтезе/приёмке и класс приёмки (t_3b6b17af).

Два подтверждённых дефекта (разбор RB-02 `DIAGNOSIS-GATES.md`):

1. карточка с `model_override` = `qwen4-*` и классом `synthesis`/`acceptance`/
   `rgz-strong`/`orchestrator` создавалась молча — синтез `t_77c3bc7a` ушёл на
   локальную 35B-модель (`provider_assigned: qwen4-4090/qwen4-35b-a3b`), приёмка
   `t_fedd7770` — туда же. Матрица §5: модель и провайдер на этих классах не пинятся.
2. карточка приёмки (`09-independent-reviewer`, `15-sre-qa`) без строки
   `КЛАСС-КАРТОЧКИ` получала `reasoning_effort = NULL` — профилевый уровень
   (инцидент `t_545a6503`: приёмка на `low`). Матрица §3: приёмка — `high`.

Регрессия простой ветки Qwen 4 (решение владельца 22.12.2026) — шестой случай:
простая карточка с `qwen4` по-прежнему создаётся.

Седьмой случай (дефект F2, t_f9cc05cb): спецформа короткого маршрута обязана
проходить гейт класса — её тело объявляет `КЛАСС-КАРТОЧКИ: simple` сама, иначе
простые карточки обязательных профилей отклонялись при создании.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli.card_reasoning_pin import CLASS_DECLARATION_REQUIRED, assert_model_allowed
from hermes_cli.simple_card_form import render_simple_card_body


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    return home


def _body(cls: str | None = None) -> str:
    head = f"КЛАСС-КАРТОЧКИ: {cls}\n\n" if cls is not None else ""
    return head + (
        "## Что сделать\nПриёмка/синтез результата карточки.\n\n"
        "## Критерии приёмки\n1. `pytest` rc=0.\n"
    )


def test_synthesis_with_qwen4_refused(kanban_home):
    """Синтез + закреплённая qwen4 → отказ, карточка не создаётся."""
    with kbc.connect() as conn:
        with pytest.raises(ValueError) as exc:
            kb.create_task(
                conn, title="синтез на слабой модели", body=_body("synthesis"),
                assignee="03-software-engineer", workspace_kind="scratch",
                model_override="qwen4-35b-a3b",
            )
    assert "модель на синтез/приёмку не пинится" in str(exc.value)
    assert "§5" in str(exc.value)
    with kbc.connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM tasks WHERE title = ?", ("синтез на слабой модели",)
        ).fetchone()[0] == 0


def test_acceptance_with_qwen4_refused(kanban_home):
    """Приёмка + закреплённая qwen4 → отказ (класс объявлен, модель запрещена)."""
    with kbc.connect() as conn:
        with pytest.raises(ValueError) as exc:
            kb.create_task(
                conn, title="приёмка на слабой модели", body=_body("acceptance"),
                assignee="09-independent-reviewer", workspace_kind="scratch",
                model_override="qwen4-35b-a3b",
            )
    assert "модель на синтез/приёмку не пинится" in str(exc.value)


def test_synthesis_without_pin_created_high(kanban_home):
    """Синтез без пина модели создаётся и получает high из класса."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="синтез без пина", body=_body("synthesis"),
            assignee="03-software-engineer", workspace_kind="scratch",
        )
        row = kb.get_task(conn, tid)
    assert row.reasoning_effort == "high"
    assert row.model_override is None and row.provider_override is None


def test_acceptance_without_class_refused(kanban_home):
    """09 без строки КЛАСС-КАРТОЧКИ → отказ со списком классов и подсказкой."""
    with kbc.connect() as conn:
        with pytest.raises(ValueError) as exc:
            kb.create_task(
                conn, title="приёмка без класса", body=_body(),
                assignee="09-independent-reviewer", workspace_kind="scratch",
            )
    text = str(exc.value)
    assert "КЛАСС-КАРТОЧКИ: acceptance" in text
    assert "acceptance" in text and "synthesis" in text


def test_acceptance_with_class_created_high(kanban_home):
    """09 с классом acceptance → high."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="приёмка с классом", body=_body("acceptance"),
            assignee="09-independent-reviewer", workspace_kind="scratch",
        )
        row = kb.get_task(conn, tid)
    assert row.reasoning_effort == "high"


def test_archaeologist_with_qwen4_refused_without_class(kanban_home):
    """12-археолог + qwen4 → отказ даже БЕЗ строки КЛАСС-КАРТОЧКИ (поправка 30.12.2026)."""
    body = (
        "## Что сделать\nРазбор археологического материала по отчётам.\n\n"
        "## Критерии приёмки\n1. `pytest` rc=0.\n"
    )
    with kbc.connect() as conn:
        with pytest.raises(ValueError) as exc:
            kb.create_task(
                conn, title="археолог на qwen4", body=body,
                assignee="12-archaeologist", workspace_kind="scratch",
                model_override="qwen4-35b-a3b",
            )
    text = str(exc.value)
    assert ("модель на синтез/приёмку не пинится" in text
            or "КЛАСС-КАРТОЧКИ: synthesis" in text)
    assert "12-archaeologist" in text or "аналитического профиля" in text


@pytest.mark.parametrize("assignee", [
    "12-archaeologist", "06-contest-methodologist", "07-document-producer",
])
def test_analysis_profile_without_class_refused(kanban_home, assignee):
    """Пишущий аналитический профиль без КЛАСС-КАРТОЧКИ → отказ (класс обязателен).

    Без строки класса карточка получала `reasoning_effort = NULL`, то есть профилевый
    `low` — 612 из 871 карточек этих профилей за 14 дней (срез 30.12.2026).
    """
    with kbc.connect() as conn:
        with pytest.raises(ValueError) as exc:
            kb.create_task(
                conn, title=f"{assignee} без класса", body=_body(),
                assignee=assignee, workspace_kind="scratch",
            )
    text = str(exc.value)
    assert "КЛАСС-КАРТОЧКИ: synthesis" in text
    assert "analys" in text.lower() or "аналитическ" in text.lower()
    assert "acceptance" in text and "research" in text
    with kbc.connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM tasks WHERE title = ?", (f"{assignee} без класса",)
        ).fetchone()[0] == 0


@pytest.mark.parametrize("assignee", [
    "12-archaeologist", "06-contest-methodologist", "07-document-producer",
])
def test_analysis_profile_with_synthesis_class_created_high(kanban_home, assignee):
    """Пишущий аналитический профиль с классом synthesis → reasoning_effort=high."""
    title = f"{assignee} синтез"
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title=title, body=_body("synthesis"),
            assignee=assignee, workspace_kind="scratch",
        )
        row = kb.get_task(conn, tid)
    assert row is not None
    assert row.reasoning_effort == "high"


def test_analysis_profile_refusal_is_not_acceptance_text(kanban_home):
    """Отказ аналитическому профилю — свой текст, а не текст приёмки."""
    with kbc.connect() as conn:
        with pytest.raises(ValueError) as exc:
            kb.create_task(
                conn, title="методолог без класса", body=_body(),
                assignee="06-contest-methodologist", workspace_kind="scratch",
            )
    assert "пишущего аналитического профиля" in str(exc.value)


def test_simple_card_with_qwen4_still_created(kanban_home):
    """Простая ветка Qwen 4 (решение владельца 22.12.2026) не задета."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="простая карточка на qwen4", body=_body("simple"),
            assignee="04-web-researcher", workspace_kind="scratch",
            model_override="qwen4-35b-a3b",
        )
        row = kb.get_task(conn, tid)
    assert row.model_override == "qwen4-35b-a3b"
    assert row.reasoning_effort == "low"


# ---------------------------------------------------------------------------
# Спецформа короткого маршрута против гейта класса (дефект F2, t_f9cc05cb)
# ---------------------------------------------------------------------------

def _simple_form_body() -> str:
    return render_simple_card_body(
        goal="Перевести абзац про короткий маршрут",
        input_text="Абзац про короткий маршрут простых задач.",
        result="Перевод в output/translation.txt",
        locator="output/translation.txt",
        criterion="`test -s output/translation.txt` → rc=0",
    )


@pytest.mark.parametrize("assignee", sorted(CLASS_DECLARATION_REQUIRED))
def test_simple_form_body_passes_class_gate(kanban_home, assignee):
    """Спецформа создаётся на каждый обязательный профиль (F2, t_f9cc05cb).

    До правки ``render_simple_card_body`` не содержала строку ``КЛАСС-КАРТОЧКИ``,
    и ``create_task`` отклонял простую карточку обязательного профиля с
    ACCEPTANCE_CLASS_MISSING (живое воспроизведение 01.01.2027 16:18, 15-sre-qa).
    """
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title=f"простая форма {assignee}", body=_simple_form_body(),
            assignee=assignee, workspace_kind="scratch",
        )
        row = kb.get_task(conn, tid)
    assert row is not None
    assert row.reasoning_effort == "low"  # класс simple → low (матрица §3)


def test_simple_form_with_route_pin_created_for_acceptance_profile(kanban_home):
    """Живой сценарий F2: пины короткого маршрута (qwen4) + 15-sre-qa — создаётся.

    Класс ``simple`` не подпадает под запрет пина модели (матрица §5 запрещает
    qwen4 только на синтезе/приёмке), поэтому пины маршрута и приёмочный профиль
    проходят оба гейта одновременно.
    """
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="простая форма с пинами маршрута", body=_simple_form_body(),
            assignee="15-sre-qa", workspace_kind="scratch",
            model_override="qwen4-35b-a3b", provider_override="qwen4-4090",
        )
        row = kb.get_task(conn, tid)
    assert row is not None
    assert row.reasoning_effort == "low"
    assert row.model_override == "qwen4-35b-a3b"
    assert row.provider_override == "qwen4-4090"


def test_assert_model_allowed_direct():
    """Прямой вызов приёмочной проверки: синтез отказ, простая ветка — нет."""
    with pytest.raises(ValueError):
        assert_model_allowed("synthesis", "qwen4-35b-a3b")
    assert_model_allowed("simple", "qwen4-35b-a3b")
    assert_model_allowed("synthesis", "deepseek-v4-flash")
    assert_model_allowed("synthesis", None)
    assert_model_allowed(None, "qwen4-35b-a3b")
    # Второй признак запрета — исполнитель (поправка владельца 30.12.2026).
    with pytest.raises(ValueError):
        assert_model_allowed(None, "qwen4-35b-a3b", assignee="12-archaeologist")
    with pytest.raises(ValueError):
        assert_model_allowed("simple", "qwen4-35b-a3b",
                             assignee="06-contest-methodologist")
    # Механические карточки на qwen4 остаются допустимыми.
    assert_model_allowed("simple", "qwen4-35b-a3b", assignee="04-web-researcher")
