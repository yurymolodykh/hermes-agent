"""Специальная форма простой карточки короткого маршрута (карточка t_f4841052).

Проверяется контракт короткого маршрута на Qwen 4:
  * форма содержит пять полей — Цель, Вход, Результат, Локатор, Критерий —
    и рендер/разбор по ним замкнуты;
  * гейт ``check_simple_card_form`` ставит вердикт PASS на заполненную форму
    и FAIL (blocked) на пустое поле, ненаблюдаемый критерий, пустой заголовок;
  * адаптивная нарезка ``plan_simple_cards``: независимые результаты и типы
    ошибок не объединяются, объём входа и число проверок режут карточки,
    каждая карточка нарезки проходит гейт формы.
"""
from __future__ import annotations

import pytest

from hermes_cli.card_reasoning_pin import canonical_class, declared_class
from hermes_cli.simple_card_form import (
    FORM_MARKER,
    SIMPLE_FORM_FIELDS,
    SimpleCardItem,
    check_simple_card_form,
    parse_simple_card_form,
    plan_simple_cards,
    render_simple_card_body,
)


def _item(goal: str | None = None, input_text: str | None = None,
          result: str | None = None, locator: str | None = None,
          criterion: str | None = None, error_type: str = "",
          checks: tuple[str, ...] | None = None) -> SimpleCardItem:
    return SimpleCardItem(
        goal=goal if goal is not None else "Извлечь номер накладной из скана",
        input_text=input_text if input_text is not None
        else "Скан накладной № 42 (1 страница, ~200 КБ).",
        result=result if result is not None else "Текст накладной с номером в поле «Номер»",
        locator=locator if locator is not None else "scripts/extract_invoice.py",
        criterion=criterion if criterion is not None
        else "`python scripts/extract_invoice.py scan.pdf` → rc=0 и номер в выводе",
        error_type=error_type,
        checks=checks if checks is not None
        else ("`python scripts/extract_invoice.py scan.pdf` → rc=0",),
    )


def _valid_body() -> str:
    it = _item()
    return render_simple_card_body(
        goal=it.goal, input_text=it.input_text, result=it.result,
        locator=it.locator, criterion=it.criterion, checks=it.checks,
    )


# ---------------------------------------------------------------------------
# Поля формы: цель, вход, результат, локатор, критерий
# ---------------------------------------------------------------------------

def test_form_fields_are_cel_vhod_rezultat_locator_kriteriy():
    """Форма ровно из пяти полей: Цель, Вход, Результат, Локатор, Критерий."""
    assert SIMPLE_FORM_FIELDS == ("Цель", "Вход", "Результат", "Локатор", "Критерий")
    body = _valid_body()
    for field_name in ("Цель", "Вход", "Результат", "Локатор", "Критерий"):
        assert f"## {field_name}" in body, f"в форме нет секции «{field_name}»"
    assert FORM_MARKER in body


def test_render_declares_card_class_simple():
    """Спецформа объявляет класс карточки сама: ``КЛАСС-КАРТОЧКИ: simple``.

    Гейт ``assert_class_declared`` требует строку класса для обязательных
    профилей (09/15/12/06/07) — без неё простая карточка такого профиля
    отклонялась при создании (дефект F2, t_f9cc05cb). Класс обязан быть
    каноническим (``declared_class`` → ``canonical_class`` = ``simple``), а
    разбор и гейт формы на строку класса не реагируют.
    """
    body = _valid_body()
    assert "КЛАСС-КАРТОЧКИ: simple" in body
    assert canonical_class(declared_class(body)) == "simple"
    parsed = parse_simple_card_form(body)
    assert all(parsed[name] for name in SIMPLE_FORM_FIELDS)
    r = check_simple_card_form("Заголовок", body)
    assert r["verdict"] == "PASS", r["text"]


