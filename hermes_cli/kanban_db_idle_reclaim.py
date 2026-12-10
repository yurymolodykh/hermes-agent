"""Close an attempt that cannot start, instead of waiting for its wall.

The wall (``enforce_max_runtime``) is the right backstop for a run that is working
slowly. It is the wrong answer for a run that never began: on 10.12.2026 one card
burned four full limits of 90 minutes — 5415/5445/5451/5444 s — without a single
tool call, every attempt dying on ``APIConnectionError: Connection error.``
(``max_retries_exhausted`` in each run's ``request_dump``). The provider answered a
direct probe in 1.1 s, so the outage was temporary and the cheapest correct reaction
was to end the attempt at once, type the block, and let a human (or the next attempt)
see the real cause.

The decision itself lives in ``hermes_cli.kanban_run_progress`` (evidence from the
worker's own files). This module is the dispatcher side: it finds such runs, kills the
worker, books the run and parks the card ``blocked``/``capability`` — a typed block a
human acts on, never a silent requeue that spends another wall.

It is a sibling of ``kanban_db_dispatch`` (which may only shrink) and reaches the
dispatcher's own helpers late-bound, exactly as the other reclaim paths do.
"""

from __future__ import annotations

import contextlib
import signal
import sqlite3
import time
from typing import Callable, Optional

from hermes_cli import kanban_run_progress as _krp


def _db():
    """``kanban_db`` late-bound: it imports the dispatcher at module load, so a
    module-level import here would close the cycle."""
    from hermes_cli import kanban_db as _kb

    return _kb


def _worker_home(assignee: Optional[str]) -> Optional[str]:
    """HERMES_HOME of the profile that RUNS this card, resolved as the spawn resolves it.

    The worker process is spawned with ``env["HERMES_HOME"] = resolve_profile_env(assignee)``
    (``kanban_db_dispatch._default_spawn``) and drains its stderr into
    ``<assignee-home>/logs/managed-worker.log``. A multiplexed tick runs in an empty
    context, so its own ``get_hermes_home()`` is the LAUNCH profile's home — reading that
    file is how the transport branch stayed unreachable on the live path (D3). Fall back
    to the tick's own home when the assignee cannot be resolved (unassigned card, or an
    isolated fixture with no profile directory): same behaviour as before, count 0.
    """
    home: Optional[str] = None
    if assignee:
        try:
            from hermes_cli.profiles import normalize_profile_name, resolve_profile_env

            home = str(resolve_profile_env(normalize_profile_name(assignee)))
        except (ImportError, FileNotFoundError, ValueError, TypeError, OSError):
            home = None
    if home is None:
        try:
            from hermes_constants import get_hermes_home

            home = str(get_hermes_home())
        except Exception:
            home = None
    return home


def _evidence(
    task_id: str,
    workspace: Optional[str],
    run_id: Optional[int],
    board: Optional[str],
    worker_pid: Optional[int],
    assignee: Optional[str] = None,
) -> tuple[Optional[bool], int]:
    """``(tool_progress, trailing_transport_errors)`` for this attempt (never raises).

    Transport failures live in the per-profile ``<home>/logs/managed-worker.log``
    (``<kanban-root>/kanban/logs/<task>.log`` is the submitter's, which never sees the
    model's ``API call failed …`` lines), each line tagged ``[pid N]``. The home is the
    ASSIGNEE profile's, not the tick process's (``_worker_home``). Read THAT file,
    narrowed to this attempt's ``worker_pid``, so one worker's outage parks only its own
    run. A missing log (or an absent pid) degrades to 0 — \"no evidence\", never \"idle\".
    """
    progress = _krp.had_tool_progress(workspace, run_id)
    profile_home = _worker_home(assignee)
    log_text = _krp.read_managed_worker_log_tail(profile_home, tail_bytes=_krp.LOG_TAIL_BYTES)
    return progress, _krp.count_trailing_transport_errors(
        log_text, pid=worker_pid,
    )


