"""Owner-visible alert for recurring cron failures (t_6115c54e).

Incident 22–23.12.2026: job 1628a93cf1af collected 59 ``delivery_outcome='failed'``
ledger rows in 24h and job c17089836021 died with a script error on a ``local`` lane —
neither produced a message anyone could see.

Contract under test (cron/scheduler_failure_alert.py):
1. three consecutive failed deliveries of one job → exactly one notice;
2. a successful delivery ends the streak and re-arms the alert (next streak alerts again);
3. a failed run whose delivery was suppressed/local → one notice;
4. a successful run is silent (and writes no alert).
"""
from __future__ import annotations

import pytest

from cron import executions, jobs, scheduler_failure_alert as fa


@pytest.fixture()
def sent(monkeypatch):
    """Capture every alert handed to the ordinary cron delivery path (for the job copy)."""
    calls: list[tuple[str, str]] = []

    def fake_deliver(job, content, adapters=None, loop=None, *, for_failure=False):
        calls.append((job.get("deliver", ""), content))

    from cron import scheduler_delivery

    monkeypatch.setattr(scheduler_delivery, "_deliver_result", fake_deliver)
    return calls


def _new_job(tmp_path, monkeypatch, deliver="local"):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return jobs.create_job(prompt="p", schedule="every 20m", deliver=deliver)


def _finish(job_id, job, *, success, delivery_outcome, error=None):
    """Book one execution ledger row and the job's own run marking."""
    row = executions.create_execution(job_id, source="direct")
    executions.finish_execution(
        row["id"], success=success, error=error, delivery_outcome=delivery_outcome)
    jobs.mark_job_run(job_id, success, error)
    return row["id"]


def test_three_failed_deliveries_yield_exactly_one_notice(tmp_path, monkeypatch, sent):
    job = _new_job(tmp_path, monkeypatch, deliver="bot-chat:01-orchestrator")
    jid = job["id"]

    # The streak counter sees three trailing 'failed' delivery rows.
    for _ in range(3):
        _finish(jid, job, success=True, delivery_outcome="failed")

    assert fa.delivery_failure_streak(jid) == 3

    first = fa.maybe_alert(dict(job), success=True, error=None, delivery_outcome="failed")
    assert first == ["delivery_streak"]
    assert len(sent) == 1
    lane, text = sent[0]
    assert lane == "all", "notice must go through the profile home channel(s)"
    assert jid in text
    assert "Провалов доставки подряд: 3" in text
    assert "Последняя успешная доставка:" in text

    # A fourth failed delivery must NOT repeat the notice.
    _finish(jid, job, success=True, delivery_outcome="failed")
    assert fa.maybe_alert(jobs.get_job(jid), success=True, error=None,
                          delivery_outcome="failed") == []
    assert len(sent) == 1


def test_successful_delivery_resets_the_streak_and_rearms(tmp_path, monkeypatch, sent):
    job = _new_job(tmp_path, monkeypatch, deliver="telegram:1")
    jid = job["id"]
    for _ in range(3):
        _finish(jid, job, success=True, delivery_outcome="failed")

    assert fa.maybe_alert(jobs.get_job(jid), success=True, error=None,
                          delivery_outcome="failed") == ["delivery_streak"]
    assert len(sent) == 1

    # First successful delivery ends the streak: zero, and it is silent.
    _finish(jid, job, success=True, delivery_outcome="delivered")
    assert fa.delivery_failure_streak(jid) == 0
    assert fa.maybe_alert(jobs.get_job(jid), success=True, error=None,
                          delivery_outcome="delivered") == []
    assert len(sent) == 1
    assert not jobs.get_job(jid).get("cron_delivery_alerted")

    # A new three-failure streak alerts again (the alert was re-armed).
    for _ in range(3):
        _finish(jid, job, success=True, delivery_outcome="failed")
    assert fa.maybe_alert(jobs.get_job(jid), success=True, error=None,
                          delivery_outcome="failed") == ["delivery_streak"]
    assert len(sent) == 2


def test_failed_run_with_suppressed_delivery_alerts(tmp_path, monkeypatch, sent):
    job = _new_job(tmp_path, monkeypatch, deliver="local")
    jid = job["id"]
    error = "Script exited with code 1\nstderr:\nERROR: source missing: memory.db"

    _finish(jid, job, success=False, delivery_outcome="suppressed", error=error)
    result = fa.maybe_alert(jobs.get_job(jid), success=False, error=error,
                            delivery_outcome="suppressed")

    assert result == ["run_failure"]
    assert len(sent) == 1
    lane, text = sent[0]
    assert lane == "all"
    assert jid in text and "ERROR: source missing: memory.db" in text
    assert "Script exited with code 1" in text

    # Same failure episode on the next tick: no second notice.
    _finish(jid, job, success=False, delivery_outcome="suppressed", error=error)
    assert fa.maybe_alert(jobs.get_job(jid), success=False, error=error,
                          delivery_outcome="suppressed") == []
    assert len(sent) == 1


def test_successful_run_is_silent(tmp_path, monkeypatch, sent):
    job = _new_job(tmp_path, monkeypatch, deliver="local")
    jid = job["id"]

    _finish(jid, job, success=True, delivery_outcome="delivered")
    assert fa.maybe_alert(jobs.get_job(jid), success=True, error=None,
                          delivery_outcome="delivered") == []
    assert sent == []

    # And an ordinary successful run leaves no alert marker behind.
    stored = jobs.get_job(jid)
    assert not stored.get("cron_delivery_alerted")
    assert not stored.get("cron_failure_alerted")


def test_failed_run_delivered_normally_does_not_double_notice(tmp_path, monkeypatch, sent):
    """A failed run whose own notice WAS delivered needs no second anonymous alert."""
    job = _new_job(tmp_path, monkeypatch, deliver="telegram:1")
    jid = job["id"]
    error = "boom"

    _finish(jid, job, success=False, delivery_outcome="delivered", error=error)
    assert fa.maybe_alert(jobs.get_job(jid), success=False, error=error,
                          delivery_outcome="delivered") == []
    assert sent == []


def test_finish_completed_run_wires_the_alert_into_a_local_failed_run(tmp_path, monkeypatch, sent):
    """The scheduler tail (finish_completed_run) is what calls the alert hook."""
    import cron.scheduler as sched
    from cron.scheduler_bookkeeping import finish_completed_run

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    job = jobs.create_job(prompt="p", schedule="every 20m", deliver="local")
    jid = job["id"]
    execution = executions.create_execution(jid, source="direct")
    monkeypatch.setattr(sched, "self_removal_delivery_allowed", lambda _id: True)
    monkeypatch.setattr(sched, "finish_execution", executions.finish_execution)

    d = sched._RunDelivery(
        job=dict(job, id=jid), success=False, error="Script exited with code 1",
        delivery_error=None, should_deliver=False, unresolved_origin=False,
    )
    assert finish_completed_run(d, None, execution["id"]) is True

    assert len(sent) == 1
    assert "Script exited with code 1" in sent[0][1]
    assert executions.get_execution(execution["id"])["status"] == "failed"
