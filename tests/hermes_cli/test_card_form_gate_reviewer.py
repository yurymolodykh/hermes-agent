"""Контракт карточки проверяющего (решение владельца 23.12.2026, разбор по СНО; t_5c013b69).

Карточка для 09-independent-reviewer не создаётся, пока в теле нет трёх блоков:
(а) требование к каждому дефекту — дословная цитата из артефакта и команда проверки
(grep) или номер строки; (б) отметка «редакция заморожена» (допустимо «предмет
заморожен»); (в) правило снятия приёмки при появлении новой редакции. Причина:
приёмка ред. 5 выдала 3 дефекта, 2 не воспроизводились в артефакте, а приёмка
ред. 4 завершилась, когда ред. 5 уже существовала. Отказ `blocked=True` / вердикт
`NO_REVIEWER` приходит до создания карточки; force_form обходит с событием.
Здесь: четыре негативных образца, положительный, нетоковая карточка с тем же
телом, синонимы, обход, рубильник и fail-open.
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

REVIEWER_FULL = """## Заказ владельца
«Проверить пресс-релиз ред. 5 по факт-листу».
## Контракт вердикта
Каждый дефект: дословная цитата из артефакта и команда проверки (grep -n «фрагмент» файл)
или номер строки; дефект без цитаты в вердикт не идёт.
Редакция заморожена: приёмка идёт по редакции 5 (9 471 знак).
При появлении новой редакции приёмка снимается и перепроводится по новой редакции.
## Матрица приёмки
| пункт заказа | доказательство |
|---|---|
| цитаты воспроизводятся | вывод grep в отчёте |
## Критерии приёмки
1. вердикт есть → rc=0
"""

# Есть grep и всё остальное, но нет фразы «дословная цитата».
NO_QUOTE = REVIEWER_FULL.replace(
    "дословная цитата из артефакта и команда проверки",
    "цитата из артефакта и команда проверки")

# Есть «дословная цитата», но нет команды проверки (ни grep, ни номера строк).
NO_CMD = REVIEWER_FULL.replace(
    "дословная цитата из артефакта и команда проверки (grep -n «фрагмент» файл)\nили номер строки;",
    "дословная цитата из артефакта;").replace(
    "вывод grep в отчёте", "вывод проверки в отчёте")

# Нет отметки о заморозке.
NO_FREEZE = REVIEWER_FULL.replace(
    "Редакция заморожена: приёмка идёт по редакции 5 (9 471 знак).\n", "")

# Нет правила снятия приёмки.
NO_WITHDRAW = REVIEWER_FULL.replace(
    "При появлении новой редакции приёмка снимается и перепроводится по новой редакции.\n", "")

# Тот же набор, что REVIEWER_FULL, но с синонимами: «предмет заморожен», «номер строки».
REVIEWER_SYNONYMS = """## Заказ владельца
«Проверить макет по ТЗ».
## Контракт вердикта
Каждый дефект: дословная цитата из артефакта и номер строки в артефакте.
Предмет заморожен: приёмка идёт по файлу макет_v3.md.
При появлении новой редакции приёмка снимается.
## Матрица приёмки
| пункт заказа | доказательство |
|---|---|
| цитаты воспроизводятся | номера строк в отчёте |
## Критерии приёмки
1. вердикт есть → rc=0
"""

BARE_REVIEWER_BODY = """## Что сделать
1. Проверить поставку по диффу
## Критерии приёмки
1. вердикт есть → rc=0
"""


# ---------------------------------------------------------------------------
# Четыре негативных образца: у всех blocked=True и названная причина
# ---------------------------------------------------------------------------

def test_missing_verbatim_quote_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", NO_QUOTE, "09-independent-reviewer")
    assert r["verdict"] == "NO_REVIEWER" and r["blocked"] is True
    assert "нет требования «дословная цитата»" in r["text"]
    assert "Каждый дефект: дословная цитата" in r["text"]  # шаблон строки для вставки


def test_missing_check_command_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", NO_CMD, "09-independent-reviewer")
    assert r["verdict"] == "NO_REVIEWER" and r["blocked"] is True
    assert "нет команды проверки дефекта" in r["text"]
    assert "grep" in r["text"] and "номер строки" in r["text"]


def test_missing_freeze_mark_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", NO_FREEZE, "09-independent-reviewer")
    assert r["verdict"] == "NO_REVIEWER" and r["blocked"] is True
    assert "нет отметки о заморозке" in r["text"]
    assert "Редакция заморожена" in r["text"]


def test_missing_withdrawal_rule_blocks(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", NO_WITHDRAW, "09-independent-reviewer")
    assert r["verdict"] == "NO_REVIEWER" and r["blocked"] is True
    assert "нет правила снятия приёмки" in r["text"]
    assert "При появлении новой редакции" in r["text"]


# ---------------------------------------------------------------------------
# Положительный образец, синонимы и нетоковая карточка
# ---------------------------------------------------------------------------

def test_full_reviewer_contract_passes(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", REVIEWER_FULL, "09-independent-reviewer")
    assert r["verdict"] == "PASS" and r["blocked"] is False
    assert r["advisories"] == []


def test_freeze_and_line_number_synonyms_pass(fake_script):
    """«Предмет заморожен» и «номер строки» вместо «grep» — тот же контракт."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", REVIEWER_SYNONYMS, "09-independent-reviewer")
    assert r["verdict"] == "PASS" and r["blocked"] is False


