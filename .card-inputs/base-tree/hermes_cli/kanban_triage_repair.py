"""A card in ``triage`` is repaired by a mechanism, not by waiting for the owner.

Owner ruling 12.12.2026 (``/home/hermes/.hermes/durable/kanban/orchestrator-auto-triage.md``
§6): a card the lifetime gate sent to ``triage`` (event ``sent_to_triage``) must get the
same treatment as a stuck card — a decision card that diagnoses it and, when the correct
decision fits the protocol's boundaries, *applies* it without a human in the loop. The
gap this module closes: ``_send_to_triage`` was the route's final stop; between the
analysis-rounds limit and the owner there was no "decide and apply" step.

The tick is deterministic — it never calls a model. Per candidate card:

1. no decision card yet → create one for ``kanban.analysis_profile`` (``analysis_of``
   event with ``analysis_kind: "triage_repair"``, parent of the stuck card) and record
   ``triage_repair_routed`` on the stuck card;
2. decision card still open → skip (one open decision per card);
3. decision card closed → read the ``ТРИАЖ-АВТОПРАВКА`` marker from its run summary
   (last comment when the summary carries none). "да" within the §6 boundaries (≤2 files,
   acceptance criteria unchanged) → append the ``ПРЕДПИСАНИЕ (автоправка N)`` block to the
   stuck card's body, return it to work via ``specify_triage_task``, record
   ``triage_auto_repaired``. Anything else (fail-safe) → one ``ВОПРОС ВЛАДЕЛЬЦУ`` comment
   and a ``triage_escalated_owner`` event; the card stays in ``triage``.

Cards a human filed directly into ``triage`` (no ``sent_to_triage``) are never touched —
their path stays ``specify``/``decompose``. The auto-repair budget is
``triage_repair_max_rounds`` per card between body rebuilds; the next failure escalates.
A decision card is itself an analysis card, so depth stays 1: the tick skips any card
``kanban_card_lifetime._is_analysis_card`` recognises.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from hermes_cli.kanban_card_lifetime import (
    ANALYSIS_PRIORITY,
    PROTOCOL_REFERENCE,
    _is_analysis_card,
    analysis_body,
    analysis_settings,
    lifetime_stats,
)

logger = logging.getLogger(__name__)

AUTHOR = "triage-repair"
# Auto-repairs per card between body rebuilds; the next failure escalates (§6).
DEFAULT_MAX_ROUNDS = 1
# Cards one tick may act on per board, bounding a tick's writes.
DEFAULT_PER_TICK = 2

ESCALATION_PREFIX = "ВОПРОС ВЛАДЕЛЬЦУ"
_UNRECOGNIZED_QUESTION = "формат маркера не распознан — решение за владельцем"
_BUDGET_SPENT_QUESTION = (
    "бюджет автоправок исчерпан: автоправка уже применялась и та же неудача вернулась — "
    "решение за владельцем"
)
_DECISION_TRIAGED_QUESTION = (
    "карточка-решение сама попала в триаж и не дала маркера — решение за владельцем"
)

# The marker contract is verbatim from the protocol §6 (owner-frozen wording; do not
# reword). "да" is only "да" when every line is present and inside the boundaries;
# anything unrecognised is "no" (fail-safe).
_YES_RE = re.compile(r"^ТРИАЖ-АВТОПРАВКА:[ \t]*да[ \t]*$", re.MULTILINE)
_NO_RE = re.compile(r"^ТРИАЖ-АВТОПРАВКА:[ \t]*нет[ \t]*$", re.MULTILINE)
# `[ \t]*` (not `\s*`) around the capture: `\s` crosses the newline and would let an
# empty "ФАЙЛЫ:" line swallow the next line as its value — a missing field must
# fail the marker, not borrow its neighbour.
_FILES_RE = re.compile(r"^ФАЙЛЫ:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
_CRITERION_RE = re.compile(r"^КРИТЕРИЙ:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
_DECISION_RE = re.compile(r"^РЕШЕНИЕ:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
_QUESTION_RE = re.compile(r"^ВОПРОС ВЛАДЕЛЬЦУ:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
_CRITERION_UNCHANGED = "без изменений"

# Fallback mandate text when the protocol file is not on this host: the §6 contract,
# verbatim, so the decision card's worker still sees the marker rules it must emit.
_MANDATE_FALLBACK = """Карточка в триаже: решается механизмом, а не человеком.

Карточка, попавшая в триаж машинным путём (событие `sent_to_triage` от лимита
разборов), получает карточку-решение с тем же протоколом диагноза (разделы 1–3), но
с расширенным мандатом: выбрать правильное решение **и применить его**, если оно
укладывается в границы ниже. Человек подключается только по пункту 4.4.

