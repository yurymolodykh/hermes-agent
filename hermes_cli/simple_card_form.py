"""Специальная форма простой карточки короткого маршрута + адаптивная нарезка.

Карточка t_f4841052 (миссия «короткий маршрут простых задач на Qwen 4»): каждая
порождаемая простая карточка создаётся по специальной форме из пяти полей —
**Цель, Вход, Результат, Локатор, Критерий** — а составной вход режется на
карточки адаптивно: по независимым результатам, типам ошибок, объёму входа и
числу проверок.

Форма — не ещё один порог размера (его держит ``card_form_gate``), а контракт
короткого маршрута: у карточки должен быть один проверяемый результат с
локатором и наблюдаемым критерием. Иначе Qwen 4 получает работу без критерия
приёмки, и короткий маршрут теряет смысл.

Состав модуля:
  * ``SIMPLE_FORM_FIELDS`` — пять полей формы (единственный источник истины);
  * ``CARD_CLASS_LINE`` — объявление класса карточки ``КЛАСС-КАРТОЧКИ: simple``
    (гейт ``card_reasoning_pin.assert_class_declared`` требует строку класса для
    обязательных профилей 09/15/12/06/07 — без неё простая карточка такого
    профиля отклонялась при создании, дефект F2 t_f9cc05cb);
  * ``render_simple_card_body`` — рендер тела карточки по форме;
  * ``parse_simple_card_form`` — разбор полей из тела (заголовки ``## Поле``
    или строки ``Поле: значение``);
  * ``check_simple_card_form`` — гейт формы: вердикт PASS/FAIL, ``blocked``
    при FAIL (чистая функция по тексту, без БД и файлов);
  * ``SimpleCardItem`` / ``SimpleCardPlan`` / ``plan_simple_cards`` — адаптивная
    нарезка: независимые результаты и типы ошибок никогда не объединяются в
    одну карточку; внутри группы карточка режется по объёму входа и числу
    проверок. Каждая карточка нарезки рендерится по той же форме, поэтому
    заведомо проходит гейт.

Аварийный рубильник — ``HERMES_SIMPLE_CARD_FORM_GATE=off`` (тот же закон, что
у ``card_form_gate``): выключенный гейт не блокирует постановку.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional, Sequence

from hermes_cli.card_reasoning_pin import CLASS_MARKER

#: Пять полей специальной формы простой карточки (порядок — порядок рендера).
SIMPLE_FORM_FIELDS: tuple[str, ...] = ("Цель", "Вход", "Результат", "Локатор", "Критерий")

#: Маркер формы в теле карточки: интеграция распознаёт специальную форму по нему.
FORM_MARKER = "simple-card-form/v1"

#: Объявление класса карточки короткого маршрута. Гейт
#: ``card_reasoning_pin.assert_class_declared`` требует строку ``КЛАСС-КАРТОЧКИ``
#: в теле для обязательных профилей (09/15/12/06/07) — без неё простая карточка
#: такого профиля отклонялась при создании (дефект F2, t_f9cc05cb). Класс
#: ``simple`` — из ``card_reasoning_pin.CLASS_EFFORTS`` (матрица §3: ``low``)
#: и не конфликтует с пином модели короткого маршрута (матрица §5 запрещает
#: qwen4 только на синтезе/приёмке, а не на простом классе).
CARD_CLASS_LINE = f"{CLASS_MARKER}: simple"

#: Аварийный рубильник гейта (``off``/``0``/``false``/``no`` — выключить).
MODE_ENV = "HERMES_SIMPLE_CARD_FORM_GATE"

#: Потолок объёма входа на одну карточку (символов): выше — режем на несколько.
DEFAULT_MAX_INPUT_CHARS = 2000
#: Потолок числа проверок приёмки на одну карточку: выше — режем.
DEFAULT_MAX_CHECKS = 4

#: Граница секции поля — заголовок СЛЕДУЮЩЕГО поля формы (любой уровень).
#: Произвольный заголовок внутри значения (``##`` из пользовательского входа) —
#: часть значения, а не граница: иначе вход с ## подзаголовками обрезался до
#: пустого «Входа» и гейт отклонял создание карточки (Д-1, карточка t_11e80dfd).
_FIELD_HEADINGS_RE = re.compile(
    r"^\s*#{1,6}\s*\**\s*(?:" + "|".join(re.escape(n) for n in SIMPLE_FORM_FIELDS)
    + r")\s*\**\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)

#: Наблюдаемый критерий: команда в backticks, «→»/«->», «rc=» или путь с расширением.
_OBSERVABLE_RE = re.compile(
    r"`|→|->|rc=|\S+\.(?:py|sh|md|json|ya?ml|csv|tsv|txt|pdf|docx?|xlsx?|pptx?|html?)\b",
    re.IGNORECASE,
)


def _field_heading_re(name: str) -> re.Pattern[str]:
    """Заголовок поля: ``## Цель`` / ``### **Вход**:`` (регистронезависимо)."""
    return re.compile(
        rf"^\s*#{{1,6}}\s*\**\s*{re.escape(name)}\s*\**\s*:?\s*$",
        re.IGNORECASE | re.MULTILINE,
    )


