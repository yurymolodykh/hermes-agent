#!/usr/bin/env python3
"""Проба специальной формы простой карточки короткого маршрута (карточка t_f4841052).

Два режима:

1. По умолчанию: создаёт простую карточку по специальной форме на ВРЕМЕННОЙ доске
   (``HERMES_KANBAN_HOME`` → tmp-каталог, живая доска не трогается), читает её
   обратно из БД, прогоняет гейт ``check_simple_card_form`` и печатает
   ``form_gate=PASS`` вместе с подтверждением всех пяти полей
   (Цель, Вход, Результат, Локатор, Критерий).

2. ``--fixtures small,medium,compound``: прогоняет адаптивную нарезку
   ``plan_simple_cards`` на фикстурах и печатает адаптивное число карточек и
   деление составного входа (какой элемент в какую карточку и почему).

Выход 0 — проба прошла (гейт PASS на всех карточках), иначе 1.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

# Корень репозитория в sys.path, чтобы `python3 scripts/probe_simple_card_form.py`
# работал из любого каталога.
_SELF = Path(__file__).resolve()
_ROOT = _SELF.parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from hermes_cli.simple_card_form import (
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


def fixture_small() -> list[SimpleCardItem]:
    """Одна простая работа, маленький вход → одна карточка."""
    return [_item()]


def fixture_medium() -> list[SimpleCardItem]:
    """Один результат, вход втрое больше порога → адаптивное число карточек > 1."""
    big = "Скан накладной. " * 300  # 4800 симв. > DEFAULT_MAX_INPUT_CHARS (2000)
    return [
        _item(input_text=big[:900]),
        _item(input_text=big[900:1800]),
        _item(input_text=big[1800:]),
    ]


def fixture_compound() -> list[SimpleCardItem]:
    """Составной вход: три независимых результата, два типа ошибок → деление."""
    return [
        _item(goal="Извлечь номер накладной", result="Номер накладной",
              locator="scripts/a.py", error_type="ocr_quality"),
        _item(goal="Извлечь дату с печатей", result="Дата печатей",
              locator="scripts/b.py", error_type="ocr_quality"),
        _item(goal="Распознать подпись", result="Подпись клиента",
              locator="scripts/c.py", error_type="handwriting"),
    ]


FIXTURES = {
    "small": fixture_small,
    "medium": fixture_medium,
    "compound": fixture_compound,
}


def run_fixtures(names: list[str]) -> int:
    """Печатает адаптивное число карточек и деление составного входа."""
    rc = 0
    for name in names:
        if name not in FIXTURES:
            print(f"probe: неизвестная фикстура {name!r} (есть: {', '.join(FIXTURES)})",
                  file=sys.stderr)
            return 2
        items = FIXTURES[name]()
        plans = plan_simple_cards(items)
        print(f"fixture={name} items={len(items)} cards={len(plans)} "
              f"(адаптивное число карточек)")
        for plan in plans:
            print(f"  card[{','.join(map(str, plan.item_indexes))}] {plan.title}")
            print(f"    reason: {plan.rationale}")
            gate = check_simple_card_form(plan.title, plan.body)
            print(f"    form_gate={gate['verdict']}")
            if gate["blocked"]:
                rc = 1
        if name == "compound":
            print("  деление составного входа:")
            for plan in plans:
                src = items[plan.item_indexes[0]]
                print(f"    элемент {plan.item_indexes[0]} "
                      f"(результат «{src.result}», ошибка «{src.error_type or '—'}») "
                      f"→ карточка «{plan.title}»")
    return rc


def run_single_card() -> int:
    """Создаёт простую карточку по форме на временной доске, читает обратно, гейт."""
    tmp = tempfile.mkdtemp(prefix="simple-card-form-probe-")
    # Правило проб (tests/AGENTS.md): доску пиним во временный каталог ДО импорта
    # kanban_db; живая доска и наследованные пины не должны протечь в пробу.
    # HERMES_DELEGATED_CHILD_CONTEXT диспетчера заграждает ЛЮБОЙ путь доски
    # (agent/delegation_context.kanban_path_is_fenced) — проба обязана снять его,
    # иначе временная доска откроется read-only и не инициализируется.
    os.environ["HERMES_KANBAN_HOME"] = tmp
    os.environ.pop("HERMES_KANBAN_DB", None)
    os.environ.pop("HERMES_KANBAN_BOARD", None)
    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    try:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect

        item = _item()
        body = render_simple_card_body(
            goal=item.goal, input_text=item.input_text, result=item.result,
            locator=item.locator, criterion=item.criterion, checks=item.checks,
        )
        title = item.goal
        conn = connect()
        try:
            task_id = kb.create_task(
                conn, title=title, body=body,
                assignee="03-software-engineer", created_by="probe-simple-card-form",
                workspace_kind="scratch",
            )
            task = kb.get_task(conn, task_id)
        finally:
            conn.close()
        if task is None:
            print(f"probe: карточка {task_id} не читается обратно", file=sys.stderr)
            return 1
        print(f"board={tmp}")
        print(f"card_id={task.id} status={task.status}")
        parsed = parse_simple_card_form(task.body or "")
        fields_ok = True
        for field_name in SIMPLE_FORM_FIELDS:
            value = parsed.get(field_name)
            ok = bool(value)
            fields_ok = fields_ok and ok
            print(f"field {field_name}: {'OK' if ok else 'ПУСТО'}"
                  + (f" — {value[:60]}…" if ok and len(value or '') > 60 else
                     (f" — {value}" if ok else "")))
        gate = check_simple_card_form(task.title, task.body or "")
        print(f"form_gate={gate['verdict']}")
        if gate["blocked"] or not fields_ok:
            print(f"probe: гейт формы не пройден: {gate.get('text', '')}", file=sys.stderr)
            return 1
        print("созданная простая карточка имеет специальную форму: "
              "Цель, Вход, Результат, Локатор, Критерий — все заполнены")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fixtures", default=None,
                    help="прогнать адаптивную нарезку на фикстурах через запятую: "
                         "small,medium,compound")
    args = ap.parse_args()
    print("probe=simple-card-form")
    if args.fixtures:
        names = [n.strip() for n in args.fixtures.split(",") if n.strip()]
        return run_fixtures(names)
    return run_single_card()


if __name__ == "__main__":
    sys.exit(main())