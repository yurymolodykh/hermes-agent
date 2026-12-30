"""Порог формы карточки в пути постановки (решение владельца 05.12.2026).

Проверяется ровно то, что обещано владельцу:
  * тело, требующее деления (SPLIT), и тело без раздела приёмки (NO_AC) НЕ ставятся
    в карточку без явного обхода;
  * крупная, но выполнимая карточка (TRIM) ставится и возвращает замечание;
  * обход (`force_form=True` / `--force-form`) ставит карточку и оставляет на ней
    событие `form_gate_overridden` — обход виден на доске;
  * пустое тело и карточка в triage не проверяются: тело доводится позже;
  * недоступная проверка не блокирует постановку (fail-open с предупреждением).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Проверка сама по себе: подставной скрипт вместо card-fit.py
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


def test_pass_is_allowed(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("t", "## Приёмка\n1. команда → ответ", "03-software-engineer")
    assert r["verdict"] == "PASS" and r["blocked"] is False


def test_split_is_blocked(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(2)
    r = check_card_form("t", "тело", "03-software-engineer")
    assert r["verdict"] == "SPLIT" and r["blocked"] is True


def test_no_acceptance_is_blocked(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(3)
    r = check_card_form("t", "тело без приёмки", "03-software-engineer")
    assert r["verdict"] == "NO_AC" and r["blocked"] is True


def test_trim_is_allowed_with_advice(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(1)
    r = check_card_form("t", "тело", "03-software-engineer")
    assert r["verdict"] == "TRIM" and r["blocked"] is False and r["text"]


def test_missing_script_fails_open(tmp_path, monkeypatch):
    from hermes_cli.card_form_gate import check_card_form
    monkeypatch.setenv("HERMES_CARD_FIT_SCRIPT", str(tmp_path / "нет-такого.py"))
    r = check_card_form("t", "тело", "x")
    assert r["verdict"] == "UNCHECKED" and r["blocked"] is False and r["warning"]


def test_gate_can_be_switched_off(fake_script, monkeypatch):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(2)
    monkeypatch.setenv("HERMES_CARD_FORM_GATE", "off")
    r = check_card_form("t", "тело", "x")
    assert r["blocked"] is False and r["verdict"] == "PASS"


def test_rejection_message_names_the_defect(fake_script):
    from hermes_cli.card_form_gate import check_card_form, rejection_message
    fake_script(3)
    text = rejection_message(check_card_form("t", "тело", "x"))
    assert "критериев приёмки" in text and "force_form" in text


def test_script_is_found_beside_a_profile_home(tmp_path, monkeypatch):
    """В живой сессии `HERMES_HOME` — это каталог профиля, и `card-fit.py` лежит
    прямо в `<профиль>/scripts/`, а не в `profiles/*/scripts/`."""
    from hermes_cli import card_form_gate as g
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "card-fit.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    monkeypatch.delenv("HERMES_CARD_FIT_SCRIPT", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert g.find_script() == scripts / "card-fit.py"


def test_script_is_found_under_a_data_root(tmp_path, monkeypatch):
    from hermes_cli import card_form_gate as g
    scripts = tmp_path / "profiles" / "probe" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "card-fit.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    monkeypatch.delenv("HERMES_CARD_FIT_SCRIPT", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert g.find_script() == scripts / "card-fit.py"


def test_script_is_found_from_a_foreign_profile_home(tmp_path, monkeypatch):
    """Дефект Д6 (приёмка волны 2): `HERMES_HOME` — чужой профиль без своего скрипта,
    актуальный `card-fit.py` лежит в профиле оркестратора. Гейт обязан его найти,
    иначе при постановке из другого профиля проверка молча fail-open (UNCHECKED)."""
    from hermes_cli import card_form_gate as g
    root = tmp_path / ".hermes"
    scripts = root / "profiles" / "01-orchestrator" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "card-fit.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    foreign = root / "profiles" / "09-independent-reviewer"
    foreign.mkdir(parents=True)
    monkeypatch.delenv("HERMES_CARD_FIT_SCRIPT", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(foreign))
    assert g.find_script() == scripts / "card-fit.py"


def test_shared_skills_copy_found_from_a_foreign_profile_home(tmp_path, monkeypatch):
    """Тот же чужой профиль, но скрипта нет ни у одного профиля: поиск достаёт
    до общей копии `<корень>/shared-skills/.../card-fit.py`."""
    from hermes_cli import card_form_gate as g
    root = tmp_path / ".hermes"
    shared = root / "shared-skills" / "operations" / "kanban-card-creation" / "scripts"
    shared.mkdir(parents=True)
    (shared / "card-fit.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    foreign = root / "profiles" / "09-independent-reviewer"
    foreign.mkdir(parents=True)
    monkeypatch.delenv("HERMES_CARD_FIT_SCRIPT", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(foreign))
    assert g.find_script() == shared / "card-fit.py"


# ---------------------------------------------------------------------------
# Интеграция: тот же порог в инструменте постановки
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


BIG_BODY = "## Приёмка\n" + "\n".join(f"{i}. шаг {i} → наблюдение {i}" for i in range(1, 9))


def test_tool_refuses_a_split_body(board, fake_script):
    from tools import kanban_tools as kt
    fake_script(2)
    # Отказ возвращается текстом (как все проверки входа инструмента), а не карточкой.
    out = kt._handle_create({"title": "большая", "assignee": "peer", "body": BIG_BODY})
    assert isinstance(out, str) and "не создана" in out, out


def test_tool_creates_after_explicit_override(board, fake_script):
    from tools import kanban_tools as kt
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    fake_script(2)
    out = json.loads(kt._handle_create(
        {"title": "большая", "assignee": "peer", "body": BIG_BODY, "force_form": True}))
    assert out["ok"] is True
    conn = kbc.connect()
    try:
        kinds = [e.kind for e in kb.list_events(conn, out["task_id"])]
    finally:
        conn.close()
    assert "form_gate_overridden" in kinds


def test_tool_skips_the_gate_for_triage_cards(board, fake_script):
    from tools import kanban_tools as kt
    fake_script(3)
    out = json.loads(kt._handle_create(
        {"title": "довести", "assignee": "peer", "body": "черновик", "triage": True}))
    assert out["ok"] is True


def test_tool_skips_the_gate_without_a_body(board, fake_script):
    from tools import kanban_tools as kt
    fake_script(3)
    out = json.loads(kt._handle_create({"title": "маркер", "assignee": "peer"}))
    assert out["ok"] is True


# ---------------------------------------------------------------------------
# Заголовок-мусор (аудит платформы 12.2026): «big», «c», «cli big», «[ПРОБА]»
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("junk_title", ["big", "c", "cli", "cli big", "[ПРОБА]", "test"])
def test_check_title_flags_junk(junk_title):
    from hermes_cli.card_form_gate import check_title
    assert check_title(junk_title), f"{junk_title!r} должен быть помечен как мусор"


@pytest.mark.parametrize("good_title", ["Д5", "Р14 — исправить X", "Ремонт канала",
                                       "D2 история карточек за 14 дней", "Проверить маршрутизацию"])
def test_check_title_allows_real_titles(good_title):
    from hermes_cli.card_form_gate import check_title
    assert check_title(good_title) is None, f"{good_title!r} не должен помечаться"


def test_check_title_flags_empty():
    from hermes_cli.card_form_gate import check_title
    assert check_title("   ")


def test_pass_title_remark_surfaces(fake_script):
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("cli big", "## Приёмка\n1. команда → ответ", "03-software-engineer")
    assert r["verdict"] == "PASS" and r["blocked"] is False
    assert r["title_remark"]
    clean = check_card_form("Ремонт канала", "## Приёмка\n1. команда → ответ", "03-software-engineer")
    assert clean["title_remark"] is None


# ---------------------------------------------------------------------------
# Смысловые предупреждения общего гейта (серия «Нарезка задач», 23.12.2026):
# блоки внешнего текста, разделение исследования и производства, карточка
# проверяющего с дословным заказом. Совет, не отказ: вердикт и blocked не меняются.
# ---------------------------------------------------------------------------

BODY_07_NO_BLOCKS = """## Что сделать
1. Написать пресс-релиз по готовым фактам → текст
## Критерии приёмки
1. файл есть → rc=0
"""

BODY_07_SPLIT_RESEARCH = """## Замысел и границы
Релиз по двум исходникам.
## Факты и источник
Исходники: /home/hermes/src/обзор-1.docx, /home/hermes/src/обзор-2.docx
## Что сделать
1. сверить два исходника и написать релиз
## Критерии приёмки
1. файл есть → rc=0
ВЫХОД: /home/hermes/out/release.md
"""

BODY_07_GOOD = """## Замысел и границы
Релиз по готовому факт-листу.
## Факты и источник
Факт-лист — карточка t_factlist, выгружен ранее.
## Что сделать
1. Написать пресс-релиз по факт-листу → текст
## Критерии приёмки
1. файл есть → rc=0
ВЫХОД: /home/hermes/out/release.md
"""

BODY_09_BARE = """## Что сделать
1. Проверить поставку по диффу
## Критерии приёмки
1. вердикт есть → rc=0
"""

BODY_09_GOOD = """## Заказ владельца
«Проверить, что гейт даёт предупреждения и не блокирует создание карточки».
## Матрица приёмки
| пункт заказа | доказательство |
|---|---|
| предупреждения есть | вывод теста в отчёте |
## Критерии приёмки
1. вердикт есть → rc=0
"""


def test_07_without_blocks_is_blocked(fake_script):
    """С 23.12.2026 карточка внешнего текста без блоков не создаётся (t_0368798b):
    совет стал отказом, предупреждения прикладываются к отказу."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Пресс-релиз СНО", BODY_07_NO_BLOCKS, "07-document-producer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True
    assert "Замысел и границы" in r["text"] and "Факты и источник" in r["text"]
    assert len(r["advisories"]) == 2
    assert all("нет блока" in a for a in r["advisories"])
    assert any("Замысел и границы" in a for a in r["advisories"])
    assert any("Факты и источник" in a for a in r["advisories"])


