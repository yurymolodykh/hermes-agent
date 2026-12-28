"""Короткий маршрут простых задач для дашборд-API ``POST /api/plugins/kanban/tasks`` (t_98c4b560).

Повторяет шов CLI (``hermes_cli/kanban.py:_cmd_create``): ``decide_simple_route`` до
создания карточки; при ``accepted`` первичная карточка заменяет title/body/пины; гейт
специальной формы ``check_simple_card_form`` (отказ → ``SimpleFormRefusal`` — это
``ValueError``, поэтому ``_value_error_400`` маршрута отдаёт HTTP 400 с текстом отказа),
обход гейта — ``force_form`` с событием ``form_gate_overridden``; составной вход создаёт
первичную и остальные карточки (``idempotency_key`` не наследуется). Непринятый вход
возвращает ``None`` — поведение создания остаётся прежним (общий card-fit гейт на
дашборд не добавляется).
"""

from __future__ import annotations

from typing import Any, Optional


class SimpleFormRefusal(ValueError):
    """Отказ гейта специальной формы: текст — сообщение для HTTP 400."""


def prepare(payload_data: dict, *, force_form: bool) -> Optional[dict]:
    """Решение маршрута + гейт формы для дашборд-входа.

    ``payload_data`` — ``CreateTaskBody.model_dump(exclude={"force_form"})`` (имена полей
    совпадают с параметрами ``kanban_db.create_task``). ``None`` — вход не принят маршрутом
    (обычное создание). Принятый вход — ``{"decision", "cards", "form_gate"}``; отказ гейта
    без ``force_form`` поднимает ``SimpleFormRefusal``.
    """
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


def primary_kwargs(route: dict, payload_data: dict) -> dict:
    """Параметры ``kanban_db.create_task`` первичной карточки: title/body/пины маршрута."""
    primary = route["cards"][0]
    return {**payload_data, "title": primary.title, "body": primary.body,
            "model_override": primary.model_override,
            "provider_override": primary.provider_override}


def remaining_kwargs(route: dict, payload_data: dict) -> list[dict]:
    """Параметры остальных карточек нарезки: те же поля, свои title/body/пины,
    ``idempotency_key`` не наследуется (ключ принадлежит запросу, а не карточке нарезки)."""
    return [{**payload_data, "title": card.title, "body": card.body,
             "model_override": card.model_override,
             "provider_override": card.provider_override,
             "idempotency_key": None}
            for card in route["cards"][1:]]


def override_event(route: dict) -> dict:
    """Payload события ``form_gate_overridden`` (как в CLI: вердикт и замечание гейта)."""
    return {"verdict": route["form_gate"].get("verdict"),
            "note": (route["form_gate"].get("text") or "")[:1000]}


def route_summary(route: dict, primary_id: str, extra_ids: list[str]) -> dict[str, Any]:
    """Блок ``simple_route`` ответа: класс, признак нарезки и все созданные id (как в CLI)."""
    return {"class": route["decision"].cls, "split": route["decision"].split,
            "created_ids": [primary_id, *extra_ids]}
