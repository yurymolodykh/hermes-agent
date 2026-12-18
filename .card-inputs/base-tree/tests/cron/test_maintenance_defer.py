"""A fire that lands in an install's maintenance pause is held and re-run, never booked as failed.

Incident this pins: an update's drain (``Gateway draining: update_paused``) landed on nightly
scheduled runs. Each run had already been claimed and its slot advanced by the tick, so the
refusal reached the ordinary failure tail — ``last_status="error"``, ``failure_streak++``, a
``failed`` ledger row, a delivered crash alert — and the occurrence was gone.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest

from cron import maintenance_defer
from cron.executions import _STATUS_CHECK, FIRER_FINISHED_STATES, _TERMINAL_STATES
from hermes_time import now as _hermes_now


class _GatewayUnavailable(Exception):
    """Stand-in with the real client's two attributes (the detector must not read text)."""

    def __init__(self, message, *, state=None, reason_code=None):
        super().__init__(message)
        self.state = state
        self.reason_code = reason_code


# --- detection ------------------------------------------------------------------------------

def test_draining_update_pause_is_detected_by_state_not_by_message():
    exc = _GatewayUnavailable("Gateway draining: update_paused",
                              state="draining", reason_code="update_paused")
    assert maintenance_defer.maintenance_reason(exc) == "update_paused"


def test_a_message_quoting_update_paused_is_not_a_maintenance_pause():
    # An agent whose output merely mentions the token must never defer its own run.
    exc = RuntimeError("the report says: Gateway draining: update_paused happened yesterday")
    assert maintenance_defer.maintenance_reason(exc) is None


def test_detection_walks_the_cause_chain():
    root = _GatewayUnavailable("drain", state="draining", reason_code="update_paused")
    try:
        try:
            raise root
        except Exception as inner:
            raise RuntimeError("connect failed") from inner
    except RuntimeError as wrapped:
        assert maintenance_defer.maintenance_reason(wrapped) == "update_paused"


def test_an_unrelated_gateway_state_is_not_a_pause():
    exc = _GatewayUnavailable("incompatible", state="incompatible", reason_code="old_owner")
    assert maintenance_defer.maintenance_reason(exc) is None


# --- ledger status --------------------------------------------------------------------------

def test_deferred_is_a_terminal_state_the_firer_booked():
    assert "deferred" in _TERMINAL_STATES
    assert "deferred" in _STATUS_CHECK
    assert "deferred" in FIRER_FINISHED_STATES  # receipt recovery must not replay it


# --- holding the job ------------------------------------------------------------------------

@pytest.fixture()
def cron_home(tmp_path, monkeypatch):
    """Point cron's job store at an isolated home."""
    import hermes_constants
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from cron import jobs
    monkeypatch.setattr(jobs, "CRON_JOBS_FILE", None, raising=False)
    (tmp_path / "cron").mkdir(parents=True, exist_ok=True)
    yield tmp_path


def _recurring_job(tmp_path, *, next_run_at):
    job = {
        "id": "nightly01", "name": "nightly", "enabled": True, "state": "scheduled",
        "schedule": {"kind": "cron", "expr": "0 2 * * *"}, "timezone": "Europe/Moscow",
        "next_run_at": next_run_at, "failure_streak": 0, "last_status": "ok",
    }
    (tmp_path / "cron" / "jobs.json").write_text(
        json.dumps({"jobs": [job], "updated_at": _hermes_now().isoformat()}), encoding="utf-8")
    return job


def test_plan_deferral_keeps_the_consumed_occurrence_and_counts_no_failure(cron_home):
    from cron import jobs

    now = _hermes_now()
    # The tick already advanced the slot to tomorrow's occurrence before dispatching.
    tomorrow = (now + timedelta(days=1)).isoformat()
    _recurring_job(cron_home, next_run_at=tomorrow)

    stamped = maintenance_defer.plan_deferral("nightly01", reason="update_paused")

    assert stamped["reason"] == "update_paused" and stamped["attempts"] == 1
    stored = jobs.get_job("nightly01")
    # Parked for a retry minutes from now, NOT a day away: the consumed slot is recovered.
    retry_at = stored["next_run_at"]
    assert retry_at < tomorrow
    assert stored["last_status"] == "ok"           # never "error"
    assert stored["failure_streak"] == 0           # no failure counted
    assert "last_failure" not in stored
    assert stored["fire_claim"] is None            # the dead attempt's claim cannot block the retry


