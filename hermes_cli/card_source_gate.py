#!/usr/bin/env python3
"""card_source_gate — жёсткий гейт источника при постановке карточки.

ЗАЧЕМ. Рабочая карточка, ссылающаяся в теле на источник, который запрещает старт
(манифест аудит-плана: пункт ``state=needs_source`` или ``start_allowed=false``;
или уже на ``release_allowed=false``), гарантированно уходит в блок-петлю «нужен
человек» сразу после постановки. Раньше это ловил только скрипт card-sanity.py
оркестратора, который можно обойти (прямой ``kanban_create``, ``--force-form``).
Этот модуль — необязаемый гейт на самом пути ``create_task`` (единая точка для
CLI, tool и dashboard): блокирует постановку до записи в доску.

Правила:
  * ищет в теле пути ``*.manifest.json`` и читает их ``projects`` (точечно, по
    ключам, упомянутым в теле, либо по всему разделу, если пункт не назван);
  * рабочая карточка НЕ создаётся, если хотя бы один затронутый пункт в
    ``state=needs_source`` / ``start_allowed`` is False, либо весь манифест
    ``release_allowed`` is False и пункты не разрешены;
  * тело, начинающееся с ``## Закрывающая сверка`` (закрывающая сверка) —
    допустимо всегда: приёмка по нему — фиксация состояния, а не запуск работы;
  * жёсткий гейт нельзя обойти ``--force-form``/``allow_duplicate_title`` и т.п.:
    это не порог формы, а запрет на рабочий запуск по негодному входу.
  * если гейт не может прочитать файлы/JSON — НЕ блокирует (health: не мешать
    легитимной постановке из-за недоступного манифеста), возвращает ``checkable=False``.

Класс ``SourceGateVerdict``: ``blocked`` (True=не создавать), ``reason``,
``permissive`` (True — это закрывающая сверка). ``checkable`` — удалось ли проверить.
"""
from __future__ import annotations

import json
import os
import re
from typing import Optional

PATH_RE = re.compile(
    r"(?<![\w/.-])((?:/|~/)[\w./~<>-]{2,180}manifest\.json|(?:[A-Za-z]:[\\/][\w\\/.-]{2,180})manifest\.json)(?![\w-])"
)
CLOSING_HEAD = re.compile(r"^\s*##\s*(?:Закрывающая сверка|Закрывающая проверка|Closing reconciliation)", re.IGNORECASE)
KEY_REF = re.compile(r"\b([A-Za-zА-Яа-яЁё]{1,12}-\d+(?:\.\d+)?)\b")


class Verdict:
    __slots__ = ("blocked", "checkable", "permissive", "reason")

    def __init__(self, blocked=False, permissive=False, checkable=True, reason=""):
        self.blocked = blocked
        self.permissive = permissive
        self.checkable = checkable
        self.reason = reason

    def to_dict(self):
        return {"blocked": self.blocked, "permissive": self.permissive,
                "checkable": self.checkable, "reason": self.reason}


def _expand(p: str) -> str:
    if p.startswith("~/"):
        return os.path.expanduser(p)
    return p


def _mention_keys(projects, body: str):
    """Пункты манифеста, затронутые телом. Если тело называет конкретные ключи
    (ОС-01, R2 и т.п.) — только их; иначе считаем затронутыми все пункты."""
    if not isinstance(projects, dict):
        return set()
    named = {k for k in projects if KEY_REF.search(k)}
    mentioned = set()
    for tok in KEY_REF.findall(body):
        for k in named:
            # точное совпадение ключа либо «ключ:» в тексте
            if k in body and re.search(rf"\b{re.escape(k)}\b", body):
                mentioned.add(k)
    return mentioned or set(named)


def _manifest_blocked(path: str, body: str) -> tuple[bool, str]:
    try:
        with open(_expand(path), encoding="utf-8") as f:
            man = json.load(f)
    except Exception as exc:
        return False, f"не прочитался манифест {path}: {exc}"
    if not isinstance(man, dict):
        return False, ""
    projects = man.get("projects")
    release_allowed = man.get("release_allowed")
    if not isinstance(projects, dict):
        # нет раздела projects — проверяем только общий запрет выпуска
        if release_allowed is False:
            return True, f"манифест {path} закрыт на выпуск (release_allowed=false)"
        return False, ""
    keys = _mention_keys(projects, body)
    blocked = []
    for k in sorted(keys):
        v = projects.get(k)
        if not isinstance(v, dict):
            continue
        if v.get("state") == "needs_source" or v.get("start_allowed") is False:
            blocked.append(f"{k}: state={v.get('state')}, start_allowed={v.get('start_allowed')}")
    if blocked:
        return True, f"источник {path} запрещает старт по предмету карточки: " + ", ".join(blocked)
    if release_allowed is False:
        return True, f"манифест {path} закрыт на выпуск (release_allowed=false)"
    return False, ""


def check_card_source(body: Optional[str]) -> Verdict:
    """Проверить тело на гейт источника при постановке.

    Возвращает ``Verdict``. ``blocked=True`` — рабочую карточку создавать нельзя.
    """
    if not body or not body.strip():
        return Verdict(checkable=False)
    if CLOSING_HEAD.search(body):
        return Verdict(permissive=True, checkable=True, reason="тело — закрывающая сверка")
    found = False
    reasons = []
    for m in PATH_RE.finditer(body):
        p = m.group(1).rstrip(".,;:)}")
        if not p.endswith("manifest.json") or not os.path.isfile(_expand(p)):
            continue
        found = True
        blocked, rsn = _manifest_blocked(p, body)
        if blocked:
            reasons.append(rsn)
    if not found:
        # контекстно: если в теле встречается указание на незакрытый вход,
        # но манифест не найден как локальный файл — блокируем (страхово).
        if re.search(r"needs_source|start_allowed\s*[=:]\s*false", body):
            return Verdict(blocked=True, checkable=True,
                           reason="тело ссылается на незакрытый вход (needs_source / "
                                  "start_allowed=false) без локального манифеста")
        return Verdict(checkable=False)
    if reasons:
        return Verdict(blocked=True, checkable=True, reason="; ".join(reasons))
    return Verdict(checkable=True)


def enforce_card_source(body: Optional[str], *, triage: bool = False) -> None:
    """Жёсткий гейт источника на пути ``create_task`` (единая точка для CLI, tool, dashboard).

    Рабочая карточка со ссылкой на запрещающий старт источник гарантированно уходит в
    блок-петлю; ``--force-form``/``allow_duplicate_title`` его не обходят. ``triage=True``
    исключён: тело там не пишется. Закрывающая сверка допустима (см. ``check_card_source``).
    """
    if triage or not body or not body.strip():
        return
    verdict = check_card_source(body)
    if verdict.blocked:
        raise ValueError(
            "kanban: рабочая карточка не создана — источник запрещает старт "
            f"({verdict.reason}). Рабочий запуск по негодному входу уйдёт в "
            "блок-петлю: сузь до выполнимой поставки, дождись снятия "
            "needs_source либо оформи закрывающей сверкой (тело начинается с "
            "«## Закрывающая сверка»)."
        )