def _field_inline_re(name: str) -> re.Pattern[str]:
    """Строка поля: ``Цель: значение`` или ``**Результат:** значение``."""
    return re.compile(
        rf"^\s*(?:[-*]\s*)?(?:\*\*)?\s*{re.escape(name)}\s*(?:\*\*)?\s*:\s*(.*)$",
        re.IGNORECASE | re.MULTILINE,
    )


def gate_disabled() -> bool:
    """Аварийный рубильник: гейт формы выключен переменной ``MODE_ENV``."""
    return (os.environ.get(MODE_ENV) or "").strip().lower() in {"off", "0", "false", "no"}


# ---------------------------------------------------------------------------
# Рендер и разбор формы
# ---------------------------------------------------------------------------

def render_simple_card_body(
    *,
    goal: str,
    input_text: str,
    result: str,
    locator: str,
    criterion: str,
    checks: Sequence[str] = (),
    error_type: str = "",
) -> str:
    """Тело простой карточки по специальной форме: пять секций + проверки.

    ``checks`` — буллеты внутри секции «Критерий» (проверки приёмки),
    ``error_type`` — строка внутри секции «Вход» (ожидаемый класс ошибок).
    """
    lines = [f"<!-- {FORM_MARKER} -->", CARD_CLASS_LINE, ""]
    lines += ["## Цель", (goal or "").strip(), ""]
    lines += ["## Вход", (input_text or "").strip()]
    if (error_type or "").strip():
        lines += [f"Тип ошибки: {error_type.strip()}"]
    lines += [""]
    lines += ["## Результат", (result or "").strip(), ""]
    lines += ["## Локатор", (locator or "").strip(), ""]
    lines += ["## Критерий", (criterion or "").strip()]
    for check in checks:
        if check.strip():
            lines.append(f"- {check.strip()}")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def parse_simple_card_form(body: str) -> dict[str, Optional[str]]:
    """Разобрать пять полей формы из тела: ``{поле: значение или None}``.

    Принимает секцию-заголовок (``## Цель`` … до следующего заголовка) и
    строку-поле (``Цель: …``). Значение считается заполненным, если после
    разбора осталось хотя бы одно непустое слово.
    """
    body = body or ""
    parsed: dict[str, Optional[str]] = {}
    for name in SIMPLE_FORM_FIELDS:
        value: Optional[str] = None
        head = _field_heading_re(name).search(body)
        if head:
            rest = body[head.end():]
            nxt = _FIELD_HEADINGS_RE.search(rest)
            section = rest[: nxt.start()] if nxt else rest
            value = section.strip()
        else:
            inline = _field_inline_re(name).search(body)
            if inline:
                value = inline.group(1).strip()
        if value and not re.search(r"\w", value):
            value = None  # только пунктуация — поле не заполнено
        parsed[name] = value or None
    return parsed


