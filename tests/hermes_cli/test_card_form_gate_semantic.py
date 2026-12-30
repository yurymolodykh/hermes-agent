"""Смысловой порог внешнего текста (решение владельца 23.12.2026, разбор по СНО/Up Great).

Карточка внешнего текста без блока «Замысел и границы», без локатора источника у
строки факта и без наблюдаемого действия в критерии приёмки НЕ создаётся:
отказ `blocked=True` / вердикт `NO_SEMANTICS` приходит до создания карточки.
Здесь: пять негативных образцов, положительный черновик, нетоковая карточка,
маркер в заголовке, обход force_form с событием, рубильник и fail-open.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Проверка размера сама по себе: подставной скрипт вместо card-fit.py (rc=0)
# ---------------------------------------------------------------------------

FAKE = """import sys
rc = int(sys.argv[1])
sys.stdin.read()
print("fake card-fit: rc=%d" % rc)
sys.exit(rc)
"""


@pytest.fixture
def fake_script(tmp_path, monkeypatch):
    def _make(rc: int) -> Path:
        script = tmp_path / "card-fit-fake.py"
        driver = tmp_path / f"run-{rc}.py"
        driver.write_text(FAKE, encoding="utf-8")
        script.write_text(
            f"#!{sys.executable}\nimport runpy, sys\n"
            f"sys.argv = [{str(driver)!r}, {rc!r}] + sys.argv[1:]\n"
            f"runpy.run_path({str(driver)!r}, run_name='__main__')\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("HERMES_CARD_FIT_SCRIPT", str(script))
        return script
    return _make


# ---------------------------------------------------------------------------
# Образцы тел
# ---------------------------------------------------------------------------

FULL_DOC = """## Замысел и границы
- Жанр: пресс-релиз
- Читатель: широкая техническая аудитория
- Назначение: объявить старт приёма заявок
- Анти-цели: не пересказывать ТЗ, не добавлять непроверенные факты
## Факты и источник
| Утверждение | Цитата или число | Источник и место |
|---|---|---|
| Приём заявок с 15.01 | «приём с 15 января 2027» | письмо владельца 20.12.2026 |
## Что сделать
1. Написать пресс-релиз по факт-листу → текст
## Критерии приёмки
1. `test -f /home/hermes/out/release.md` → rc=0
ВЫХОД: /home/hermes/out/release.md
"""

NO_INTENT_BLOCK = """## Факты и источник
| Утверждение | Цитата или число | Источник и место |
|---|---|---|
| Приём с 15.01 | «приём с 15 января» | карточка t_fact, раздел «Факты» |
## Что сделать
1. Написать пресс-релиз по факт-листу → текст
## Критерии приёмки
1. `test -f /home/hermes/out/release.md` → rc=0
"""

EMPTY_ANTIGOALS = """## Замысел и границы
- Жанр: пресс-релиз
- Читатель: широкая аудитория
- Назначение: объявить старт
- Анти-цели:
## Факты и источник
| Утверждение | Цитата или число | Источник и место |
|---|---|---|
| Приём с 15.01 | «приём с 15 января» | карточка t_fact |
## Что сделать
1. Написать пресс-релиз → текст
## Критерии приёмки
1. `test -f /home/hermes/out/release.md` → rc=0
"""

FACT_WITHOUT_SOURCE = """## Замысел и границы
- Жанр: пресс-релиз
- Читатель: широкая аудитория
- Назначение: объявить старт
- Анти-цели: не выдумывать факты
## Факты и источник
| Утверждение | Цитата или число | Источник и место |
|---|---|---|
| 4 КОЗ в 2026–2027 | «четыре КОЗ» |  |
| Компьютерное моделирование | «моделирование» | — |
## Что сделать
1. Написать пресс-релиз → текст
## Критерии приёмки
1. `test -f /home/hermes/out/release.md` → rc=0
"""

AC_NOT_OBSERVABLE = """## Замысел и границы
- Жанр: пресс-релиз
- Читатель: широкая аудитория
- Назначение: объявить старт
- Анти-цели: не выдумывать факты
## Факты и источник
| Утверждение | Цитата или число | Источник и место |
|---|---|---|
| Приём с 15.01 | «приём с 15 января» | карточка t_fact |
## Что сделать
1. Написать пресс-релиз → текст
## Критерии приёмки
1. Подготовить пресс-релиз и передать владельцу
"""

NO_FACTS_SECTION = """## Замысел и границы
- Жанр: пресс-релиз
- Читатель: широкая аудитория
- Назначение: объявить старт
- Анти-цели: не выдумывать факты
## Что сделать
1. Написать пресс-релиз по готовым фактам → текст
## Критерии приёмки
1. `test -f /home/hermes/out/release.md` → rc=0
"""

CODE_CARD = """## Что сделать
1. Починить функцию parse в модуле widgets.py
## Критерии приёмки
1. `pytest tests/test_widgets.py` → rc=0
"""


# ---------------------------------------------------------------------------
# Пять негативных образцов: у всех blocked=True и названная причина
# ---------------------------------------------------------------------------

def test_missing_intent_block_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", NO_INTENT_BLOCK, "07-document-producer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True
    assert "нет блока «Замысел и границы»" in r["text"]
    assert "допиши жанр, читателя, назначение, анти-цели" in r["text"]


def test_empty_anti_goals_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", EMPTY_ANTIGOALS, "07-document-producer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True
    assert "«Анти-цели»" in r["text"]


def test_fact_row_without_source_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", FACT_WITHOUT_SOURCE, "07-document-producer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True
    assert "без источника" in r["text"]
    assert "4 КОЗ" in r["text"]  # строка-виновник названа в отказе


def test_unobservable_acceptance_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", AC_NOT_OBSERVABLE, "07-document-producer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True
    assert "без наблюдаемого признака" in r["text"]
    assert "действие → наблюдаемое" in r["text"]


def test_missing_facts_section_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", NO_FACTS_SECTION, "07-document-producer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True
    assert "нет раздела «Факты и источник»" in r["text"]


# ---------------------------------------------------------------------------
# Положительный образец и нетоковые карточки
# ---------------------------------------------------------------------------

def test_full_document_draft_passes(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", FULL_DOC, "07-document-producer")
    assert r["verdict"] == "PASS" and r["blocked"] is False
    assert r["advisories"] == []


def test_non_document_card_still_passes(fake_script):
    """«Правка функции в модуле» без смысловых блоков проходит как раньше."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Правка функции в модуле", CODE_CARD, "03-software-engineer")
    assert r["verdict"] == "PASS" and r["blocked"] is False
    assert r["advisories"] == []


