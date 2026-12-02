"""Lifetime budget of a card: how many attempts it has already had.

The per-run caps bound one attempt and nothing bounds the card. ``reclaim_task``
documents "fresh retry budget"; ``unblock``, ``reassign`` and ``complete`` reset
``consecutive_failures``; and a review round-trip closes a *normal* run, so the failure
breaker never sees it. A card that cannot finish therefore has no ceiling at all —
``t_d5be3b9a`` ran 13 times (4 review round-trips, 4 budget stops, 3 operator reclaims)
and ended with ``consecutive_failures = 0``, holding the only weekday slot.

This module adds the missing ceiling, counted from ``task_runs`` rather than stored: no
schema change, nothing to keep in sync, and the numbers already exist. Before a spawn,
``escalate_if_stuck`` asks whether this card has had more attempts than one card should;
if it has, the card leaves the lane for ``triage`` with a note naming the arithmetic
instead of being spawned a fourth time.

The count restarts at the card's last *rebuild* — a body edit or a previous triage
hand-off — because that is the moment the author claims the shape changed. Without that
anchor a rebuilt card could never run again; with it, the marker has to be earned by an
edit, not asserted once.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Optional

logger = logging.getLogger(__name__)

# A card that cannot finish inside three attempts is not unlucky, it is misshapen.
RUNS_LIMIT = 3
# Two budget stops mean the same card hit the same wall twice: the estimate is wrong.
BUDGET_STOPS_LIMIT = 2
# Two returns from review mean the acceptance surface is wrong, not the work.
REVIEW_RETURNS_LIMIT = 2

COMMENT_TAG = "**card-lifetime**"
_BUDGET_ERROR_PREFIX = "Iteration budget exhausted"


def _anchor(conn: sqlite3.Connection, task_id: str) -> int:
    """Unix time of the card's last rebuild: latest body edit or triage hand-off."""
    row = conn.execute(
        "SELECT MAX(COALESCE(created_at, 0)) AS anchor FROM task_events "
        "WHERE task_id = ? AND (kind = 'sent_to_triage' "
        "OR (kind = 'edited' AND payload LIKE '%body%'))",
        (task_id,),
    ).fetchone()
    return int((row["anchor"] if row else 0) or 0)


def lifetime_stats(conn: sqlite3.Connection, task_id: str) -> dict:
    """Attempts since the card's last rebuild (and since the gate went live).

    The activation cutoff keeps the board's history out of the count: a card that
    looped before the gate existed is not retroactively broken, but a card that loops
    after it trips within three runs.
    """
    from hermes_cli.kanban_db_sizing import GATE_SINCE

    anchor = max(_anchor(conn, task_id), int(GATE_SINCE))
    # A spawn the *host* refused never reached the card: the worker never started, no
    # model call was made, and the same refusal will repeat the next tick. Counting it
    # would send a perfectly shaped card to ``triage`` for a broken host. A ``blocked``
    # row is the same kind of non-attempt — it is the record of a wait (a dependency,
    # an input), and three waits in a row say nothing about the card's shape.
    row = conn.execute(
        "SELECT "
        "SUM(CASE WHEN outcome = 'spawn_failed' OR outcome = 'blocked' "
        "OR json_extract(COALESCE(metadata, '{}'), '$.infrastructure') = 1 "
        "THEN 0 ELSE 1 END) AS runs, "
        "SUM(CASE WHEN status = 'reclaimed' THEN 1 ELSE 0 END) AS reclaimed, "
        "SUM(CASE WHEN outcome = 'timed_out' OR error LIKE ? THEN 1 ELSE 0 END) AS budget_stops, "
        "SUM(CASE WHEN outcome = 'changes_requested' THEN 1 ELSE 0 END) AS review_returns "
        "FROM task_runs WHERE task_id = ? AND started_at >= ?",
        (_BUDGET_ERROR_PREFIX + "%", task_id, anchor),
    ).fetchone()
    return {
        "anchor": anchor,
        "runs": int(row["runs"] or 0),
        "reclaimed": int(row["reclaimed"] or 0),
        "budget_stops": int(row["budget_stops"] or 0),
        "review_returns": int(row["review_returns"] or 0),
    }


def escalation_reason(stats: dict) -> Optional[str]:
    """Why this card must not be spawned again, or None when it may.

    One line per breached threshold, so the operator sees which axis tripped instead of
    a single "too many attempts".
    """
    reasons: list[str] = []
    if stats["runs"] >= RUNS_LIMIT:
        reasons.append(f"прогонов с последней пересборки: {stats['runs']} (порог {RUNS_LIMIT})")
    if stats["budget_stops"] >= BUDGET_STOPS_LIMIT:
        reasons.append(
            f"остановов по бюджету: {stats['budget_stops']} (порог {BUDGET_STOPS_LIMIT})"
        )
    if stats["review_returns"] >= REVIEW_RETURNS_LIMIT:
        reasons.append(
            f"возвратов из ревью: {stats['review_returns']} (порог {REVIEW_RETURNS_LIMIT})"
        )
    return "; ".join(reasons) or None


def _comment_body(task_id: str, stats: dict, reason: str) -> str:
    return (
        f"{COMMENT_TAG} карточка исчерпала бюджет попыток и снята с работы до пересборки.\n"
        "\n"
        f"- {reason}\n"
        f"- прогонов: {stats['runs']}, остановов по бюджету: {stats['budget_stops']}, "
        f"возвратов из ревью: {stats['review_returns']}, снятий оператором: {stats['reclaimed']}\n"
        "\n"
        "Счётчик сбрасывается правкой тела: пересоберите карточку (одна проверяемая\n"
        "поставка, ≤4 критерия, фиксированная голова) и верните её в `todo`.\n"
        "Повторный запуск на том же теле вернёт ту же остановку."
    )


def escalate_if_stuck(conn: sqlite3.Connection, task_id: str, *, author: str = "lifetime-gate") -> Optional[str]:
    """Send an over-attempted card to ``triage``; return the reason, or None.

    Called from the dispatch lane before the claim, so the card stops occupying a spawn
    slot without producing a worker. Fail-open on any internal error: a bookkeeping bug
    must not take the board down.
    """
    try:
        from hermes_cli.kanban_db import write_txn, _append_event, add_comment

        stats = lifetime_stats(conn, task_id)
        reason = escalation_reason(stats)
        if reason is None:
            return None
        with write_txn(conn):
            cur = conn.execute(
                "UPDATE tasks SET status = 'triage' "
                "WHERE id = ? AND status IN ('ready', 'todo') AND current_run_id IS NULL",
                (task_id,),
            )
            if cur.rowcount != 1:
                return None
            _append_event(conn, task_id, "sent_to_triage", {"reason": reason, **stats})
        body = _comment_body(task_id, stats, reason)
        if conn.execute(
            "SELECT 1 FROM task_comments WHERE task_id = ? AND body LIKE ? LIMIT 1",
            (task_id, COMMENT_TAG + "%"),
        ).fetchone() is None:
            add_comment(conn, task_id, author, body)
        return reason
    except Exception:
        logger.exception("card lifetime gate failed open for %s", task_id)
        return None


__all__ = [
    "BUDGET_STOPS_LIMIT",
    "COMMENT_TAG",
    "REVIEW_RETURNS_LIMIT",
    "RUNS_LIMIT",
    "escalate_if_stuck",
    "escalation_reason",
    "lifetime_stats",
]
