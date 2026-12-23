"""One visible owner notice for a cron job that keeps failing silently.

Tonight's incident (22–23.12.2026): the mission-autopilot job collected 59
``delivery_outcome='failed'`` rows in 24h and the dump job died with exit code 1 —
and neither fact reached the owner, because a ``local``/suppressed delivery lane
books the failure silently. This module turns those two conditions into ONE notice
through the ordinary delivery path (``_deliver_result``):

* a delivery-failure streak of ``FAILURE_ALERT_THRESHOLD`` (3) consecutive ledger
  rows with ``delivery_outcome='failed'`` for one job → one notice (job id, latest
  error, last successful delivery). The first successful delivery ends the streak
  and re-arms the alert;
* a failed run (``status='failed'`` / script error) whose notice never left the
  process (delivery_outcome is not ``delivered``/``queued``) → one notice per
  failure episode; a successful run re-arms it and is always silent.

Dedup markers live on the job record, so a restart inside a streak cannot repeat
the notice. The alert is sent to the profile's home channel(s) (``deliver="all"``
on a copy of the job), never by a private transport.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger("cron.scheduler")

FAILURE_ALERT_THRESHOLD = 3
#: Outcomes that mean the notice already reached a reader through the job's own lane.
_VISIBLE_OUTCOMES = frozenset({"delivered", "queued"})
#: Outcomes that need no anonymous duplicate: the notice went out, had a configured target,
#: or the operator already acknowledged the failure signature (``suppressed_acked``).
_ACKNOWLEDGED_OUTCOMES = frozenset({"not_configured", "suppressed_acked"})


def _ledger_rows(job_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """Newest-first execution rows for *job_id* from the durable ledger (best effort)."""
    try:
        from cron.executions import _connect
    except Exception:
        logger.debug("Failure alert: executions ledger import failed", exc_info=True)
        return []
    try:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id, status, delivery_outcome, error, started_at, claimed_at "
                "FROM executions WHERE job_id=? "
                "ORDER BY julianday(claimed_at) DESC, claimed_at DESC, id DESC LIMIT ?",
                (str(job_id), int(limit)),
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:  # ledger unavailable: no streak information
        logger.debug("Failure alert: ledger unavailable for job %s: %s", job_id, exc, exc_info=True)
        return []
    return [dict(row) for row in rows]


def delivery_failure_streak(job_id: str, rows: Optional[list[dict[str, Any]]] = None) -> int:
    """Trailing count of consecutive ledger rows whose delivery outcome is ``failed``.

    The first row that is not a failed delivery ends the streak — a successful
    delivery (``delivered``) therefore resets it to zero.
    """
    if rows is None:
        rows = _ledger_rows(job_id)
    streak = 0
    for row in rows:
        if str(row.get("delivery_outcome") or "") == "failed":
            streak += 1
        else:
            break
    return streak


def last_successful_delivery(job_id: str, rows: Optional[list[dict[str, Any]]] = None) -> Optional[str]:
    """Timestamp of the most recent ``delivery_outcome='delivered'`` ledger row, if any."""
    if rows is None:
        rows = _ledger_rows(job_id, limit=500)
    for row in rows:
        if str(row.get("delivery_outcome") or "") == "delivered":
            return str(row.get("started_at") or row.get("claimed_at") or "") or None
    return None


def _latest_error(job: dict[str, Any], rows: Optional[list[dict[str, Any]]] = None) -> str:
    """Newest error text from the ledger, falling back to the job record's own fields."""
    if rows is None:
        rows = _ledger_rows(job["id"])
    for row in rows:
        err = str(row.get("error") or "").strip()
        if err:
            return err[:800]
    return str(job.get("last_delivery_error") or job.get("last_error") or "").strip()[:800] or "—"


def compose_streak_alert(
    job: dict[str, Any], streak: int, rows: Optional[list[dict[str, Any]]] = None,
) -> str:
    name = job.get("name") or job.get("id") or "?"
    last_ok = last_successful_delivery(job["id"], rows)
    ok_text = last_ok or "не найдено в журнале исполнений"
    return (
        "⚠ [cron_failure] Доставка задания крона проваливается подряд\n"
        f"Задание: {name}\n"
        f"ID задания: {job['id']}\n"
        f"Провалов доставки подряд: {streak}\n"
        f"Последняя ошибка: {_latest_error(job, rows)}\n"
        f"Последняя успешная доставка: {ok_text}\n"
        "Следующая успешная доставка сбросит серию и разблокирует уведомление."
    )


def compose_run_failure_alert(job: dict[str, Any], error: Optional[str]) -> str:
    name = job.get("name") or job.get("id") or "?"
    detail = str(error or job.get("last_error") or "").strip()[:800] or "—"
    return (
        "⚠ [cron_failure] Прогон задания крона завершился ошибкой\n"
        f"Задание: {name}\n"
        f"ID задания: {job['id']}\n"
        f"Ошибка: {detail}\n"
        "Обычный маршрут доставки уведомление не выпустил (локальный/подавленный)."
    )


