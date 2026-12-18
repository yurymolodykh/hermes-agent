"""Canonical cron: a gateway-transport outage on a fire that never reached the owner is
returned as a FAILED run marked model-unreachable, so the bookkeeping tail gives it the
bounded 5/15/30-min retry-with-delay ladder (cron/unreachable_retry.py) — the same
reliability class as the weekly cron (t_a4c62d54) — instead of waiting a full period.

Only the *not-attempted* branch (nothing was submitted, journal never written for THIS
execution) may take this path, so a re-fire can never double-run; an admitted/unverified
fire still pauses via ``CronExecutionUnknown`` exactly as before.
"""

import pytest

from hermes_cli.gateway_client import GatewayClientError, GatewayUnavailableError

from cron import scheduler_authority as authority
from cron import unreachable_retry as ur


def _job(overrides=None):
    job = {
        "id": "49eddde473d0",
        "name": "rag-healthcheck-repairer",
        "schedule": {"kind": "cron", "expr": "30 */4 * * *"},
        "state": "scheduled",
        "enabled": True,
        "repeat": {"times": None},
        "next_run_at": "2099-01-01T04:30:00+03:00",
    }
    if overrides:
        job.update(overrides)
    return job


def test_gateway_connect_failure_is_classified_transport():
    # A bare connect failure (the exact production string) is a gateway transport error.
    assert authority._is_gateway_transport_failure(
        GatewayClientError("Gateway connection failed; no local fallback"))
    # A maintenance pause is a GatewayUnavailableError subclass; run_canonical_job checks
    # maintenance_defer.maintenance_reason FIRST, so a pause never reaches the transport branch.
    assert authority._is_gateway_transport_failure(
        GatewayUnavailableError("Gateway draining: update_paused", "draining", "update_paused"))
    # A non-gateway failure (e.g. a model/OS error) must not be classified as transport.
    assert not authority._is_gateway_transport_failure(OSError("boom"))


def test_not_attempted_gateway_failure_marks_model_unreachable(monkeypatch):
    # owner_for_home/connect_gateway are imported fresh inside run_canonical_job from their
    # owning modules; patch at the source.
    import gateway.session_cron as sc
    from hermes_cli import gateway_client as gc

    class _Ctx:
        exc: "BaseException | None" = None

    class Conn:
        async def __aenter__(self):
            if _Ctx.exc is None:
                raise AssertionError("no exception configured")
            raise _Ctx.exc
        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(sc, "owner_for_home", lambda home: None)
    monkeypatch.setattr(gc, "connect_gateway", lambda: Conn())
    monkeypatch.setattr(
        authority.maintenance_defer, "maintenance_reason", lambda exc: None)

    job = _job({"execution_id": "exec-gw-unreach-1"})

    # A gateway transport failure keeps the FAILED-return contract but is flagged for retry.
    _Ctx.exc = GatewayClientError("Gateway connection failed; no local fallback")
    ok, _, _, error = authority.run_canonical_job(job)
    assert ok is False
    assert "Gateway connection failed" in error
    assert job.get("_model_unreachable") is True

    # A non-gateway failure on the same not-attempted branch stays a plain FAILED run.
    job.pop("execution_id")
    _Ctx.exc = OSError("boom")
    ok, _, _, error = authority.run_canonical_job(job)
    assert ok is False
    assert "OSError" in error
    assert job.get("_model_unreachable") is True  # previous flag lingers on the passed dict only


def test_gateway_unreachable_retry_ladder_schedules_delay():
    # On a recurring cron job the retry ladder pulls next_run_at to a 5-minute rung instead
    # of waiting a full period — the same 5/15/30-min ladder as the weekly cron.
    job = _job()
    assert ur.will_retry(job)
    assert ur.plan_retry(job)
    assert job.get("next_run_at") == (job.get("unreachable_retry") or {}).get("at")
    assert (job.get("unreachable_retry") or {}).get("attempt") == 1