# ---------------------------------------------------------------------------
# Гейт формы
# ---------------------------------------------------------------------------

def check_simple_card_form(title: str, body: str) -> dict:
    """Гейт специальной формы простой карточки: вердикт PASS/FAIL.

    Возвращает словарь (та же форма, что у ``card_form_gate.check_card_form``):
      ``rc``      — 0 (PASS) или 1 (FAIL);
      ``verdict`` — ``PASS`` / ``FAIL``;
      ``blocked`` — True при FAIL (постановку отклонить);
      ``text``    — что не так (для сообщения об отказе);
      ``missing`` — пустые/отсутствующие поля формы.

    Отказ (FAIL) — это отказ постановки: карточка короткого маршрута без
    результата, локатора или наблюдаемого критерия некому проверять, поэтому
    гейт не fail-open (в отличие от внешнего скрипта ``card-fit.py``).
    Выключенный рубильник ``MODE_ENV`` не блокирует.
    """
    if gate_disabled():
        return {"rc": 0, "verdict": "PASS", "blocked": False, "text": "",
                "missing": [], "warning": f"гейт формы выключен переменной {MODE_ENV}"}
    parsed = parse_simple_card_form(body)
    missing = [name for name, value in parsed.items() if not value]
    problems: list[str] = []
    if missing:
        problems.append("пустые поля специальной формы: " + ", ".join(f"«{m}»" for m in missing))
    criterion = parsed.get("Критерий") or ""
    if criterion and not _OBSERVABLE_RE.search(criterion):
        problems.append("критерий ненаблюдаем: нет команды в backticks, «→», «rc=» "
                        "или пути с расширением — перепиши в «действие → наблюдаемое»")
    if not (title or "").strip():
        problems.append("пустой заголовок — назови поставку")
    if problems:
        return {"rc": 1, "verdict": "FAIL", "blocked": True,
                "text": "; ".join(problems), "missing": missing}
    return {"rc": 0, "verdict": "PASS", "blocked": False, "text": "", "missing": []}


def simple_form_rejection_message(result: dict) -> str:
    """Готовый текст отказа гейта формы (что не так и что делать)."""
    return (
        "Карточка не создана: простая карточка не проходит специальную форму "
        f"(вердикт {result.get('verdict', 'FAIL')}).\n\n"
        f"{(result.get('text') or '').strip()}\n\n"
        "Заполни пять полей формы (Цель, Вход, Результат, Локатор, Критерий) — "
        "критерий в виде «действие → наблюдаемое» с командой или путём."
    )


# ---------------------------------------------------------------------------
# Адаптивная нарезка составного входа
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SimpleCardItem:
    """Один элемент составного входа: одна работа с одним результатом."""

    goal: str
    input_text: str
    result: str
    locator: str
    criterion: str
    error_type: str = ""
    checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class SimpleCardPlan:
    """Карточка нарезки: тело по специальной форме + обоснование деления."""

    title: str
    body: str
    rationale: str
    item_indexes: tuple[int, ...]


def _unique_join(values: Sequence[str], sep: str = "; ") -> str:
    seen: list[str] = []
    for value in values:
        v = (value or "").strip()
        if v and v not in seen:
            seen.append(v)
    return sep.join(seen)


