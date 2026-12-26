"""One visible signal per repeated claim-rejection series (t_32a7df41).

A card stuck in ``ready`` accumulates identical ``claim_rejected`` events silently: the
dispatcher retries every tick, the plan gate refuses every attempt (725 rows over 43 h for
t_6710f2cf), and nobody learns until the board is mined by hand. Once a card has been
refused ``CLAIM_REJECTED_SIGNAL_THRESHOLD`` times for the SAME reason inside
``CLAIM_REJECTED_SIGNAL_WINDOW_SECONDS``, write ONE ``claim_loop_detected`` event that
carries the reason and the count; the notifier delivers it as a visible ping.

One signal per cause, never a ping per refusal: a second threshold crossing with the same
reason finds the first event and stays silent.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Optional

CLAIM_REJECTED_SIGNAL_WINDOW_SECONDS = 15 * 60
CLAIM_REJECTED_SIGNAL_THRESHOLD = 5
CLAIM_LOOP_EVENT_KIND = "claim_loop_detected"


def repeated_claim_rejections(
    conn: sqlite3.Connection, task_id: str, reason: str, *, now: Optional[int] = None,
) -> int:
    """How many ``claim_rejected`` rows this task has with ``reason`` inside the window."""
    stamp = int(time.time()) if now is None else int(now)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM task_events WHERE task_id = ? AND kind = 'claim_rejected' "
        "AND created_at >= ? AND (CASE WHEN json_valid(payload) THEN json_extract(payload, '$.reason') END) = ?",
        (task_id, stamp - CLAIM_REJECTED_SIGNAL_WINDOW_SECONDS, reason),
    ).fetchone()
    return int(row["n"] or 0) if row is not None else 0


def _already_signalled(conn: sqlite3.Connection, task_id: str, reason: str) -> bool:
    """Whether this task already carries the loop signal for the SAME cause."""
    row = conn.execute(
        "SELECT 1 FROM task_events WHERE task_id = ? AND kind = ? "
        "AND (CASE WHEN json_valid(payload) THEN json_extract(payload, '$.reason') END) = ? "
        "LIMIT 1",
        (task_id, CLAIM_LOOP_EVENT_KIND, reason),
    ).fetchone()
    return row is not None


def signal_repeated_claim_rejections(
    conn: sqlite3.Connection, task_id: str, reason: str, *, now: Optional[int] = None,
) -> bool:
    """Append the ONE ``claim_loop_detected`` event when the refusal series crossed the limit.

    Call inside the caller's write transaction, right after the ``claim_rejected`` row was
    appended. Returns True only when this call wrote the signal.
    """
    from hermes_cli.kanban_db import _append_event

    count = repeated_claim_rejections(conn, task_id, reason, now=now)
    if count < CLAIM_REJECTED_SIGNAL_THRESHOLD:
        return False
    if _already_signalled(conn, task_id, reason):
        return False
    _append_event(conn, task_id, CLAIM_LOOP_EVENT_KIND, {
        "reason": reason,
        "count": count,
        "window_seconds": CLAIM_REJECTED_SIGNAL_WINDOW_SECONDS,
        "threshold": CLAIM_REJECTED_SIGNAL_THRESHOLD,
    })
    return True