def test_title_marker_blocks_other_profile(fake_script):
    """Карточка прозы у чужого профиля распознаётся по маркеру в заголовке."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Презентация Up Great", NO_INTENT_BLOCK, "03-software-engineer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True


def test_word_boundaries_in_title_markers(fake_script):
    """«Декабрь» — не «дека», «застать» — не «статья»: границы слов обязательны."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    for title in ("Декабрьский отчёт", "Как застать мороз"):
        r = check_card_form(title, CODE_CARD, "03-software-engineer")
        assert r["verdict"] == "PASS" and r["blocked"] is False, title


# ---------------------------------------------------------------------------
# Отказ доходит до постановки; обход, рубильник и fail-open
# ---------------------------------------------------------------------------

@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_PROFILE", "test-worker")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from hermes_cli import kanban_db as kb
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    yield
    kb._INITIALIZED_PATHS.clear()


def test_tool_refuses_semantic_defect(board, fake_script):
    from tools import kanban_tools as kt
    fake_script(0)
    out = kt._handle_create({"title": "Пресс-релиз СНО", "assignee": "07-document-producer",
                             "body": NO_INTENT_BLOCK})
    assert isinstance(out, str) and "не создана" in out, out
    assert "Замысел и границы" in out


def test_force_form_creates_with_event(board, fake_script):
    from tools import kanban_tools as kt
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    fake_script(0)
    out = json.loads(kt._handle_create(
        {"title": "Пресс-релиз СНО", "assignee": "07-document-producer",
         "body": "КЛАСС-КАРТОЧКИ: simple\n\n" + NO_INTENT_BLOCK, "force_form": True}))
    assert out["ok"] is True
    conn = kbc.connect()
    try:
        events = [e for e in kb.list_events(conn, out["task_id"])
                  if e.kind == "form_gate_overridden"]
    finally:
        conn.close()
    assert events and (events[0].payload or {}).get("verdict") == "NO_SEMANTICS"


def test_kill_switch_disables_semantic_gate(fake_script, monkeypatch):
    """Аварийный рубильник глушит и смысловые отказы — порог выключен целиком."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    monkeypatch.setenv("HERMES_CARD_FORM_GATE", "off")
    r = check_card_form("Пресс-релиз СНО", NO_INTENT_BLOCK, "07-document-producer")
    assert r["verdict"] == "PASS" and r["blocked"] is False


def test_missing_script_fails_open_semantic(tmp_path, monkeypatch):
    """Недоступная проверка размера (UNCHECKED) не блокирует и не получает отказов."""
    from hermes_cli.card_form_gate import check_card_form
    monkeypatch.setenv("HERMES_CARD_FIT_SCRIPT", str(tmp_path / "нет-такого.py"))
    r = check_card_form("Пресс-релиз СНО", NO_INTENT_BLOCK, "07-document-producer")
    assert r["verdict"] == "UNCHECKED" and r["blocked"] is False


def test_semantic_failure_never_breaks_the_gate(fake_script, monkeypatch):
    """Сбой смысловой проверки — fail-open: карточка создаётся (тот же закон, что у совета)."""
    from hermes_cli import card_form_gate as g
    fake_script(0)

    def boom(*_a, **_k):
        raise RuntimeError("сбой смыслового порога")

    monkeypatch.setattr(g, "_semantic_blockers", boom)
    r = g.check_card_form("Пресс-релиз СНО", NO_INTENT_BLOCK, "07-document-producer")
    assert r["verdict"] == "PASS" and r["blocked"] is False


def test_advisories_survive_semantic_block(fake_script):
    """Совет не отменён: к отказу прикладываются прежние предупреждения."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", NO_INTENT_BLOCK, "07-document-producer")
    assert r["blocked"] is True
    assert any("нет блока" in a for a in r["advisories"])