def plan_simple_cards(
    items: Sequence[SimpleCardItem],
    *,
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS,
    max_checks: int = DEFAULT_MAX_CHECKS,
) -> list[SimpleCardPlan]:
    """Адаптивно нарезать составной вход на простые карточки.

    Правила деления (число карточек адаптируется ко входу):
      1. независимые результаты и типы ошибок никогда не объединяются —
         каждый Distinct ``(результат, тип ошибки)`` даёт свою группу карточек;
      2. внутри группы карточка режется по объёму входа
         (``max_input_chars`` символов на карточку);
      3. внутри группы карточка режется по числу проверок
         (``max_checks`` проверок на карточку).

    Каждая карточка рендерится по специальной форме (``render_simple_card_body``),
    поэтому проходит ``check_simple_card_form`` по построению.
    """
    if max_input_chars < 1 or max_checks < 1:
        raise ValueError("max_input_chars и max_checks должны быть >= 1")
    items = list(items or [])
    groups: dict[tuple[str, str], list[int]] = {}
    order: list[tuple[str, str]] = []
    for idx, item in enumerate(items):
        key = ((item.result or "").strip().lower(), (item.error_type or "").strip().lower())
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(idx)

    plans: list[SimpleCardPlan] = []
    for key in order:
        idxs = groups[key]
        group_items = [items[i] for i in idxs]
        # Жадная разбивка группы на карточки по объёму и числу проверок.
        chunks: list[list[int]] = []
        current: list[int] = []
        cur_chars = 0
        cur_checks = 0
        for idx in idxs:
            item = items[idx]
            n_chars = len(item.input_text or "")
            n_checks = len(item.checks or ())
            if current and (cur_chars + n_chars > max_input_chars
                            or cur_checks + n_checks > max_checks):
                chunks.append(current)
                current, cur_chars, cur_checks = [], 0, 0
            current.append(idx)
            cur_chars += n_chars
            cur_checks += n_checks
        if current:
            chunks.append(current)

        total_chars = sum(len(items[i].input_text or "") for i in idxs)
        total_checks = sum(len(items[i].checks or ()) for i in idxs)
        split_by_volume = total_chars > max_input_chars
        split_by_checks = total_checks > max_checks
        for chunk_no, chunk in enumerate(chunks, start=1):
            chunk_items = [items[i] for i in chunk]
            goal = _unique_join([it.goal for it in chunk_items])
            input_text = "\n\n".join((it.input_text or "").strip() for it in chunk_items
                                     if (it.input_text or "").strip())
            result = _unique_join([it.result for it in chunk_items])
            locator = _unique_join([it.locator for it in chunk_items])
            criterion = _unique_join([it.criterion for it in chunk_items])
            checks: list[str] = []
            for it in chunk_items:
                checks.extend(c for c in (it.checks or ()) if c.strip())
            error_type = _unique_join([it.error_type for it in chunk_items], sep=", ")

            if len(chunks) == 1 and len(idxs) == 1:
                rationale = f"независимый результат: {result}"
                if (group_items[0].error_type or "").strip():
                    rationale += f", тип ошибки: {error_type}"
            elif len(chunks) == 1:
                rationale = (f"один результат, {len(idxs)} элемента входа: "
                             f"{result}")
            else:
                factors = []
                if split_by_volume:
                    factors.append(f"объём входа {total_chars} симв. > {max_input_chars}")
                if split_by_checks:
                    factors.append(f"проверок {total_checks} > {max_checks}")
                rationale = ("деление составного входа: " + " и ".join(factors)
                             + f" → {len(chunks)} карточек вместо 1")

            title = goal if len(chunks) == 1 else f"{goal} ({chunk_no}/{len(chunks)})"
            if len(title) > 80:
                title = title[:77].rstrip() + "…"
            body = render_simple_card_body(
                goal=goal, input_text=input_text, result=result, locator=locator,
                criterion=criterion, checks=checks, error_type=error_type,
            )
            plans.append(SimpleCardPlan(title=title, body=body, rationale=rationale,
                                        item_indexes=tuple(chunk)))
    return plans


__all__ = [
    "DEFAULT_MAX_CHECKS",
    "DEFAULT_MAX_INPUT_CHARS",
    "CARD_CLASS_LINE",
    "FORM_MARKER",
    "MODE_ENV",
    "SIMPLE_FORM_FIELDS",
    "SimpleCardItem",
    "SimpleCardPlan",
    "check_simple_card_form",
    "gate_disabled",
    "parse_simple_card_form",
    "plan_simple_cards",
    "render_simple_card_body",
    "simple_form_rejection_message",
]