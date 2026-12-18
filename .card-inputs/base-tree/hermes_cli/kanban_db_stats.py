"""Board-level statistics and per-task age metrics.

Split out of the ``kanban_db`` facade (which may only shrink): these are pure
readers over one connection — no writes, no promotion logic — so they live with
their own tests and keep the facade from growing when a new counter is added.

``by_status``, ``by_assignee`` and ``oldest_ready_age_seconds`` are the shape the
CLI, the dashboard plugin and the diagnostics already read; the scheduled-card
block (``scheduled_total`` / ``scheduled_no_deadline`` / ``scheduled_overdue`` /
``next_wakeups``) is additive and absent-key-safe, so an older caller that only
knows the first three keeps working.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Optional


def _kb():
    from hermes_cli import kanban_db

    return kanban_db


def counts_by_assignee(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """``{assignee: {status: n}}`` over non-archived tasks."""
    counts: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        "SELECT assignee, status, COUNT(*) AS n FROM tasks "
        "WHERE status != 'archived' AND assignee IS NOT NULL "
        "GROUP BY assignee, status"
    ):
        counts.setdefault(row["assignee"], {})[row["status"]] = int(row["n"])
    return counts


def _scheduled_stats(conn: sqlite3.Connection, now: int) -> dict[str, Any]:
    """Parked cards: how many, how many have no deadline, how many are overdue."""
    from hermes_cli import kanban_db_schedule as kbsch

    total = 0
    no_deadline = 0
    overdue = 0
    for row in conn.execute(
        "SELECT id, scheduled_until FROM tasks WHERE status = 'scheduled'"
    ):
        total += 1
        epoch = _kb()._to_epoch(row["scheduled_until"])
        if epoch is None:
            # A card parked before the column existed still carries its deadline
            # in its own notes — that is a deadline, not an anomaly.
            epoch = kbsch.legacy_deadline_from_comments(conn, row["id"], now=now)
        if epoch is None:
            no_deadline += 1
        elif int(epoch) <= now:
            overdue += 1
    return {
        "scheduled_total": total,
        "scheduled_no_deadline": no_deadline,
        "scheduled_overdue": overdue,
        "next_wakeups": kbsch.pending_wakeups(conn),
    }


def _respawn_guarded_stats(conn: sqlite3.Connection, now: int) -> dict[str, Any]:
    """Cards whose newest guard event is still trailing — i.e. the dispatcher is
    currently declining to spawn them. Mirrors the ``respawn_guarded`` rule so
    ``kanban stats`` answers "is anything silently parked?" without a per-task
    diagnostics pass. Absent-key-safe for older callers."""
    rows = conn.execute(
        "SELECT e.task_id AS task_id, e.created_at AS ts, e.payload AS payload "
        "FROM task_events e "
        "WHERE e.kind = 'respawn_guarded' "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM task_events f WHERE f.task_id = e.task_id "
        "  AND f.kind IN ('claimed', 'promoted', 'reclaimed', 'unblocked', 'respawned') "
        "  AND f.id > e.id"
        ") "
        "AND e.id = ("
        "  SELECT MAX(g.id) FROM task_events g "
        "  WHERE g.task_id = e.task_id AND g.kind = 'respawn_guarded'"
        ")"
    ).fetchall()
    by_reason: dict[str, int] = {}
    oldest: Optional[int] = None
    for row in rows:
        payload: dict = {}
        raw = row["payload"]
        if isinstance(raw, dict):
            payload = raw
        elif isinstance(raw, str):
            try:
                payload = json.loads(raw) or {}
            except json.JSONDecodeError:
                # A malformed payload row is bookkeeping noise; the guard still
                # counts, only its reason label falls back to "unknown".
                payload = {}
        reason = str(payload.get("reason") or "unknown")
        by_reason[reason] = by_reason.get(reason, 0) + 1
        ts = _kb()._to_epoch(row["ts"])
        if ts is not None and (oldest is None or ts < oldest):
            oldest = ts
    return {
        "respawn_guarded_total": len(rows),
        "respawn_guarded_by_reason": by_reason,
        "respawn_guarded_oldest_age_seconds": (now - oldest) if oldest is not None else None,
    }


def board_stats(conn: sqlite3.Connection) -> dict:
    """Per-status + per-assignee counts, the oldest ``ready`` age and parked deadlines."""
    by_status: dict[str, int] = {}
    for row in conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks "
        "WHERE status != 'archived' GROUP BY status"
    ):
        by_status[row["status"]] = int(row["n"])

    by_assignee = counts_by_assignee(conn)

    oldest_row = conn.execute(
        "SELECT MIN(created_at) AS ts FROM tasks WHERE status = 'ready'"
    ).fetchone()
    now = int(time.time())
    oldest_ready_age = (
        (now - int(oldest_row["ts"]))
        if oldest_row and oldest_row["ts"] is not None else None
    )

    return {
        "by_status": by_status,
        "by_assignee": by_assignee,
        "oldest_ready_age_seconds": oldest_ready_age,
        "now": now,
        **_scheduled_stats(conn, now),
        **_respawn_guarded_stats(conn, now),
    }


def closure_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Честная метрика закрытия: создано / закрыто.

    Аудит платформы (12.2026) зафиксировал занижение метрики «создано X / закрыто Y»:
    учёт шёл только по `status='done'` и игнорировал `archived`, хотя это терминальное
    закрытие. Формально закрыто = `done` (достигнут вердикт) **плюс** `archived`
    (архивировано — тоже терминально, работа не в очереди). `archived` не «потеря»:
    оно так же снимает карточку с доски, как `done`.

    Считает всё по всей таблице (архив тоже входит — именно его игнорирование
    занижало цифру). Для метрики закрытия важны и `done`, и `archived`; остальные
    статусы приводятся справочно через ``total``, а ``open`` = `total - done - archived`.
    """
    rows = conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")
    total = 0
    done = 0
    archived = 0
    for row in rows:
        total += int(row["n"])
        if row["status"] == "done":
            done = int(row["n"])
        elif row["status"] == "archived":
            archived = int(row["n"])
    return {
        "total": total,
        "done": done,
        "archived": archived,
        # Формальное терминальное закрытие — и то и другое.
        "terminally_closed": done + archived,
        "open": total - done - archived,
    }


def task_age(task: Any) -> dict:
    """Return age metrics for a single task. All values are seconds or None."""
    now = int(time.time())
    _c, _s, _co = task.created_at, task.started_at, task.completed_at  # from_row coerced
    return {
        "created_age_seconds": now - _c if _c is not None else None,
        "started_age_seconds": now - _s if _s is not None else None,
        "time_to_complete_seconds": _co - (_s or _c) if _co is not None else None,
    }


__all__: tuple[str, ...] = ("board_stats", "closure_counts", "counts_by_assignee", "task_age")
_ = Optional  # keep the typing import meaningful for annotated callers
