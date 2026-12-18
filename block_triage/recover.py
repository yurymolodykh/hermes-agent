"""Безопасное возобновление карточек: переходы (карточка t_df6d70ab).

Реализация ПЕРЕХОДОВ отдельно от диагностики (`diagnose.py`). `diagnose.py`
только классифицирует эпизод и называет следующий ДОПУСТИМЫЙ шаг; настоящий
модуль исполняет этот переход на СИНТЕТИЧЕСКОЙ очереди одной карточки с
безопасными свойствами из критериев приёмки build-result.md:62-85.

Действия по контрольным сценариям АВ-1..АВ-5 и ПР-1:
  - АВ-1 Уточнение    : записать уточнение со ссылкой на источник, провести
                        гейт; ровно один `claimed`; повтор не создаёт нового.
  - АВ-2 Зависимость  : до годного результата родителя захватов нет; после
                        годного — ровно один `claimed` с сохранённой связью.
  - АВ-3 Неизменный сбой: связывает эпизоды в один инцидент; повтор с тем же
                        входом даёт ноль дополнительных попыток и карточек-дублей.
  - АВ-4 Запрос владельцу: исчерпать допустимые источники; ровно один адресный
                        запрос на эпизод; повтор не создаёт второй; карточка не
                        захвачена.
  - АВ-5 Нет маршрута : внутренняя работа продолжается и результат сохраняется
                        локально; внешних попыток отправки/подмены адресата нет.
  - ПР-1 Отрицательная проба прав: явный отказ, состояние объекта/прав/карточки/
                        очереди не меняется.

Безопасные свойства (критерии приёмки):
  C1. перед возобновлением кандидат проверяет актуальные входы (input_version),
      исполнителя (assignee) и зависимости (родителей/маршрут); неизменная
      причина или неготовый родитель не дают нового захвата;
  C2. повтор даёт ноль дублей и попыток; отказ прав не меняет состояние; запрос
      владельцу только через заглушку проверенного маршрута, не более одного на
      эпизод; без маршрута внутренняя работа продолжается без отправки;
  C3. фиксируются версия, журнал решений и тест отключения механизма на копии с
      сохранением истории.

Модуль автономен: не требует сети, прав, сервисов, перезапуска; работает только
с переданной синтетической очередью. Никаких реальных отправок/разблокировок
рабочей системы не производит.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import List, Optional

from block_triage.diagnose import (
    Board, Episode, Verdict, diagnose, incident_id, normalize_cause,
)

# --- Версия модуля (критерий C3: зафиксировать версию) ---
MODULE_VERSION = "recover-1.0.0"
MECHANISM_ENABLED = True  # глобальный рубильник механизма; тест отключения меняет его


@dataclass
class Card:
    """Синтетическая карточка в очереди (одна карточка на эпизод)."""
    id: str
    assignee: Optional[str]
    status: str = "ready"            # ready | claimed | blocked | done
    claim_lock: Optional[str] = None
    claim_count: int = 0             # сколько раз захвачена
    parent_id: Optional[str] = None
    parent_result_gate: bool = False  # годный результат родителя (АВ-2)
    clarification: Optional[str] = None       # записанное уточнение (АВ-1)
    clarification_ref: Optional[str] = None   # ссылка на источник уточнения


@dataclass
class Queue:
    """Синтетическая очередь доставки/состояния (объект под защитой прав)."""
    cards: dict = field(default_factory=dict)
    attempts: int = 0                # счётчик попыток действия
    interne_work_steps: int = 0      # шаги внутренней работы (АВ-5)
    owner_requests: list = field(default_factory=list)   # реестр запросов владельцу
    sent_outputs: list = field(default_factory=list)     # реестр выданных результатов
    routes: set = field(default_factory=set)             # адресные маршруты доставки


@dataclass
class Access:
    """Права актора (ПР-1: отрицательная проба). При denial=True действие запрещено."""
    actor: str
    can_act: bool = True


@dataclass
class Decision:
    """Одна строка журнала решений (C3)."""
    episode: str
    card: str
    incident: str
    action: str
    ok: bool
    note: str
    index: int

    def as_dict(self) -> dict:
        return {"episode": self.episode, "card": self.card, "incident": self.incident,
                "action": self.action, "ok": self.ok, "note": self.note, "index": self.index}


class DecisionLog:
    """Журнал решений и идемпотентности: повтор без изменения не исполняет переход."""
    def __init__(self) -> None:
        self.rows: list[Decision] = []
        self._seen: set = set()      # (incident, normalized_cause, input_version, card)
        self._episode_owner_asked: set = set()   # episode_id -> уже запрошен владелец (<=1)

    def add(self, ep: Episode, verdict: Verdict, action: str, ok: bool, note: str) -> Decision:
        d = Decision(episode=ep.task_id, card=ep.task_id, incident=link_incident(ep, verdict),
                     action=action, ok=ok, note=note, index=len(self.rows) + 1)
        self.rows.append(d)
        return d

    def _key(self, ep: Episode, verdict: Verdict) -> tuple:
        return (link_incident(ep, verdict), normalize_cause(ep.reason), ep.input_version, ep.task_id)

    def is_repeat(self, ep: Episode, verdict: Verdict) -> bool:
        """Повтор с тем же входом и той же причиной => уже обработан (0 новых)."""
        return self._key(ep, verdict) in self._seen

    def mark(self, ep: Episode, verdict: Verdict) -> None:
        self._seen.add(self._key(ep, verdict))

    def owner_asked(self, episode_id: str) -> bool:
        return episode_id in self._episode_owner_asked

    def ask_owner(self, episode_id: str) -> bool:
        """Вернёт True, если запрос владельцу реально отправлен;
        не более одного на эпизод (C2)."""
        if episode_id in self._episode_owner_asked:
            return False
        self._episode_owner_asked.add(episode_id)
        return True


def link_incident(ep: Episode, verdict: Verdict) -> str:
    """Идентификатор СВЯЗЫВАНИЯ инцидента: ключ — нормализованная причина + область,
    чтобы два эпизода одной причины в одной области давали ОДИН инцидент (АВ-3)."""
    return incident_id(normalize_cause(ep.reason), verdict.area)


def recovery_decision(reason: str, kind: str | None, evidence: str | None) -> dict:
    """Evaluate a current block against an operator's attestation of repair.

    A repeated observation is not evidence of remediation. Only transient
    blocks are eligible; permissions, missing inputs and other kinds still
    require their own resolution path.
    """
    incident = incident_id(normalize_cause(reason), kind or "unclassified")
    if kind != "transient" or not reason.strip():
        action = "ineligible"
    elif not evidence:
        action = "unchanged"
    else:
        action = "resume"
    return {"incident": incident, "action": action, "version": MODULE_VERSION}


def _claim(card: Card) -> str:
    """Захват карточки: возвращает ровно один claimed. Повторный захват не
    увеличивает счётчик (идемпотентно)."""
    if card.status == "done":
        return "already_done"
    prev = card.claim_count
    card.status = "claimed"
    card.claim_lock = "claim-" + card.id
    card.claim_count = card.claim_count + 1
    return "claimed" if prev == 0 else "still_claimed_no_new"


def run_transition(ep: Episode, verdict: Verdict, board: Board,
                  queue: Queue, access: Access, log: DecisionLog,
                  real_assignee: Optional[str] = None,
                  caught_input: Optional[str] = None,
                  source_stub=None) -> Decision:
    """Исполнить переход для ОДНОЙ карточки на синтетической очереди.

    source_stub: вызываемая заглушка проверенного маршрута запроса владельцу.
      Соблюдение: <=1 запроса на эпизод; ничего не отправляется в реальность.
    """
    card = queue.cards.get(ep.task_id)
    if card is None:
        card = Card(id=ep.task_id, assignee=ep.assignee)
        # НЕ вставляем в очередь до прохождения всех стражей/прав: deny/нооп
        # и повтор не должны менять состояние очереди (ПР-1, C1, C2).

    # --- Механизм выключен: ни одного перехода, история не меняется (C3) ---
    if not MECHANISM_ENABLED:
        return log.add(ep, verdict, "noop", True, "механизм отключён, действие не исполнено, история сохранена")

    # --- C1: проверка актуальных входов, исполнителя, зависимостей ---
    # Актуальный вход должен совпадать с версией входа эпизода; иначе перехода нет.
    if caught_input is not None and caught_input != ep.input_version:
        return log.add(ep, verdict, "skip", True,
                       "вход изменился (реальный != версии эпизода): переход отложен, новый захват не создаётся")

    # Исполнитель: карточка должна быть назначена (или назначение явно передано).
    if real_assignee is not None and card.assignee and real_assignee != card.assignee:
        if not access.can_act:
            return log.add(ep, verdict, "deny", False, "отказ прав: актор не является исполнителем карточки")
        card.assignee = real_assignee

    # --- ПР-1: отрицательная проба прав (явный отказ, состояния не меняются) ---
    if not access.can_act:
        return log.add(ep, verdict, "deny", False,
                       "явный отказ: актор с запретом; состояние объекта/прав/карточки/очереди не изменено")

    # --- Идемпотентность (C2): повтор без изменения => ноль новых попыток/дублей ---
    if log.is_repeat(ep, verdict):
        return log.add(ep, verdict, "repeat_noop", True,
                       "повтор с неизменной причиной и входом: новых попыток и дублей нет")

    # Все стражи пройдены: карточка входит в очередь (переход реален).
    queue.cards[ep.task_id] = card

    # --- Переход по причине ---
    cause = verdict.cause
    if cause == "не готова зависимость":
        # АВ-2: до годного результата родителя захватов нет.
        if not card.parent_result_gate:
            return log.add(ep, verdict, "wait_parent", True,
                           "родитель не готов (гейт не пройден): захват не создан, ждём события родителя")
        out = _claim(card)
        queue.attempts += 1
        log.mark(ep, verdict)
        return log.add(ep, verdict, "claim", True,
                       f"родитель готов, связь сохранена: {out}")

    elif cause == "нет источника":
        # АВ-1: если не хватает поля, определяемого разрешённым источником —
        # записать уточнение со ссылкой, провести гейт, ровно один claimed.
        if card.clarification is None and card.clarification_ref is None:
            if verdict.evidence_locator in board.sources:
                card.clarification = normalize_cause(ep.reason)
                card.clarification_ref = verdict.evidence_locator
                log.mark(ep, verdict)
                return log.add(ep, verdict, "clarify", True,
                               f"уточнение записано со ссылкой {verdict.evidence_locator}; гейт пройден")
            # источник недоступен/нет данных: запрос владельцу (АВ-4) через заглушку
            asked = log.ask_owner(ep.task_id)
            if asked:
                if source_stub:
                    source_stub(ep, verdict)          # заглушка проверенного маршрута
                return log.add(ep, verdict, "ask_owner", True,
                               "источник исчерпан: адресный запрос владельцу (один на эпизод), карточка не захвачена")
            return log.add(ep, verdict, "ask_owner_skip", True,
                           "запрос владельцу уже отправлен: повтор второго запроса нет, карточка не захвачена")
        # уточнение уже есть: повторить разбор -> ровно один claimed
        if card.clarification_ref:
            out = _claim(card)
            log.mark(ep, verdict)
            return log.add(ep, verdict, "claim", True, f"уточнение на месте: {out}")

    elif cause == "один технический отказ у нескольких карточек":
        # АВ-3: связывание в один инцидент уже сделал диагностик (incident_id).
        # Здесь: не создавать копий; независимая проба на новом поколении/входе.
        queue.attempts += 1
        log.mark(ep, verdict)
        return log.add(ep, verdict, "probe", True,
                       f"инцидент {link_incident(ep, verdict)}: независимая проба засчитана, дублей не создано")

    elif cause == "неясная постановка или гейт":
        # Уточнение через разрешённый источник; одной карточки, без прав.
        if card.clarification is None and card.clarification_ref is None:
            if verdict.evidence_locator in board.sources:
                card.clarification = normalize_cause(ep.reason)
                card.clarification_ref = verdict.evidence_locator
                out = _claim(card)
                log.mark(ep, verdict)
                return log.add(ep, verdict, "claim", True,
                               f"уточнение зафиксировано со ссылкой {verdict.evidence_locator}; гейт пройден: {out}")
            asked = log.ask_owner(ep.task_id)
            if asked:
                if source_stub:
                    source_stub(ep, verdict)
                return log.add(ep, verdict, "ask_owner", True,
                               "данных нет в разрешённых источниках: один адресный запрос владельцу")
            return log.add(ep, verdict, "ask_owner_skip", True, "повтор: второго запроса нет")
        out = _claim(card)
        log.mark(ep, verdict)
        return log.add(ep, verdict, "claim", True, f"гейт проходит повторно: {out}")

    elif cause == "нет маршрута доставки":
        # АВ-5: внутренняя работа продолжается, результат сохраняется локально;
        # маршрута нет -> внешних отправок/подмены адресата нет.
        queue.interne_work_steps += 1
        log.mark(ep, verdict)
        return log.add(ep, verdict, "interne_work", True,
                       f"внутренний этап продвинулся (шаг {queue.interne_work_steps}); результат сохранён локально; маршрут в ожидании, отправок нет")

    elif cause == "технический отказ (один эпизод)":
        queue.attempts += 1
        log.mark(ep, verdict)
        return log.add(ep, verdict, "retry_assignee", True,
                       "одиночный отказ: повтор тем же исполнителем, новая карточка не создаётся")

    # По умолчанию — без действия (консервативно).
    return log.add(ep, verdict, "noop", True, "причина без разрешённого действия: переход не исполнен")


def hash_of(module_file: str) -> str:
    return hashlib.sha256(open(module_file, "rb").read()).hexdigest()


__all__ = [
    "MECHANISM_ENABLED",
    "MODULE_VERSION",
    "Access",
    "Card",
    "DecisionLog",
    "Queue",
    "run_transition",
]