Маркер выхода карточки-решения (строго эти строки, в `summary` при `kanban_complete`,
при отсутствии — в последнем комментарии):

```
ТРИАЖ-АВТОПРАВКА: да
ФАЙЛЫ: <путь 1>[, <путь 2>]
КРИТЕРИЙ: без изменений
РЕШЕНИЕ: <одна строка: что именно править>
```

```
ТРИАЖ-АВТОПРАВКА: нет
ВОПРОС ВЛАДЕЛЬЦУ: <один вопрос, на который может ответить только владелец>
```

«Да» допустимо, только если одновременно: дефект назван проверкой как один конкретный с
конкретным местом правки; критерии приёмки не меняются; правка ≤2 файлов (плюс их
тесты); решение не меняет объём, приоритет, отмену или ценность работы для владельца;
нет внешней зависимости (доступ, данные, ответ третьей стороны). Всё остальное — «нет»
(fail-safe: нет маркера или он нечитаем = «нет»)."""


@dataclass(frozen=True)
class TriageMarker:
    """The parsed ``ТРИАЖ-АВТОПРАВКА`` marker. ``yes`` only when every §6 boundary holds."""

    yes: bool
    files: list[str] = field(default_factory=list)
    decision: str = ""
    question: str = ""


def parse_marker(text: Optional[str]) -> TriageMarker:
    """Parse the §6 marker from a decision card's summary/comment. Fail-safe: anything
    that is not a fully valid "да" block is "нет"."""
    text = text or ""
    if not _YES_RE.search(text):
        match = _QUESTION_RE.search(text) if _NO_RE.search(text) else None
        return TriageMarker(
            yes=False,
            question=(match.group(1).strip() if match else _UNRECOGNIZED_QUESTION),
        )
    files_match = _FILES_RE.search(text)
    criterion_match = _CRITERION_RE.search(text)
    decision_match = _DECISION_RE.search(text)
    files = [p.strip() for p in (files_match.group(1).split(",") if files_match else []) if p.strip()]
    if (
        files_match is not None
        and 1 <= len(files) <= 2
        and criterion_match is not None
        and criterion_match.group(1).strip() == _CRITERION_UNCHANGED
        and decision_match is not None
        and decision_match.group(1).strip()
    ):
        return TriageMarker(
            yes=True, files=files, decision=decision_match.group(1).strip(),
        )
    return TriageMarker(yes=False, question=_UNRECOGNIZED_QUESTION)


def _body_rebuild_anchor(conn: sqlite3.Connection, task_id: str) -> int:
    """Unix time of the card's last *human* body rebuild.

    Only ``edited`` events touching the body count — the same rebuild convention as
    ``kanban_card_lifetime._anchor`` minus ``sent_to_triage``: a machine triage hand-off
    is not a claim that the shape changed, and the mechanism's own ``specified`` event
    must not reset the auto-repair budget it just spent (that would make the budget
    self-erasing and the repair loop unbounded).
    """
    row = conn.execute(
        "SELECT MAX(COALESCE(created_at, 0)) AS anchor FROM task_events "
        "WHERE task_id = ? AND kind = 'edited' AND payload LIKE '%body%'",
        (task_id,),
    ).fetchone()
    return int((row["anchor"] if row else 0) or 0)


def _count_since(conn: sqlite3.Connection, task_id: str, kind: str, anchor: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM task_events WHERE task_id = ? AND kind = ? "
        "AND created_at >= ?",
        (task_id, kind, anchor),
    ).fetchone()
    return int(row["n"] if row else 0)


# A decision card counts as still open while it is being worked (todo/ready/running).
# "triage" is NOT open: the decision card itself fell over, and the stuck card must
# not wait behind it — `_repair_one` escalates in that case (D2).
_DECISION_OPEN_STATUSES = ("todo", "ready", "running", "blocked")


def _candidates(conn: sqlite3.Connection, limit: int) -> list[str]:
    """Actionable triage cards the mechanism owns, oldest first, up to *limit* actions.

    A card is *actionable* when it was machine-triaged (``sent_to_triage``), is not
    already escalated since the last body rebuild, is not itself an analysis card
    (depth 1 — the mechanism does not own it), and has no decision card still being
    worked. This filtering happens *before* the action budget is applied: an already
    escalated or pending card can never starve a fresh one of a ``per_tick`` slot
    (the D1 slot-waste), so ``limit`` counts decisions taken, not cards scanned.

    Cards a human filed straight into ``triage`` have no ``sent_to_triage`` event and
    stay on the ``specify``/``decompose`` path — the boundary the owner ruling draws.
    """
    rows = conn.execute(
        "SELECT t.id FROM tasks t WHERE t.status = 'triage' "
        "AND EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id "
        "            AND e.kind = 'sent_to_triage') "
        "ORDER BY t.created_at ASC, t.id ASC"
    ).fetchall()
    actionable: list[str] = []
    for row in rows:
        task_id = row["id"]
        anchor = _body_rebuild_anchor(conn, task_id)
        if _count_since(conn, task_id, "triage_escalated_owner", anchor):
            continue
        if _is_analysis_card(conn, task_id):
            continue
        decision = _decision_card(conn, task_id, anchor)
        if decision is not None and decision[1] in _DECISION_OPEN_STATUSES:
            continue
        actionable.append(task_id)
    return actionable[:max(1, int(limit))]


def _decision_card(conn: sqlite3.Connection, task_id: str, anchor: int) -> Optional[tuple[str, str]]:
    """The latest triage-repair decision card for ``task_id`` created after *anchor*.

    Filtered on ``analysis_kind`` so a closed *lifetime* разбор (which is how the card
    normally reached triage) is never mistaken for a decision card: its summary carries
    no ``ТРИАЖ-АВТОПРАВКА`` marker and would fail-safe into a premature escalation.
    """
    row = conn.execute(
        "SELECT p.id, p.status FROM task_links l JOIN tasks p ON p.id = l.parent_id "
        "WHERE l.child_id = ? AND p.created_at >= ? "
        "  AND EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = p.id "
        "              AND e.kind = 'analysis_of' "
        "              AND json_extract(e.payload, '$.analysis_of') = ? "
        "              AND json_extract(e.payload, '$.analysis_kind') = 'triage_repair') "
        "ORDER BY p.created_at DESC, p.id DESC LIMIT 1",
        (task_id, anchor, task_id),
    ).fetchone()
    return (row["id"], row["status"]) if row is not None else None


def _marker_source(conn: sqlite3.Connection, card_id: str) -> str:
    """The decision card's marker text: its run summary, else its last comment."""
    row = conn.execute(
        "SELECT summary FROM task_runs WHERE task_id = ? AND summary IS NOT NULL "
        "AND summary != '' ORDER BY id DESC LIMIT 1",
        (card_id,),
    ).fetchone()
    if row is not None and row["summary"]:
        return str(row["summary"])
    row = conn.execute(
        "SELECT body FROM task_comments WHERE task_id = ? ORDER BY id DESC LIMIT 1",
        (card_id,),
    ).fetchone()
    return str(row["body"]) if row is not None and row["body"] else ""