def test_07_research_split_warns_and_empty_fields_block(fake_script):
    """Разделение исследования/производства осталось советом; пустые поля
    «Замысел и границы» (ни одного из четырёх) — отказ."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Статья по обзору", BODY_07_SPLIT_RESEARCH, "07-document-producer")
    assert r["verdict"] == "NO_SEMANTICS" and r["blocked"] is True
    assert len(r["advisories"]) == 1
    assert "исследование и производство" in r["advisories"][0]
    assert "«Жанр»" in r["text"] and "«Анти-цели»" in r["text"]


def test_09_without_order_and_matrix_two_advisories(fake_script):
    """С 24.12.2026 (t_5c013b69) голое тело проверяющего — отказ NO_REVIEWER
    (контракт: цитата+команда, заморозка, снятие); прежние предупреждения
    (заказ/матрица) прикладываются к отказу как советы."""
    from hermes_cli.card_form_gate import check_card_form
    fake_script(0)
    r = check_card_form("Приёмка поставки", BODY_09_BARE, "09-independent-reviewer")
    assert r["verdict"] == "NO_REVIEWER" and r["blocked"] is True
    assert len(r["advisories"]) == 2
    assert any("Заказ владельца" in a for a in r["advisories"])
    assert any("пункт заказа → доказательство" in a for a in r["advisories"])


def test_correct_cards_have_no_advisories():
    from hermes_cli.card_form_gate import card_quality_warnings
    assert card_quality_warnings("Пресс-релиз СНО", BODY_07_GOOD, "07-document-producer") == []
    assert card_quality_warnings("Приёмка поставки", BODY_09_GOOD, "09-independent-reviewer") == []
    # Чужой профиль без маркеров в заголовке не проверяется смысловыми правилами.
    assert card_quality_warnings("Ремонт канала", BODY_09_BARE, "03-software-engineer") == []


def test_advisories_present_on_every_return_branch(tmp_path, monkeypatch):
    """Ключ `advisories` есть на всех ветках возврата, включая UNCHECKED и выключенный порог."""
    from hermes_cli.card_form_gate import check_card_form
    monkeypatch.setenv("HERMES_CARD_FIT_SCRIPT", str(tmp_path / "нет-такого.py"))
    r = check_card_form("Пресс-релиз СНО", BODY_07_NO_BLOCKS, "07-document-producer")
    assert r["verdict"] == "UNCHECKED" and len(r["advisories"]) == 2
    monkeypatch.setenv("HERMES_CARD_FORM_GATE", "off")
    r = check_card_form("Пресс-релиз СНО", BODY_07_NO_BLOCKS, "07-document-producer")
    assert r["verdict"] == "PASS" and len(r["advisories"]) == 2


def test_advisory_failure_never_breaks_the_gate(fake_script, monkeypatch):
    """Сбой совета не ломает постановку (нетоковая карточка: смысловой порог тут ни при чём)."""
    from hermes_cli import card_form_gate as g
    fake_script(0)

    def boom(*_a, **_k):
        raise RuntimeError("сбой смысловой проверки")

    monkeypatch.setattr(g, "_quality_warnings", boom)
    r = g.check_card_form("Ремонт канала", BODY_09_BARE, "03-software-engineer")
    assert r["verdict"] == "PASS" and r["blocked"] is False and r["advisories"] == []