def test_render_parse_roundtrip_all_five_fields():
    """Рендер → разбор замкнуты: все пять полей читаются обратно."""
    it = _item(goal="Цель-А", input_text="Вход-Б", result="Результат-В",
               locator="Локатор-Г", criterion="Критерий-Д → rc=0")
    body = render_simple_card_body(
        goal=it.goal, input_text=it.input_text, result=it.result,
        locator=it.locator, criterion=it.criterion,
    )
    parsed = parse_simple_card_form(body)
    assert (parsed["Цель"] or "").startswith("Цель-А")
    assert (parsed["Вход"] or "").startswith("Вход-Б")
    assert (parsed["Результат"] or "").startswith("Результат-В")
    assert (parsed["Локатор"] or "").startswith("Локатор-Г")
    assert (parsed["Критерий"] or "").startswith("Критерий-Д")


def test_inline_field_form_parses():
    """Строки-поля «Поле: значение» (без заголовков-секций) тоже разбираются."""
    body = (
        "Цель: сделать X\n"
        "Вход: файл scan.pdf\n"
        "Результат: текст накладной\n"
        "Локатор: scripts/extract.py\n"
        "Критерий: `python scripts/extract.py` → rc=0\n"
    )
    parsed = parse_simple_card_form(body)
    assert all(parsed[name] for name in SIMPLE_FORM_FIELDS)


def test_input_with_headings_keeps_vhod_nonempty_and_gate_passes():
    """Регресс Д-1 (t_11e80dfd): вход с ## подзаголовками не пустит «Вход» в ноль.

    Границей секции был «любой заголовок»: секция «## Вход» обрезалась на первом
    подзаголовке внутри значения, поле становилось пустым и гейт отклонял
    создание карточки. Граница — заголовок следующего поля формы, произвольный
    ``##`` внутри значения остаётся частью значения.
    """
    body = render_simple_card_body(
        goal="Суммаризировать заметку",
        input_text="## Введение\nСклад принял 40 коробок.\n\n## Детали\nОтгружено 12 коробок.",
        result="краткое резюме исходного текста",
        locator="output/summarization.txt",
        criterion="`test -s output/summarization.txt` → rc=0 и резюме короче исходника",
    )
    parsed = parse_simple_card_form(body)
    assert parsed["Вход"], "«Вход» не должен пустеть из-за ## внутри значения"
    assert "Склад принял 40 коробок." in parsed["Вход"]
    assert "Отгружено 12 коробок." in parsed["Вход"]
    r = check_simple_card_form("Суммаризировать заметку", body)
    assert r["verdict"] == "PASS", r["text"]
    # подзаголовки входа не «съедают» остальные поля формы
    assert (parsed["Результат"] or "").startswith("краткое резюме")
    assert parsed["Локатор"] == "output/summarization.txt"
    assert "rc=0" in (parsed["Критерий"] or "")


# ---------------------------------------------------------------------------
# Гейт формы
# ---------------------------------------------------------------------------

def test_gate_pass_on_complete_form():
    r = check_simple_card_form("Извлечь номер накладной", _valid_body())
    assert r["verdict"] == "PASS" and r["rc"] == 0 and r["blocked"] is False
    assert r["missing"] == []


@pytest.mark.parametrize("field_name", list(SIMPLE_FORM_FIELDS),
                         ids=["cel", "vhod", "rezultat", "locator", "kriteriy"])
def test_gate_fail_on_missing_field(field_name):
    """Удаление любого из пяти полей (цель/вход/результат/локатор/критерий) → FAIL."""
    body = _valid_body()
    head = f"## {field_name}"
    idx = body.index(head)
    rest = body[idx + len(head):]
    nxt = rest.find("\n## ")
    stripped = body[:idx] + (rest[nxt:] if nxt != -1 else "")
    r = check_simple_card_form("Заголовок", stripped)
    assert r["verdict"] == "FAIL" and r["blocked"] is True
    assert field_name in r["missing"]


def test_gate_fail_on_unobservable_criterion():
    body = render_simple_card_body(
        goal="Цель", input_text="Вход", result="Результат", locator="Локатор",
        criterion="карточка должна быть хорошей",
    )
    r = check_simple_card_form("Заголовок", body)
    assert r["verdict"] == "FAIL" and "ненаблюдаем" in r["text"]


