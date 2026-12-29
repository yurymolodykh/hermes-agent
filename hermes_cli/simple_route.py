"""Короткий маршрут простых задач на Qwen 4 — интеграционный шов (карточка t_95ce53e4).

Связывает три компонента миссии в один маршрут:

1. ``simple_route_classifier.classify`` — распознаёт простые атомарные классы
   (ocr, field_extraction, web_search, translation, summarization, formatting);
2. ``hermes_cli.simple_card_form`` — специальная форма (Цель/Вход/Результат/
   Локатор/Критерий) и адаптивная нарезка составного входа на независимые
   результаты;
3. пин Qwen 4 — только этот маршрут получает ``model_override``/``provider_override``.

Сложные, неоднозначные, превышающие бюджет и нераспознанные входы НЕ маршрутизируются:
``decide_simple_route`` возвращает ``accepted=False``, и задача остаётся на обычной
декомпозиции. Классификатор консервативен — при сомнении отказывает.

Точки входа (все вызывают ``decide_simple_route``):

* ``tools.kanban_tools._handle_create`` — ручная/агентская (инструмент ``kanban_create``);
* ``hermes_cli.kanban._cmd_create`` — ручная CLI (``hermes kanban create``);
* ``hermes_cli.kanban_db_graph._insert_decomposed_child`` — декомпозиция и
  авто-декомпозиция диспетчера (``allow_split=False``: граф уже есть нарезка,
  многорезультатный ребёнок остаётся на обычной декомпозиции).

Приоритет пинов: явный пин вызывающего > пин маршрута (Qwen 4) > унаследованный
от корня. Гейт специальной формы (``check_simple_card_form``) заменяет общий порог
card-fit для карточек маршрута: форма по построению гарантирует один результат с
наблюдаемым критерием, а card-fit требует разделов, которых в форме нет.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from hermes_cli.simple_card_form import SimpleCardItem, plan_simple_cards
from simple_route_classifier import REJECT_UNCLASSIFIED, classify

#: Пин короткого маршрута: только simples-карточки этого маршрута работают на Qwen 4.
#: Значения — канонические для установки (карточка-владелец миссии поставлена с ними);
#: переопределяются секцией ``kanban.simple_route`` общего конфига (model/provider).
SIMPLE_ROUTE_MODEL = "qwen4-35b-a3b"
SIMPLE_ROUTE_PROVIDER = "qwen4-4090"

#: Форма результата по классу: что карточка обязана выдать и чем это проверить.
#: Критерий наблюдаем (путь с расширением + команда + rc), как требует гейт формы.
_CLASS_FORM: dict[str, dict[str, str]] = {
    "ocr": {
        "result": "распознанный текст исходного изображения/скана",
        "note": "распознанный текст не пуст",
    },
    "field_extraction": {
        "result": "извлечённые поля в структурированном виде",
        "note": "все запрошенные поля присутствуют",
    },
    "web_search": {
        "result": "найденные факты со ссылками на источники",
        "note": "каждый факт снабжён ссылкой на источник",
    },
    "translation": {
        "result": "переведённый текст",
        "note": "перевод не пуст и не совпадает с исходником дословно",
    },
    "summarization": {
        "result": "краткое резюме исходного текста",
        "note": "резюме короче исходника и содержит основную мысль",
    },
    "formatting": {
        "result": "данные в целевом формате",
        "note": "вывод парсится в целевом формате без ошибок",
    },
}

_SENTENCE_RE = re.compile(r"(?<=[.!?;])\s+|\n+")


@dataclass(frozen=True)
class SimpleRouteCard:
    """Одна карточка короткого маршрута: специальная форма + пин Qwen 4."""

    title: str
    body: str
    model_override: Optional[str]
    provider_override: Optional[str]
    cls: str
    rationale: str


@dataclass(frozen=True)
class SimpleRouteDecision:
    """Решение маршрутизации: accepted=False — задача остаётся на обычном пути."""

    accepted: bool
    reason: str
    cls: Optional[str]
    cards: tuple
    split: bool


def resolve_simple_route_pin() -> tuple[str, str]:
    """Пин маршрута: секция ``kanban.simple_route`` общего конфига, иначе дефолты.

    Fail-open: нечитаемый конфиг — дефолтные пины Qwen 4, а не отказ постановки.
    """
    model, provider = SIMPLE_ROUTE_MODEL, SIMPLE_ROUTE_PROVIDER
    try:
        from hermes_cli.kanban_model_pins import _root_config_path, _yaml_load

        section = (_yaml_load(_root_config_path()) or {}).get("kanban")
        if isinstance(section, dict):
            route = section.get("simple_route")
            if isinstance(route, dict):
                model = str(route.get("model") or "").strip() or model
                provider = str(route.get("provider") or "").strip() or provider
    except Exception:  # health: allow BLE001 -- пин не должен становиться точкой отказа
        pass
    return model, provider


def _resolve_pins(
    explicit_model: Optional[str], explicit_provider: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    """Явный пин вызывающего — его собственный выбор, маршрут его не перекрывает."""
    if explicit_model:
        return str(explicit_model), (str(explicit_provider) if explicit_provider else None)
    return resolve_simple_route_pin()


#: Предел длины заголовка карточки нарезки (тот же, что в ``simple_card_form.plan_simple_cards``).
CARD_TITLE_LIMIT = 80
_TRAILING_SPLIT_RE = re.compile(r"\s*\(\d+/\d+\)\s*$")


def split_card_title(card_title: str, index: int, total: int) -> str:
    """Заголовок карточки нарезки с различителем «(i/n)».

    ``plan_simple_cards`` обрезает длинный заголовок до 77 + «…» (и может срезать уже
    добавленный «(i/n)»); различитель возвращаем в пределах того же предела 80 символов,
    чтобы две карточки одной нарезки не делили нормализованный заголовок (Д-2а F1/F2).
    """
    title = " ".join((card_title or "").split())
    suffix = f" ({index}/{total})"
    base = _TRAILING_SPLIT_RE.sub("", title).rstrip("…").rstrip()
    if len(base) + len(suffix) > CARD_TITLE_LIMIT:
        base = base[: CARD_TITLE_LIMIT - len(suffix)].rstrip()
    return base + suffix


def route_card_title(decision: SimpleRouteDecision, cards, index: int, caller_title: str) -> str:
    """Заголовок карточки маршрута: нарезка — с различителем, одиночная — заголовок вызывающего.

    Заголовок вызывающего — идентификатор заказа, и ``create_task`` дедуплицирует по
    нормализованному заголовку: подмена его заголовком формы схлопывала разные заказы в
    один id (Д-2а F1, шов дашборда и шов CLI — Д-2f Н-1).
    """
    cards = list(cards)
    if not decision.split and len(cards) == 1:
        return caller_title or ""
    return split_card_title(cards[index - 1].title, index, len(cards))


def _truncate(text: str, limit: int = 70) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" ,.;:") + "…"


def _item_from_segment(
    segment: str,
    cls: str,
    *,
    goal: Optional[str] = None,
    input_text: Optional[str] = None,
) -> SimpleCardItem:
    """Элемент нарезки по классу: результат, локатор и наблюдаемый критерий."""
    form = _CLASS_FORM[cls]
    locator = f"output/{cls}.txt"
    return SimpleCardItem(
        goal=goal or _truncate(segment),
        input_text=input_text if input_text is not None else segment,
        result=form["result"],
        locator=locator,
        criterion=f"`test -s {locator}` → rc=0 и {form['note']}",
        checks=(f"`test -s {locator}` → rc=0",),
    )


def split_simple_input(text: str, *, goal: Optional[str] = None) -> list:
    """Консервативно режет простой вход на независимые работы.

    Сегмент становится отдельной карточкой только если он САМ классифицируется
    как один из простых классов (независимый результат). Если нарезка не нашла
    двух и более независимых сегментов, вход остаётся одной работой (весь текст
    сохраняется во «Входе» карточки). Пустой список — нарезку применять не к чему.
    """
    text = (text or "").strip()
    if not text:
        return []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    candidates = (
        lines
        if len(lines) > 1
        else [s.strip() for s in _SENTENCE_RE.split(text) if s.strip()]
    )
    accepted: list[tuple[str, str]] = []
    for seg in candidates:
        res = classify(seg)
        if res.accepted and res.cls:
            accepted.append((seg, res.cls))
    if len(accepted) >= 2:
        return [_item_from_segment(seg, cls) for seg, cls in accepted]
    whole = classify(text)
    if whole.accepted and whole.cls:
        seg = accepted[0][0] if accepted else text
        return [_item_from_segment(seg, whole.cls, goal=goal, input_text=text)]
    return []


def decide_simple_route(
    title: str,
    body: Optional[str],
    *,
    explicit_model: Optional[str] = None,
    explicit_provider: Optional[str] = None,
    goal: Optional[str] = None,
    allow_split: bool = True,
) -> SimpleRouteDecision:
    """Решение короткого маршрута для пары (заголовок, тело).

    ``accepted=True`` — карточки по специальной форме с пином маршрута;
    ``accepted=False`` — обычная декомпозиция (сложно/неоднозначно/сверх бюджета/
    не распознано; при ``allow_split=False`` — и многорезультатный вход).
    """
    title = (title or "").strip()
    body = (body or "").strip()
    text = f"{title}\n\n{body}" if body else title
    classification = classify(text)
    if not classification.accepted:
        return SimpleRouteDecision(
            accepted=False, reason=classification.reason, cls=None, cards=(), split=False
        )
    items = split_simple_input(body or title, goal=goal or title or None)
    if not items:
        return SimpleRouteDecision(
            accepted=False, reason=REJECT_UNCLASSIFIED, cls=None, cards=(), split=False
        )
    plans = plan_simple_cards(items)
    if not plans:
        return SimpleRouteDecision(
            accepted=False, reason=REJECT_UNCLASSIFIED, cls=None, cards=(), split=False
        )
    if not allow_split and len(plans) > 1:
        return SimpleRouteDecision(
            accepted=False,
            reason=f"multi_result: {len(plans)} независимых результата — обычная декомпозиция",
            cls=None,
            cards=(),
            split=False,
        )
    model, provider = _resolve_pins(explicit_model, explicit_provider)
    route_cls = classification.cls or ""
    cards = tuple(
        SimpleRouteCard(
            title=p.title,
            body=p.body,
            model_override=model,
            provider_override=provider,
            cls=route_cls,
            rationale=p.rationale,
        )
        for p in plans
    )
    return SimpleRouteDecision(
        accepted=True,
        reason=classification.reason,
        cls=classification.cls,
        cards=cards,
        split=len(cards) > 1,
    )