def test_non_reviewer_same_body_not_blocked(fake_script):
    """Чужой профиль с тем же голым телом не блокируется: правило — только про проверяющего."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", BARE_REVIEWER_BODY, "03-software-engineer")
    assert r["verdict"] == "PASS" and r["blocked"] is False


def test_advisories_survive_reviewer_block(fake_script):
    """Советы про заказ и матрицу не отменены: они прикладываются к отказу."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка артефакта", BARE_REVIEWER_BODY, "09-independent-reviewer")
    assert r["blocked"] is True and r["verdict"] == "NO_REVIEWER"
    assert any("Заказ владельца" in a for a in r["advisories"])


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


def test_tool_refuses_reviewer_defect(board, fake_script):
    from tools import kanban_tools as kt
    fake_script(0)
    out = kt._handle_create({"title": "Приёмка артефакта", "assignee": "09-independent-reviewer",
                             "body": NO_FREEZE})
    assert isinstance(out, str) and "не создана" in out, out
    assert "NO_REVIEWER" in out and "заморозке" in out


def test_force_form_creates_with_event(board, fake_script):
    from tools import kanban_tools as kt
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    fake_script(0)
    out = json.loads(kt._handle_create(
        {"title": "Приёмка артефакта", "assignee": "09-independent-reviewer",
         "body": NO_FREEZE, "force_form": True}))
    assert out["ok"] is True
    conn = kbc.connect()
    try:
        events = [e for e in kb.list_events(conn, out["task_id"])
                  if e.kind == "form_gate_overridden"]
    finally:
        conn.close()
    assert events and (events[0].payload or {}).get("verdict") == "NO_REVIEWER"


def test_kill_switch_disables_reviewer_gate(fake_script, monkeypatch):
    """Аварийный рубильник глушит и контракт проверяющего — порог выключен целиком."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    monkeypatch.setenv("HERMES_CARD_FORM_GATE", "off")
    r = check_card_form("Приёмка артефакта", BARE_REVIEWER_BODY, "09-independent-reviewer")
    assert r["verdict"] == "PASS" and r["blocked"] is False


def test_missing_script_fails_open_reviewer(tmp_path, monkeypatch):
    """Недоступная проверка размера (UNCHECKED) не блокирует и не получает отказов."""
    from hermes_cli.card_form_gate import check_card_form
    monkeypatch.setenv("HERMES_CARD_FIT_SCRIPT", str(tmp_path / "нет-такого.py"))
    r = check_card_form("Приёмка артефакта", BARE_REVIEWER_BODY, "09-independent-reviewer")
    assert r["verdict"] == "UNCHECKED" and r["blocked"] is False


def test_reviewer_failure_never_breaks_the_gate(fake_script, monkeypatch):
    """Сбой проверки контракта — fail-open: карточка создаётся (тот же закон, что у совета)."""
    from hermes_cli import card_form_gate as g
    fake_script(0)

    def boom(*_a, **_k):
        raise RuntimeError("сбой контракта проверяющего")

    monkeypatch.setattr(g, "_reviewer_blockers", boom)
    r = g.check_card_form("Приёмка артефакта", BARE_REVIEWER_BODY, "09-independent-reviewer")
    assert r["verdict"] == "PASS" and r["blocked"] is False


def test_rejection_message_names_reviewer_contract(fake_script):
    from hermes_cli.card_form_gate import check_card_form, rejection_message
    fake_script(0)
    text = rejection_message(
        check_card_form("Приёмка артефакта", BARE_REVIEWER_BODY, "09-independent-reviewer"))
    assert "контракт приёмки" in text and "NO_REVIEWER" in text