def reclaim_useless_runs(
    conn: sqlite3.Connection,
    *,
    signal_fn: Optional[Callable[[int, int], None]] = None,
    board: Optional[str] = None,
    now: Optional[float] = None,
) -> list[tuple[str, str]]:
    """Park ``running`` attempts that took no step and cannot take one.

    Returns ``[(task_id, reason)]`` for every card parked this pass. Host-local only
    (a foreign claim's pid proves nothing here), and never beside a possibly-live
    worker: the same CAS guard the timeout sweep uses decides the write.
    """
    from hermes_cli import kanban_db_dispatch as _kbd
    from hermes_cli.kanban_owner_recovery import owner_reclaim_blocked, owner_reclaim_blocked_after_kill

    now = time.time() if now is None else float(now)
    host_prefix = _db()._host_prefix()
    rows = conn.execute(
        "SELECT t.id, t.assignee, t.worker_pid, t.worker_started_at, t.claim_lock, t.workspace_path, "
        "       t.current_run_id, COALESCE(r.started_at, t.started_at) AS active_started_at "
        "FROM tasks t "
        "LEFT JOIN task_runs r ON r.id = t.current_run_id "
        "WHERE t.status = 'running'"
    ).fetchall()

    parked: list[tuple[str, str]] = []
    for row in rows:
        lock = row["claim_lock"] or ""
        if not lock.startswith(host_prefix):
            continue  # another host's pid says nothing about liveness here
        started_at = _db()._to_epoch(row["active_started_at"])
        if started_at is None:
            continue
        if owner_reclaim_blocked(conn, row["id"]):
            continue
        tid = row["id"]
        run_id = _db()._opt_int(_db()._row_get(row, "current_run_id"))
        progress, transport_errors = _evidence(
            tid, row["workspace_path"], run_id, board, worker_pid=row["worker_pid"],
            assignee=_db()._row_get(row, "assignee"),
        )
        verdict = _krp.classify_useless_run(
            run_id=run_id,
            started_at=started_at,
            tool_progress=progress,
            transport_errors=transport_errors,
            now=now,
        )
        if verdict is None:
            continue

        pid = row["worker_pid"]
        fingerprint = _db()._row_get(row, "worker_started_at")
        killed = False
        if pid is not None:
            pid = int(pid)
            kill = _kbd._kill_fn(signal_fn)
            if kill is not None and not (
                _db()._pid_alive(pid) and _kbd._pid_recycled(pid, fingerprint)
            ):
                _kbd._write_stop_reason(
                    "limit_exceeded", task_id=tid, pid=pid, source="reclaim_useless_runs",
                    workspace=row["workspace_path"],
                    detail=f"остановлен: прогон не сделал ни шага ({verdict['reason']})",
                    run_id=run_id,
                )
                with contextlib.suppress(ProcessLookupError, OSError):
                    kill(pid, signal.SIGTERM)
                _kbd._poll_worker_exit(pid, fingerprint)
                if _kbd._worker_alive(pid, fingerprint):
                    killed = _kbd._sigkill(kill, pid)

        error = verdict["error"]
        with _db().write_txn(conn):
            if owner_reclaim_blocked_after_kill(conn, tid, signalled=pid is not None):
                continue
            cur = conn.execute(
                "UPDATE tasks SET status = 'blocked', block_kind = 'capability', "
                "  block_recurrences = COALESCE(block_recurrences, 0) + 1, "
                "  claim_lock = NULL, claim_expires = NULL, worker_pid = NULL, "
                "  worker_started_at = NULL, last_heartbeat_at = NULL, "
                "  consecutive_failures = COALESCE(consecutive_failures, 0) + 1, "
                "  last_failure_error = ? "
                "WHERE id = ? AND status = 'running' AND claim_lock IS ? AND worker_pid IS ?",
                (error[:500], tid, row["claim_lock"], row["worker_pid"]),
            )
            if cur.rowcount != 1:
                continue
            payload = {
                "reason": verdict["reason"],
                "error": error,
                "kind": "capability",
                "idle_seconds": int(now - started_at),
                "transport_errors": transport_errors,
                "tool_progress": progress,
                "sigkill": killed,
                "source": "reclaim_useless_runs",
            }
            run = _db()._end_run(
                conn, tid, outcome="blocked", status="blocked", error=error, metadata=payload,
            )
            _db()._append_event(conn, tid, "blocked", payload, run_id=run)
        parked.append((tid, verdict["reason"]))
        _kbd._release_dead_card_key(tid)
        if pid is not None:
            _kbd._reap_orphan_session(pid, fingerprint, run_id=run_id, task_id=tid, signal_fn=signal_fn)
    return parked


__all__ = ["reclaim_useless_runs"]