def _mandate_text() -> str:
    """Protocol §6 verbatim (the decision card's extended mandate), read live from the
    protocol file; the embedded copy is the fallback for hosts without it."""
    try:
        raw = Path(PROTOCOL_REFERENCE).read_text(encoding="utf-8")
        start = raw.find("## 6.")
        if start != -1:
            end = raw.find("\n## ", start + 1)
            section = (raw[start:end] if end != -1 else raw[start:]).strip()
            if section:
                return section
    except OSError:
        pass
    return _MANDATE_FALLBACK


def _decision_body(conn: sqlite3.Connection, task_id: str) -> str:
    from hermes_cli.kanban_db import get_task

    task = get_task(conn, task_id)
    title = (task.title if task is not None else "") or ""
    assignee = (task.assignee if task is not None else "") or ""
    stats = lifetime_stats(conn, task_id)
    body = analysis_body(
        task_id,
        title=title,
        assignee=assignee,
        stats=stats,
        reason="карточка в триаже по машинному решению (лимит разборов) — нужен механизм-решение",
        split_required=False,
    )
    return (
        body
        + "\n## Мандат: карточка в триаже (протокол, раздел 6 — дословно)\n\n"
        + _mandate_text()
        + "\n"
    )


def _create_decision_card(conn: sqlite3.Connection, task_id: str) -> str:
    """Create the decision card (parent of the stuck card) and journal both ends."""
    from hermes_cli.kanban_db import _append_event, _link, create_task, write_txn

    settings = analysis_settings()
    reason = "карточка в триаже по машинному решению — нужен механизм-решение"
    with write_txn(conn):
        card = create_task(
            conn,
            title=f"Триаж-решение карточки {task_id}",
            body=_decision_body(conn, task_id),
            assignee=settings.profile,
            created_by=AUTHOR,
            creator_task_id=task_id,
            priority=ANALYSIS_PRIORITY,
            max_runtime_seconds=settings.max_runtime_seconds,
            # The decision card reads the board and edits one linked card; it writes no
            # code, so it must not claim a worktree.
            workspace_kind="scratch",
        )
        _link(conn, card, task_id)
        _append_event(
            conn, card, "analysis_of",
            {"analysis_of": task_id, "analysis_kind": "triage_repair", "reason": reason},
        )
        _append_event(
            conn, task_id, "triage_repair_routed",
            {"analysis_card": card, "reason": reason},
        )
    return card


