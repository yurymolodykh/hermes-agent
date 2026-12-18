# -*- coding: utf-8 -*-
"""Детерминированный разбор блокировок карточек (карточка t_ffa78f84).

Отделяет ДИАГНОСТИКУ от действий восстановления: модуль только классифицирует
эпизод блокировки и называет следующий ДОПУСТИМЫЙ шаг; он не разблокирует,
не пересоздаёт карточки и не вызывает модель. Модель (штатная локальная) может
лишь формулировать предложение по готовому вердикту — разрешение действий
полностью детерминировано правилами ниже.

Правила (сводка build-result.md:62–85, MISSION-INPUTS/build-result-62-85.md):
  1. не готова зависимость   -> ждать события родителя; новых работ нет;
  2. нет источника           -> проверить допущенный локатор, версию, прежние попытки;
  3. один отказ у нескольких -> связать эпизоды в один инцидент, не дублировать;
  4. неясная постановка/гейт -> предложить узкое уточнение (только предложение);
  5. нет маршрута доставки   -> вопрос остаётся внутренним, внутренняя работа идёт.

Связывание инцидентов: incident_id = sha1(норм. причина | область). Два эпизода
одной причины в одной области дают один incident_id. Повтор без изменений
(та же карточка, та же норм. причина, тот же input_version) не создаёт работ.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Optional

# Нормализация причины: строчные буквы, все буквенно-цифровые токены.
_TOKEN_RE = re.compile(r"[а-яa-z0-9]+")

CAUSE_DEPENDENCY = "не готова зависимость"
CAUSE_NO_SOURCE = "нет источника"
CAUSE_SHARED_FAILURE = "один технический отказ у нескольких карточек"
CAUSE_UNCLEAR = "неясная постановка или гейт"
CAUSE_NO_ROUTE = "нет маршрута доставки"
CAUSE_SINGLE_FAILURE = "технический отказ (один эпизод)"

NEXT_STEP = {
    CAUSE_DEPENDENCY: "ждать события родителя (recompute_ready); новых работ не создавать",
    CAUSE_NO_SOURCE: "проверить допущенный локатор, версию входа и прежние попытки; при отсутствии локатора запросить локальную передачу",
    CAUSE_SHARED_FAILURE: "связать эпизоды в один инцидент; не дублировать ремонт на каждую карточку",
    CAUSE_UNCLEAR: "предложить узкое уточнение (только предложение; разрешение действий не выдаётся)",
    CAUSE_NO_ROUTE: "оставить вопрос внутренним; внутренняя работа продолжается",
    CAUSE_SINGLE_FAILURE: "повтор тем же исполнителем без создания новых работ",
}


def normalize_cause(reason: str) -> str:
    """Детерминированная нормализация причины для связывания инцидентов."""
    tokens = _TOKEN_RE.findall((reason or "").lower().replace("ё", "е"))
    return "|".join(tokens) if tokens else "пусто"


@dataclass
class Episode:
    """Один эпизод блокировки (синтетическая запись, форма task_events)."""
    task_id: str
    kind: str                      # capability | dependency | needs_input | transient
    reason: str
    area: str                      # область (область отказа), задаётся в записи
    evidence_locator: str          # локатор доказательства (путь/ссылка)
    input_version: str             # версия входа (sha/идентификатор)
    assignee: Optional[str] = None


@dataclass
class Board:
    """Снимок доски для проверки источника, назначения, графа и прежних попыток."""
    sources: set = field(default_factory=set)          # допущенные локаторы
    routes: set = field(default_factory=set)           # известные назначения (профили)
    parents: dict = field(default_factory=dict)        # task_id -> [(parent_id, status)]
    history: list = field(default_factory=list)        # пред. эпизоды (Episode)


@dataclass
class Verdict:
    card: str
    cause: str
    area: str
    input_version: str
    evidence_locator: str
    next_step: str
    incident_id: str
    new_work: bool                 # только признак новизны, не разрешение создавать работу
    checks: dict                   # источник/назначение/граф/прежние попытки

    def as_dict(self) -> dict:
        return {
            "card": self.card, "cause": self.cause, "area": self.area,
            "input_version": self.input_version, "evidence_locator": self.evidence_locator,
            "next_step": self.next_step, "incident_id": self.incident_id,
            "new_work": self.new_work, "checks": self.checks,
        }


def incident_id(cause: str, area: str) -> str:
    return "INC-" + hashlib.sha1(f"{cause}|{area}".encode("utf-8")).hexdigest()[:10]


def diagnose(ep: Episode, board: Board) -> Verdict:
    """Детерминированный вердикт по одному эпизоду. Проверки: граф → источник →
    назначение → прежние попытки → неясная постановка."""
    checks = {"граф": "не проверен", "источник": "не проверен", "назначение": "не проверено", "прежние_попытки": "нет"}

    # 1. Граф: незакрытый родитель => зависимость.
    open_parents = [p for (p, s) in board.parents.get(ep.task_id, []) if s != "done"]
    if ep.kind == "dependency" or open_parents:
        cause = CAUSE_DEPENDENCY
        checks["граф"] = f"незакрытые родители: {open_parents or ['заявлено kind=dependency']}"
    # 2. Источник: локатор должен быть в допущенных.
    elif ep.evidence_locator not in board.sources:
        cause = CAUSE_NO_SOURCE
        checks["источник"] = f"локатор не допущен: {ep.evidence_locator}"
    # 3. Назначение: профиль-получатель должен существовать.
    elif ep.assignee and ep.assignee not in board.routes:
        cause = CAUSE_NO_ROUTE
        checks["назначение"] = f"неизвестное назначение: {ep.assignee}"
    # 4. Неясная постановка/гейт: needs_input или причина без токенов.
    elif ep.kind == "needs_input" or normalize_cause(ep.reason) in ("пусто", ""):
        cause = CAUSE_UNCLEAR
        checks["постановка"] = "needs_input или пустая причина"
    else:
        cause = CAUSE_SHARED_FAILURE if _shared(board, ep) else CAUSE_SINGLE_FAILURE

    # Проверки выполняются независимо от выбранного приоритета причины.
    checks["граф"] = f"незакрытые родители: {open_parents}" if open_parents else "ok"
    checks["источник"] = "ok" if ep.evidence_locator in board.sources else f"локатор не допущен: {ep.evidence_locator}"
    checks["назначение"] = ("не указано" if not ep.assignee else
                             "ok" if ep.assignee in board.routes else f"неизвестное назначение: {ep.assignee}")
    if ep.kind == "dependency" and not open_parents:
        checks["граф"] = "заявлено kind=dependency; незакрытые родители не обнаружены"

    # 5. Прежние попытки: повтор без изменений не создаёт работ.
    repeat = any(
        h.task_id == ep.task_id and normalize_cause(h.reason) == normalize_cause(ep.reason)
        and h.input_version == ep.input_version for h in board.history
    )
    if repeat:
        checks["прежние_попытки"] = "повтор без изменений"
    inc = incident_id(normalize_cause(ep.reason), ep.area)
    return Verdict(card=ep.task_id, cause=cause, area=ep.area,
                   input_version=ep.input_version, evidence_locator=ep.evidence_locator,
                   next_step=NEXT_STEP[cause], incident_id=inc,
                   new_work=not repeat, checks=checks)


def _shared(board: Board, ep: Episode) -> bool:
    """Есть ли пред. эпизод той же норм. причины в той же области на другой карточке."""
    return any(h.task_id != ep.task_id and h.area == ep.area
               and normalize_cause(h.reason) == normalize_cause(ep.reason)
               for h in board.history)


__all__ = ["Episode", "Board", "Verdict", "diagnose", "incident_id", "normalize_cause",
           "CAUSE_DEPENDENCY", "CAUSE_NO_SOURCE", "CAUSE_SHARED_FAILURE",
           "CAUSE_UNCLEAR", "CAUSE_NO_ROUTE", "CAUSE_SINGLE_FAILURE", "NEXT_STEP"]