def test_gate_fail_on_empty_title():
    r = check_simple_card_form("   ", _valid_body())
    assert r["verdict"] == "FAIL" and "заголовок" in r["text"].lower()


def test_gate_disabled_does_not_block(monkeypatch):
    monkeypatch.setenv("HERMES_SIMPLE_CARD_FORM_GATE", "off")
    r = check_simple_card_form("", "совсем не форма")
    assert r["verdict"] == "PASS" and r["blocked"] is False


# ---------------------------------------------------------------------------
# Адаптивная нарезка
# ---------------------------------------------------------------------------

def _small_fixture():
    return [_item()]


def _medium_fixture():
    """Один результат, но вход втрое больше порога → карточек больше одной."""
    big = "Скан накладной. " * 300  # > DEFAULT_MAX_INPUT_CHARS
    return [
        _item(input_text=big[:900]),
        _item(input_text=big[900:1800]),
        _item(input_text=big[1800:]),
    ]


def _compound_fixture():
    """Составной вход: три независимых результата и два типа ошибок."""
    return [
        _item(goal="Извлечь номер накладной", result="Номер накладной",
              locator="scripts/a.py", error_type="ocr_quality"),
        _item(goal="Извлечь дату с печатей", result="Дата печатей",
              locator="scripts/b.py", error_type="ocr_quality"),
        _item(goal="Распознать подпись", result="Подпись клиента",
              locator="scripts/c.py", error_type="handwriting"),
    ]


def test_split_small_single_card():
    plans = plan_simple_cards(_small_fixture())
    assert len(plans) == 1
    assert "независимый результат" in plans[0].rationale


def test_split_medium_adaptive_card_count():
    """Объём входа адаптивно увеличивает число карточек (>1 на большом входе)."""
    plans = plan_simple_cards(_medium_fixture())
    assert len(plans) > 1, "большой вход должен резаться на несколько карточек"
    assert all("деление составного входа" in p.rationale for p in plans)
    assert all(len(p.title) <= 80 for p in plans)


def test_split_compound_independent_results_never_merged():
    """Независимые результаты и типы ошибок — отдельные карточки, деление видно."""
    plans = plan_simple_cards(_compound_fixture())
    assert len(plans) == 3
    results = {p.item_indexes[0] for p in plans}
    assert results == {0, 1, 2}
    assert any("handwriting" in p.rationale or "ocr_quality" in p.rationale for p in plans)


def test_split_checks_cap():
    """Сумма проверок выше потолка режет группу на несколько карточек."""
    items = [_item(checks=(f"проверка {i}.1 → rc=0", f"проверка {i}.2 → rc=0"))
             for i in range(3)]  # 3 × 2 = 6 проверок > DEFAULT_MAX_CHECKS
    plans = plan_simple_cards(items)
    assert len(plans) > 1
    assert all("проверок" in p.rationale for p in plans)


def test_all_planned_cards_pass_form_gate():
    """Каждая карточка нарезки рендерится по форме и проходит гейт."""
    fixtures = _small_fixture() + _medium_fixture() + _compound_fixture()
    for plan in plan_simple_cards(fixtures):
        r = check_simple_card_form(plan.title, plan.body)
        assert r["verdict"] == "PASS", f"{plan.title}: {r['text']}"
        parsed = parse_simple_card_form(plan.body)
        assert all(parsed[name] for name in SIMPLE_FORM_FIELDS)
        # Нарезка тоже обязана объявлять класс: она проходит тот же гейт
        # assert_class_declared на обязательных профилях (F2, t_f9cc05cb).
        assert canonical_class(declared_class(plan.body)) == "simple", plan.title


def test_split_preserves_every_input_item():
    """Нарезка не теряет элементы входа: индексы покрывают весь вход."""
    items = _medium_fixture() + _compound_fixture()
    plans = plan_simple_cards(items)
    covered = sorted(i for p in plans for i in p.item_indexes)
    assert covered == list(range(len(items)))