def test_defer_retry_is_recognised_as_off_lattice_and_not_re_anchored(cron_home):
    from cron import jobs

    _recurring_job(cron_home, next_run_at=(_hermes_now() + timedelta(days=1)).isoformat())
    stamped = maintenance_defer.plan_deferral("nightly01", reason="update_paused")
    stored = jobs.get_job("nightly01")

    # Without the marker the stale-cron guard would re-anchor this off-lattice instant away and
    # the recovered occurrence would be silently skipped.
    assert maintenance_defer.is_defer_fire(stored, stored["next_run_at"]) is True
    assert maintenance_defer.is_defer_fire(stored, stamped["until"]) is True
    # A direct schedule edit must not inherit the pass.
    edited = dict(stored, schedule={"kind": "cron", "expr": "30 2 * * *"})
    assert maintenance_defer.is_defer_fire(edited, stored["next_run_at"]) is False


def test_defer_active_expires(cron_home):
    from cron import jobs

    _recurring_job(cron_home, next_run_at=(_hermes_now() + timedelta(days=1)).isoformat())
    maintenance_defer.plan_deferral("nightly01", reason="update_paused", window_seconds=60)
    stored = jobs.get_job("nightly01")
    assert maintenance_defer.defer_active(stored) is True
    assert maintenance_defer.defer_active(stored, _hermes_now() + timedelta(hours=1)) is False


def test_deferral_is_bounded(cron_home):
    from cron import jobs

    _recurring_job(cron_home, next_run_at=(_hermes_now() + timedelta(days=1)).isoformat())
    for _ in range(maintenance_defer.MAX_DEFER_ATTEMPTS):
        stamped = maintenance_defer.plan_deferral("nightly01", reason="update_paused")
        assert stamped, "still within the bound"
    # Past the bound: no more holding — the caller books the row and stops retrying.
    assert maintenance_defer.plan_deferral("nightly01", reason="update_paused") == {}
    assert jobs.get_job("nightly01") is not None  # never deleted


def test_one_shot_claim_is_returned_so_the_retry_is_admitted(cron_home):
    from cron import jobs

    job = {
        "id": "oneshot1", "name": "oneshot", "enabled": True, "state": "scheduled",
        "schedule": {"kind": "once", "run_at": (_hermes_now() - timedelta(minutes=1)).isoformat()},
        "next_run_at": (_hermes_now() - timedelta(minutes=1)).isoformat(),
        "repeat": {"times": 1, "completed": 1},
    }
    (cron_home / "cron" / "jobs.json").write_text(
        json.dumps({"jobs": [job], "updated_at": _hermes_now().isoformat()}), encoding="utf-8")

    maintenance_defer.plan_deferral("oneshot1", reason="update_paused")

    stored = jobs.get_job("oneshot1")
    # claim_dispatch consumed the single dispatch before the run; the deferral returns it, else
    # the retry would see completed >= times and DELETE the job as a wedged claim.
    assert stored["repeat"]["completed"] == 0
    assert stored["state"] != "completed"


def test_a_successful_run_clears_the_deferral(cron_home):
    _recurring_job(cron_home, next_run_at=(_hermes_now() + timedelta(days=1)).isoformat())
    maintenance_defer.plan_deferral("nightly01", reason="update_paused")
    from cron.jobs import _record_run_outcome
    job = {"id": "nightly01", "last_status": "ok", "failure_streak": 3,
           maintenance_defer.STATE_KEY: {"until": "2030-01-01T00:00:00+03:00", "attempts": 5}}
    _record_run_outcome(job, True, None, None, None, _hermes_now().isoformat())
    assert maintenance_defer.STATE_KEY not in job


# --- the authority seam raises the deferral, and run_job propagates it ----------------------

def test_run_canonical_job_raises_deferral_instead_of_returning_a_failed_tuple(monkeypatch):
    from cron import scheduler_authority
    import hermes_cli.gateway_client as gateway_client

    def _boom(*_a, **_k):
        raise _GatewayUnavailable("Gateway draining: update_paused",
                                  state="draining", reason_code="update_paused")

    # ``run_canonical_job`` imports connect_gateway at call time, so patch it on its own module.
    monkeypatch.setattr(gateway_client, "connect_gateway", _boom, raising=False)

    job = {"id": "j1", "execution_id": None, "schedule": {"kind": "cron", "expr": "0 2 * * *"}}
    with pytest.raises(maintenance_defer.CronMaintenanceDeferred) as caught:
        scheduler_authority.run_canonical_job(job, extra_prompt=None, cancel_event=None)
    assert caught.value.reason == "update_paused"

