"""Короткий маршрут простых задач для дашборд-API ``POST /api/plugins/kanban/tasks`` (t_98c4b560).

Повторяет шов CLI (``hermes_cli/kanban.py:_cmd_create``): ``decide_simple_route`` до
создания карточки; при ``accepted`` первичная карточка получает тело и пины маршрута,
заголовок вызывающего сохраняется дословно (это идентификатор заказа, и create_task
дедуплицирует по нормализованному заголовку — подмена схлопывала разные POST в один id);
гейт специальной формы ``check_simple_card_form`` (отказ → ``SimpleFormRefusal`` — это
``ValueError``, поэтому ``_value_error_400`` маршрута отдаёт HTTP 400 с текстом отказа),
обход гейта — ``force_form`` с событием ``form_gate_overridden``; составной вход создаёт
первичную и остальные карточки (``idempotency_key`` не наследуется), причём заголовок
карточки нарезки несёт различитель «(i/n)» и создаётся с ``allow_duplicate_title``:
карточка нарезки — новая работа, дедуп с чужой живой карточкой для неё не успех.
Непринятый вход возвращает ``None`` — поведение создания остаётся прежним. Исключение
классификатора/гейта — fail-open на легаси-путь: ``None`` + ``log.warning``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

log = logging.getLogger(__name__)

#: Предел длины заголовка карточки нарезки (тот же, что в ``simple_card_form.plan_simple_cards``).
_TITLE_LIMIT = 80
_TRAILING_SPLIT = re.compile(r"\s*\(\d+/\d+\)\s*$")


class SimpleFormRefusal(ValueError):
    """Отказ гейта специальной формы: текст — сообщение для HTTP 400."""


def prepare(payload_data: dict, *, force_form: bool) -> Optional[dict]:
    """Решение маршрута + гейт формы для дашборд-входа.

    ``payload_data`` — ``CreateTaskBody.model_dump(exclude={"force_form"})`` (имена полей
    совпадают с параметрами ``kanban_db.create_task``). ``None`` — вход не принят маршрутом
    (обычное создание). Принятый вход — ``{"decision", "cards", "form_gate"}``; отказ гейта
    без ``force_form`` поднимает ``SimpleFormRefusal``.

    Fail-open (t_0e9d6fd3, Д-2а F4): исключение классификатора или гейта не должно
    превращать POST /tasks в HTTP 500 для всех входов — маршрут отступает на легаси-путь
    (``None``) и пишет предупреждение в лог.
    """
    try:
        return _prepare(payload_data, force_form=force_form)
    except SimpleFormRefusal:
        raise
    except Exception:
        log.warning(
            "kanban dashboard: simple route failed — falling back to legacy create", exc_info=True
        )
        return None


def _prepare(payload_data: dict, *, force_form: bool) -> Optional[dict]:
    from hermes_cli import simple_route
    from hermes_cli.simple_card_form import check_simple_card_form, simple_form_rejection_message

    decision = simple_route.decide_simple_route(
        payload_data.get("title") or "", payload_data.get("body"),
        explicit_model=payload_data.get("model_override"),
        explicit_provider=payload_data.get("provider_override"),
    )
    if not decision.accepted or not decision.cards:
        return None
    cards = list(decision.cards)
    primary = cards[0]
    gate = check_simple_card_form(primary.title, primary.body)
    form_gate = ({"rc": 1, "verdict": "FAIL", "blocked": True, "text": gate.get("text") or ""}
                 if gate.get("blocked") else
                 {"rc": 0, "verdict": "PASS", "blocked": False, "text": ""})
    if form_gate["blocked"] and not force_form:
        raise SimpleFormRefusal(simple_form_rejection_message(gate))
    return {"decision": decision, "cards": cards, "form_gate": form_gate}


def _split_title(card_title: str, index: int, total: int) -> str:
    """Заголовок карточки нарезки с различителем «(i/n)».

    ``plan_simple_cards`` обрезает длинный заголовок до 77 + «…» (и может срезать уже
    добавленный «(i/n)»); различитель возвращаем в пределах того же предела 80 символов,
    чтобы две карточки одной нарезки не делили нормализованный заголовок (Д-2а F1/F2).
    """
    title = " ".join((card_title or "").split())
    suffix = f" ({index}/{total})"
    base = _TRAILING_SPLIT.sub("", title).rstrip("…").rstrip()
    if len(base) + len(suffix) > _TITLE_LIMIT:
        base = base[: _TITLE_LIMIT - len(suffix)].rstrip()
    return base + suffix


def _card_title(route: dict, index: int, payload_data: dict) -> str:
    """Заголовок карточки маршрута: нарезка — с различителем, одиночная — заголовок вызывающего."""
    cards = route["cards"]
    if not route["decision"].split and len(cards) == 1:
        return payload_data.get("title") or ""
    return _split_title(cards[index - 1].title, index, len(cards))


def primary_kwargs(route: dict, payload_data: dict) -> dict:
    """Параметры ``kanban_db.create_task`` первичной карточки маршрута.

    Заголовок вызывающего сохраняется дословно, когда нарезки нет. При нарезке —
    заголовок карточки с различителем «(1/n)» и ``allow_duplicate_title`` (новая работа
    не должна схлопываться с чужой живой карточкой по дедупу заголовка).
    """
    primary = route["cards"][0]
    kwargs = {**payload_data, "title": _card_title(route, 1, payload_data),
              "body": primary.body,
              "model_override": primary.model_override,
              "provider_override": primary.provider_override}
    if route["decision"].split:
        kwargs["allow_duplicate_title"] = True
    return kwargs


def remaining_kwargs(route: dict, payload_data: dict) -> list[dict]:
    """Параметры остальных карточек нарезки: те же поля, свои title/body/пины,
    ``idempotency_key`` не наследуется (ключ принадлежит запросу, а не карточке нарезки),
    заголовок — с различителем «(i/n)», ``allow_duplicate_title`` — карточка нарезки новая."""
    return [{**payload_data, "title": _card_title(route, index, payload_data),
             "body": card.body,
             "model_override": card.model_override,
             "provider_override": card.provider_override,
             "idempotency_key": None,
             "allow_duplicate_title": True}
            for index, card in enumerate(route["cards"][1:], start=2)]


def route_card_kwargs(route: dict, payload_data: dict) -> list[dict]:
    """Все параметры карточек маршрута по порядку: первичная + остальные нарезки."""
    return [primary_kwargs(route, payload_data), *remaining_kwargs(route, payload_data)]


def assert_route_card_new(task_id: str, duplicate_ids: set[str], kwargs: dict) -> None:
    """Совпадение с чужой живой карточкой (дедуп заголовка) — не успех маршрута.

    ``duplicate_ids`` — id живых карточек, которые ``create_task`` вернул бы по дедупу
    до создания новых (снимок «до»). Новая карточка нарезки обязана иметь новый id.
    """
    if task_id in duplicate_ids:
        raise ValueError(
            f"карточка маршрута не создана: create_task вернул существующую карточку {task_id} "
            f"(дедуп заголовка «{(kwargs.get('title') or '')[:80]}»)"
        )


def _idempotent_replay_id(conn, key: Optional[str]) -> Optional[str]:
    """Id уже созданной карточки с тем же ``idempotency_key`` (семантика create_task)."""
    if not key:
        return None
    row = conn.execute(
        "SELECT id FROM tasks WHERE idempotency_key = ? AND status != 'archived' "
        "ORDER BY created_at DESC LIMIT 1",
        (key,),
    ).fetchone()
    return row["id"] if row else None


def _duplicate_ids(conn, kwargs_list: list[dict], find_duplicate_id) -> set[str]:
    """id живых карточек, которые ``create_task`` вернул бы по дедупу заголовка (снимок «до»)."""
    ids: set[str] = set()
    for kwargs in kwargs_list:
        dup = find_duplicate_id(conn, kwargs.get("title") or "")
        if dup:
            ids.add(dup)
    return ids


def create_route_cards(
    conn, route: dict, payload_data: dict, create,
    *, write_txn, find_duplicate_id, append_event,
) -> tuple[str, list[str]]:
    """Карточки простого маршрута одной транзакцией ``write_txn(conn)`` (t_0e9d6fd3).

    Сбой любой карточки нарезки откатывает ВЕСЬ блок (первичная не остаётся сиротой —
    Д-2а F3). Карточка нарезки — новая работа: заголовок с различителем,
    ``allow_duplicate_title`` и проверка, что ``create_task`` вернул НОВЫЙ id, а не чужую
    живую карточку по дедупу заголовка (Д-2а F1/F2). Повтор запроса с тем же
    ``idempotency_key`` возвращает уже созданную первичную карточку и не плодит нарезку.
    """
    kwargs_list = route_card_kwargs(route, payload_data)
    replay_id = _idempotent_replay_id(conn, kwargs_list[0].get("idempotency_key"))
    if replay_id is not None:
        return replay_id, []
    split = bool(route["decision"].split)
    with write_txn(conn):
        duplicate_ids = _duplicate_ids(conn, kwargs_list, find_duplicate_id) if split else set()
        task_id = create(**kwargs_list[0])
        if split:
            assert_route_card_new(task_id, duplicate_ids, kwargs_list[0])
        if route["form_gate"]["blocked"]:
            append_event(conn, task_id, "form_gate_overridden", override_event(route))
        extra_ids: list[str] = []
        for kwargs in kwargs_list[1:]:
            extra_id = create(**kwargs)
            assert_route_card_new(extra_id, duplicate_ids | set(extra_ids), kwargs)
            extra_ids.append(extra_id)
    return task_id, extra_ids


def override_event(route: dict) -> dict:
    """Payload события ``form_gate_overridden`` (как в CLI: вердикт и замечание гейта)."""
    return {"verdict": route["form_gate"].get("verdict"),
            "note": (route["form_gate"].get("text") or "")[:1000]}


def route_summary(route: dict, primary_id: str, extra_ids: list[str]) -> dict[str, Any]:
    """Блок ``simple_route`` ответа: класс, признак нарезки и все созданные id (как в CLI)."""
    return {"class": route["decision"].cls, "split": route["decision"].split,
            "created_ids": [primary_id, *extra_ids]}