def _alert_job(job: dict[str, Any]) -> dict[str, Any]:
    """Copy of the job routed to the profile home channel(s) through ``deliver=all``.

    The real job record is not re-routed: only this synthetic copy names the owner lane,
    and every other field (id, name) is preserved so the message identifies the job.
    """
    copy = dict(job)
    copy["deliver"] = "all"
    copy.pop("failure_deliver", None)
    copy.pop("execution_id", None)
    copy.pop("_notification_all_targets_suppressed", None)
    copy.pop("_bot_chat_delivery_receipts", None)
    copy["_failure_alert"] = True
    return copy


def _send_alert(job: dict[str, Any], text: str, adapters=None, loop=None) -> Optional[str]:
    """Deliver through the ordinary cron delivery path; return an error string or None."""
    from cron import scheduler_delivery as delivery

    alert_job = _alert_job(job)
    try:
        return delivery._deliver_result(
            alert_job, text, adapters=adapters, loop=loop, for_failure=False,
        )
    except Exception as exc:  # delivery failure must not break the run's bookkeeping
        logger.debug("Failure alert: delivery raised for job %s: %s", job.get("id"), exc, exc_info=True)
        return str(exc)


def _mark(job_id: str, field: str, value: bool) -> None:
    """Persist one alert dedup marker (True sets, False pops) — best effort."""
    try:
        from cron.jobs import _set_alert_flag

        _set_alert_flag(job_id, field, value)
    except Exception as exc:  # marker write must not break bookkeeping
        logger.debug("Failure alert: cannot persist %s for job %s: %s", field, job_id, exc, exc_info=True)


def alert_after_crash(
    job: dict[str, Any], error: str, delivery_outcome: str, *, adapters=None, loop=None,
) -> list[str]:
    """Best-effort hook for the scheduler's exception tail (a run that raised before delivery).

    Swallows everything: an alert must never mask the original interruption.
    """
    try:
        return maybe_alert(
            dict(job, id=job["id"]),
            success=False, error=error, delivery_outcome=delivery_outcome,
            adapters=adapters, loop=loop,
        )
    except Exception:
        logger.debug("Failure alert hook failed for job %s", job.get("id"), exc_info=True)
        return []


def maybe_alert(
    job: dict[str, Any], *, success: bool, error: Optional[str],
    delivery_outcome: Optional[str], adapters=None, loop=None,
) -> list[str]:
    """Emit the one visible notice this completed run earns (if any).

    Returns the list of alert kinds actually sent (``"delivery_streak"`` / ``"run_failure"``).
    """
    job_id = str(job.get("id") or "")
    if not job_id:
        return []
    sent: list[str] = []
    rows = _ledger_rows(job_id)
    # Dedup markers come from the stored job record (the caller's `job` dict is a per-run
    # snapshot): a restart inside a streak must not repeat the notice.
    try:
        from cron.jobs import get_job

        stored = get_job(job_id) or {}
    except Exception:
        logger.debug("Failure alert: cannot read job %s for dedup markers", job_id, exc_info=True)
        stored = {}
    delivery_alerted = bool(stored.get("cron_delivery_alerted") or job.get("cron_delivery_alerted"))
    failure_alerted = bool(stored.get("cron_failure_alerted") or job.get("cron_failure_alerted"))

    if success and delivery_outcome in ("delivered", "queued", "not_configured"):
        # A healthy delivered run ends the streak and re-arms both alert episodes; it is
        # always silent itself. Write only when a marker is set, so an ordinary successful
        # run leaves the store untouched.
        for field, was_set in (
            ("cron_delivery_alerted", delivery_alerted),
            ("cron_failure_alerted", failure_alerted),
        ):
            if was_set:
                _mark(job_id, field, False)
                job.pop(field, None)
        return sent

    if delivery_outcome == "delivered" and delivery_alerted:
        _mark(job_id, "cron_delivery_alerted", False)
        job.pop("cron_delivery_alerted", None)
        delivery_alerted = False

    # One visible notice per run: the delivery streak (rule 1) is the stronger signal and
    # carries the latest error too, so a run that both fails and pushes the streak over the
    # threshold produces that single notice, never two.
    streak = delivery_failure_streak(job_id, rows)
    if streak >= FAILURE_ALERT_THRESHOLD and not delivery_alerted:
        err = _send_alert(job, compose_streak_alert(job, streak, rows), adapters=adapters, loop=loop)
        if err is None:
            _mark(job_id, "cron_delivery_alerted", True)
            job["cron_delivery_alerted"] = True
            sent.append("delivery_streak")
        else:
            logger.warning("Failure alert: streak notice not sent for job %s: %s", job_id, err)

    # Rule 2: a failed run whose notice never left the process (local/suppressed lane).
    if (
        not success
        and not sent
        and delivery_outcome not in _VISIBLE_OUTCOMES
        and delivery_outcome not in _ACKNOWLEDGED_OUTCOMES
        and not failure_alerted
    ):
        err = _send_alert(job, compose_run_failure_alert(job, error), adapters=adapters, loop=loop)
        if err is None:
            _mark(job_id, "cron_failure_alerted", True)
            job["cron_failure_alerted"] = True
            sent.append("run_failure")
        else:
            logger.warning("Failure alert: run-failure notice not sent for job %s: %s", job_id, err)

    return sent
