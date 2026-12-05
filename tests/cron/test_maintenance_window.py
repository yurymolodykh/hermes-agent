"""The maintenance window, the bounded drain and the ONE planned-restart entry.

Incident this pins (orchestrator, 24.11, 02:10–02:14): the deploy watchman waited for an
absolute "zero running runs" gate on a loaded board, waited six hours at ``running=7``,
gave up — and a human restarted the gateway by hand, killing seven runs. "Wait for zero" is
unreachable; the contract is a *bounded* drain: announce the window, refuse new claims, wait
within a timeout, then restart anyway and let interrupted fires re-run as ``deferred``.

It also pins the second road: a restart nobody announced produces false cron failures, and a
restart anybody can issue produces two restarts racing. Every planned stop must go through
:func:`gateway.planned_restart.planned_restart`, which announces, drains, restarts, verifies the
replacement's health AND ``code_sha``, and closes the window in ``finally``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

from cron import maintenance_window as mw
from gateway import planned_restart as pr


@pytest.fixture()
def home(tmp_path):
    return tmp_path


# --- the marker itself -----------------------------------------------------------------------

def test_no_marker_means_no_window(home):
    assert mw.window_active(home) is False
    assert mw.effective_hold(home) is None
    assert mw.hold_detail(home) is None


def test_write_then_read_then_clear_round_trips(home):
    body = mw.write_window(reason="gateway_restart", principal="test", timeout_s=60, home=home)
    assert mw.window_active(home) is True
    assert mw.window_reason(home) == "gateway_restart"
    assert body["principal"] == "test"
    assert mw.window_path(home).exists()
    assert mw.clear_window(home) is True
    assert mw.window_active(home) is False
    # clearing twice is a no-op, not an error
    assert mw.clear_window(home) is False


def test_an_expired_window_is_not_active(home):
    past = datetime.now(timezone.utc) - timedelta(seconds=5)
    body = {"reason": "gateway_restart", "principal": "t",
            "started_at": (past - timedelta(seconds=10)).isoformat(),
            "deadline_at": past.isoformat()}
    mw.window_path(home).write_text(json.dumps(body), encoding="utf-8")
    assert mw.window_active(home) is False
    assert mw.effective_hold(home) is None


def test_a_corrupt_marker_reads_as_no_window(home):
    # A corrupt marker that blocked cron forever would be the worse failure.
    mw.window_path(home).write_text("{not json", encoding="utf-8")
    assert mw.window_active(home) is False


def test_a_second_caller_never_shortens_the_window(home):
    first = mw.write_window(reason="a", principal="p1", timeout_s=600, home=home)
    second = mw.write_window(reason="b", principal="p2", timeout_s=60, home=home)
    assert second["deadline_at"] == first["deadline_at"], "a short request shortened a live window"


def test_window_is_capped(home):
    body = mw.write_window(reason="a", principal="p", timeout_s=10_000_000, home=home)
    start = datetime.fromisoformat(body["started_at"])
    end = datetime.fromisoformat(body["deadline_at"])
    assert (end - start).total_seconds() <= mw.MAX_WINDOW_SECONDS


# --- the combined hold predicate -------------------------------------------------------------

def test_effective_hold_reports_the_window_first(home):
    mw.write_window(reason="gateway_restart", principal="t", timeout_s=60, home=home)
    assert mw.effective_hold(home) == "gateway_restart"
    detail = mw.hold_detail(home)
    assert detail["source"] == "maintenance_window"
    assert detail["until"] == mw.read_marker(home)["deadline_at"]


def test_effective_hold_also_sees_an_update_fence(home, monkeypatch):
    """A caller that never learned about the window still opens the update fence."""
    monkeypatch.setattr(mw, "update_hold_reason", lambda: "update_in_progress")
    assert mw.effective_hold(home) == "update_in_progress"
    assert mw.hold_detail(home)["source"] == "update_marker"


def test_effective_hold_also_sees_a_drain_request(home, monkeypatch):
    monkeypatch.setattr(mw, "update_hold_reason", lambda: None)
    monkeypatch.setattr(mw, "drain_hold_reason", lambda: "gateway_draining")
    assert mw.effective_hold(home) == "gateway_draining"
    assert mw.hold_detail(home)["source"] == "drain_request"


# --- the bounded drain -----------------------------------------------------------------------

def _snap(cron=0, kanban=0):
    return {"cron": [{"job_id": f"j{i}"} for i in range(cron)],
            "kanban": [f"k{i}" for i in range(kanban)],
            "count": cron + kanban}


def test_wait_for_inflight_returns_immediately_when_idle():
    slept: list[float] = []
    out = mw.wait_for_inflight(30, poll_s=1, snapshot=lambda: _snap(),
                               clock=lambda: 0.0, sleep=slept.append)
    assert out["drained"] is True
    assert out["waited_s"] == 0.0
    assert slept == []


def test_wait_for_inflight_is_bounded_not_infinite():
    """The whole point: it gives up at the timeout, it does NOT wait for zero."""
    ticks = {"t": 0.0}

    def clock():
        return ticks["t"]

    def sleep(seconds):
        ticks["t"] += seconds

    calls = {"n": 0}

    def snap():
        calls["n"] += 1
        return _snap(cron=7)  # never drains, like the 24.11 incident

    out = mw.wait_for_inflight(10, poll_s=2, snapshot=snap, clock=clock, sleep=sleep)
    assert out["drained"] is False
    assert out["remaining"]["count"] == 7
    assert out["waited_s"] >= 10
    assert ticks["t"] <= 14, "the drain overshot its budget"


def test_wait_for_inflight_reports_progress():
    seen: list[int] = []
    ticks = {"t": 0.0}

    def clock():
        return ticks["t"]

    def sleep(seconds):
        ticks["t"] += seconds

    states = iter([_snap(cron=3), _snap(cron=1), _snap()])
    out = mw.wait_for_inflight(30, poll_s=2, snapshot=lambda: next(states),
                               clock=clock, sleep=sleep,
                               on_progress=lambda snap, left: seen.append(snap["count"]))
    assert out["drained"] is True
    assert seen == [3, 1]


# --- the ONE planned-restart entry -----------------------------------------------------------

def _fast_clock():
    ticks = {"t": 0.0}

    def clock():
        return ticks["t"]

    def sleep(seconds):
        ticks["t"] += seconds

    return clock, sleep


def test_planned_restart_runs_the_whole_sequence(home, monkeypatch):
    """announce → bounded drain → restart → verify health AND code_sha → clear."""
    clock, sleep = _fast_clock()
    order: list[str] = []

    def restart_fn():
        order.append("restart")
        return True

    out = pr.planned_restart(
        reason="gateway_restart", principal="test", drain_timeout_s=5,
        verify_timeout_s=2, home=home, restart_fn=restart_fn,
        snapshot=lambda: _snap(), clock=clock, sleep=sleep,
        probe=lambda h: ("ready", "abc1234"),
        disk_sha=lambda: "abc1234",
    )
    assert out.window_opened is True
    assert out.drained is True
    assert out.restarted is True
    assert out.healthy is True
    assert out.code_sha_match is True
    assert out.ok is True
    assert out.window_cleared is True
    assert order == ["restart"]
    assert mw.window_active(home) is False, "the window must be closed after a successful restart"


def test_planned_restart_refuses_to_restart_without_announcing(home, monkeypatch):
    """If the window cannot be written, the restart is NOT planned-safe and must not happen."""
    def boom(**kwargs):
        raise OSError("disk full")

    # planned_restart imports the name at module import time, so patch its binding.
    monkeypatch.setattr(pr, "write_window", boom)
    called = {"restart": False}
    clock, sleep = _fast_clock()

    out = pr.planned_restart(
        reason="gateway_restart", home=home, drain_timeout_s=1, verify_timeout_s=1,
        restart_fn=lambda: called.__setitem__("restart", True),
        snapshot=lambda: _snap(), clock=clock, sleep=sleep,
        probe=lambda h: ("ready", None), disk_sha=lambda: None,
    )
    assert out.window_opened is False
    assert out.restart_error and "maintenance window" in out.restart_error
    assert out.ok is False
    assert called["restart"] is False


def test_planned_restart_still_restarts_when_the_drain_times_out(home):
    """The 24.11 lesson: a bounded drain that never reaches zero MUST still restart."""
    clock, sleep = _fast_clock()
    out = pr.planned_restart(
        reason="gateway_restart", drain_timeout_s=6, verify_timeout_s=2, home=home,
        restart_fn=lambda: True,
        snapshot=lambda: _snap(cron=7),  # the loaded board that blocked the deploy
        clock=clock, sleep=sleep,
        probe=lambda h: ("ready", "sha"),
        disk_sha=lambda: "sha",
    )
    assert out.drained is False
    assert out.still_running["count"] == 7
    assert out.restarted is True
    assert out.ok is True


def test_planned_restart_closes_the_window_even_when_verification_fails(home):
    clock, sleep = _fast_clock()
    out = pr.planned_restart(
        reason="gateway_restart", drain_timeout_s=1, verify_timeout_s=1, home=home,
        restart_fn=lambda: True, snapshot=lambda: _snap(), clock=clock, sleep=sleep,
        probe=lambda h: ("draining", None),  # never becomes ready
        disk_sha=lambda: "sha",
    )
    assert out.healthy is False
    assert out.ok is False
    assert out.window_cleared is True
    assert mw.window_active(home) is False


def test_planned_restart_counts_a_delegated_restart_as_done(home):
    """Under s6 / an external supervisor another process does the stop+start."""
    clock, sleep = _fast_clock()
    out = pr.planned_restart(
        reason="gateway_restart", drain_timeout_s=1, verify_timeout_s=2, home=home,
        skip_restart_if=lambda: True, snapshot=lambda: _snap(), clock=clock, sleep=sleep,
        probe=lambda h: ("ready", "sha"), disk_sha=lambda: "sha",
    )
    assert out.restarted is False
    assert out.restart_delegated is True
    assert out.ok is True


def test_planned_restart_flags_a_code_sha_mismatch(home):
    """The replacement is up but on the WRONG code — a success claim would be false."""
    clock, sleep = _fast_clock()
    out = pr.planned_restart(
        reason="gateway_restart", drain_timeout_s=1, verify_timeout_s=2, home=home,
        restart_fn=lambda: True, snapshot=lambda: _snap(), clock=clock, sleep=sleep,
        probe=lambda h: ("ready", "bootsha"), disk_sha=lambda: "disksha",
    )
    assert out.healthy is True
    assert out.code_sha_match is False
    assert out.ok is False


def test_planned_restart_needs_a_restart_fn_when_not_delegated(home):
    clock, sleep = _fast_clock()
    out = pr.planned_restart(
        reason="gateway_restart", drain_timeout_s=1, verify_timeout_s=1, home=home,
        snapshot=lambda: _snap(), clock=clock, sleep=sleep,
        probe=lambda h: ("ready", None), disk_sha=lambda: None,
    )
    assert out.restart_error and "restart_fn" in out.restart_error
    assert out.ok is False


def test_summary_line_names_delegation(home):
    clock, sleep = _fast_clock()
    out = pr.planned_restart(
        reason="r", drain_timeout_s=1, verify_timeout_s=1, home=home,
        skip_restart_if=lambda: True, snapshot=lambda: _snap(), clock=clock, sleep=sleep,
        probe=lambda h: ("ready", "s"), disk_sha=lambda: "s",
    )
    assert "restarted=delegated" in out.summary_line()


# --- the marker writer must not depend on an optional YAML engine -------------------------------
# Incident (t_a1ebef11): the planned-restart path ran under a bare /usr/bin/python3, write_window
# lazily imported utils -> ruamel, and the window silently failed to open - cron was then preempted
# by the general drain, exactly the failure t_40d830b1 closed, but only on some interpreters.

def test_write_window_works_without_ruamel(home, monkeypatch):
    """The marker path must be stdlib-only: a missing ruamel may not break it."""
    import builtins
    real_import = builtins.__import__

    def no_ruamel(name, *a, **kw):
        if name.split(".")[0] in {"ruamel", "hermes_yaml", "utils"}:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_ruamel)
    for name in ("utils", "hermes_yaml"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    body = mw.write_window(reason="gateway_restart", principal="bare", timeout_s=30, home=home)
    assert mw.window_active(home) is True
    assert mw.effective_hold(home) == "gateway_restart"
    assert mw.read_marker(home)["pid"] == os.getpid()
    assert body["principal"] == "bare"
    on_disk = json.loads(mw.window_path(home).read_text(encoding="utf-8"))
    # survives_owner (t480s, 05.12.2026) says whether the window dies with the
    # process that opened it; default True keeps the gateway's own restart covered.
    assert set(on_disk) == {"reason", "principal", "pid", "started_at", "deadline_at",
                            "survives_owner"}
    assert on_disk["survives_owner"] is True


def test_marker_write_failure_is_loud(home, monkeypatch, caplog):
    """A failed write must be logged as DEGRADED and re-raised, never swallowed."""
    def boom(path, body):
        raise OSError("disk on fire")

    monkeypatch.setattr(mw, "_write_marker_atomic", boom)
    with caplog.at_level(logging.ERROR, logger=mw.__name__):
        with pytest.raises(OSError):
            mw.write_window(reason="gateway_restart", principal="t", timeout_s=30, home=home)
    assert any("DEGRADED" in rec.getMessage() for rec in caplog.records)
    assert mw.window_active(home) is False