def _apply_repair(
    conn: sqlite3.Connection, task_id: str, card_id: str, marker: TriageMarker, round_no: int,
) -> bool:
    """Append the prescription block and return the card to work; False when the card
    left ``triage`` under us (``specify_triage_task`` is the atomic triage→todo gate)."""
    from hermes_cli.kanban_db import _append_event, add_comment, get_task, specify_triage_task

    task = get_task(conn, task_id)
    old_body = (task.body if task is not None else "") or ""
    block = (
        f"\n## ПРЕДПИСАНИЕ (автоправка {round_no})\n"
        f"РЕШЕНИЕ: {marker.decision}\n"
        f"ФАЙЛЫ: {', '.join(marker.files)}\n"
    )
    if not specify_triage_task(conn, task_id, body=old_body + block, author=AUTHOR):
        return False
    _append_event(
        conn, task_id, "triage_auto_repaired",
        {"analysis_card": card_id, "files": marker.files, "round": round_no},
    )
    add_comment(
        conn, task_id, AUTHOR,
        "ТРИАЖ-АВТОПРАВКА применена карточкой-решением "
        f"`{card_id}` (круг {round_no}):\n{block}",
    )
    return True


def _escalate(conn: sqlite3.Connection, task_id: str, question: str) -> None:
    """One owner question, one event; the card stays in ``triage`` untouched."""
    from hermes_cli.kanban_db import _append_event, add_comment

    add_comment(conn, task_id, AUTHOR, f"{ESCALATION_PREFIX}: {question}")
    _append_event(conn, task_id, "triage_escalated_owner", {"question": question})


def _repair_one(conn: sqlite3.Connection, task_id: str, *, max_rounds: int) -> bool:
    """One card, one action; True when the tick wrote anything for it."""
    anchor = _body_rebuild_anchor(conn, task_id)
    if _count_since(conn, task_id, "triage_escalated_owner", anchor):
        return False
    # Глубина 1: a decision card is an analysis card; a failed one must not earn a
    # decision card of its own (the same leaf rule as the lifetime gate).
    if _is_analysis_card(conn, task_id):
        return False
    repairs = _count_since(conn, task_id, "triage_auto_repaired", anchor)
    decision = _decision_card(conn, task_id, anchor)
    if decision is None:
        if repairs >= max_rounds:
            _escalate(conn, task_id, _BUDGET_SPENT_QUESTION)
            return True
        _create_decision_card(conn, task_id)
        return True
    card_id, status = decision
    if status == "triage":
        # The decision card itself fell to triage and can never give a marker; the
        # stuck card must not wait behind it forever (D2) — escalate it now.
        _escalate(conn, task_id, _DECISION_TRIAGED_QUESTION)
        return True
    if status not in ("done", "archived"):
        return False
    if repairs >= max_rounds:
        # The budget is spent and the same defect is back in triage: the second
        # failure escalates (§6), no second repair, no new decision card.
        _escalate(conn, task_id, _BUDGET_SPENT_QUESTION)
        return True
    marker = parse_marker(_marker_source(conn, card_id))
    if marker.yes:
        return _apply_repair(conn, task_id, card_id, marker, repairs + 1)
    _escalate(conn, task_id, marker.question)
    return True


def triage_repair_tick(
    conn: sqlite3.Connection,
    *,
    enabled: bool = True,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    per_tick: int = DEFAULT_PER_TICK,
) -> int:
    """One deterministic pass over machine-triaged cards; returns actions taken.

    Fail-open per card: a bookkeeping error on one card is logged and the loop
    continues — the same contract as the lifetime gate.
    """
    if not enabled:
        return 0
    actions = 0
    for task_id in _candidates(conn, max(1, int(per_tick))):
        try:
            if _repair_one(conn, task_id, max_rounds=max(0, int(max_rounds))):
                actions += 1
        except Exception:  # health: allow BLE001 -- fail-open is the contract
            logger.exception("triage repair failed open for %s", task_id)
    return actions


__all__ = [
    "AUTHOR",
    "DEFAULT_MAX_ROUNDS",
    "DEFAULT_PER_TICK",
    "ESCALATION_PREFIX",
    "TriageMarker",
    "parse_marker",
    "triage_repair_tick",
]
