"""SIGTERM during an active external drain request is a planned stop (t_823f6186).

Nightly 24.12 05:30: the code-activation door (ops ``gw-restart-planned``) stopped the
gateway with ``systemctl --user kill -s TERM`` — ``RefuseManualStop=yes`` blocks
stop/restart, and ``kill`` is not a stop job, so ``ExecStop=`` (``gateway.systemd_stop_mark``)
never ran and no planned-stop marker existed. The signal handler read the kill as an
emergency: the full gate+drain ran anyway, then the process exited 1 ("Failed with result
'exit-code'"), systemd auto-restarted the unit, and the start gate booked a false
"gateway raised without an owner claim" emergency (twice that night).

The drain marker (``.drain_request.json``, :mod:`gateway.drain_control`) is the sanctioned
external quiesce-then-stop handshake — the same signal ``_planned_activation()`` reads for
the kanban-gate ceiling. While one is active, a SIGTERM is the planned stop, not an
emergency, and the process must exit 0 so the supervisor's restart reads as planned.
"""

import asyncio
import signal
from types import SimpleNamespace

import pytest


def _runner():
    return SimpleNamespace(
        _restart_drain_timeout=180.0,
        _launchd_exit_timeout_s=None,
        _stop_requested_by_signal=False,
    )


def _handler(monkeypatch, *, takeover, planned_stop, drain):
    from gateway import drain_control
    import gateway.run as run_mod
    import gateway.shutdown_forensics as forensics
    from gateway import status

    monkeypatch.setattr(status, "consume_takeover_marker_for_self", lambda: takeover)
    monkeypatch.setattr(status, "consume_planned_stop_marker_for_self", lambda: planned_stop)
    monkeypatch.setattr(drain_control, "drain_requested", lambda **kw: drain)
    monkeypatch.setattr(forensics, "snapshot_shutdown_context", lambda *a, **k: None)
    monkeypatch.setattr(run_mod.asyncio, "create_task", lambda coro: coro.close())
    flag = [False]
    runner = _runner()
    runner.stop = lambda **kw: asyncio.sleep(0)
    run_mod._start_gateway_make_shutdown_signal_handler(runner, flag)(signal.SIGTERM)
    return runner, flag


def test_sigterm_with_active_drain_marker_is_a_planned_stop(monkeypatch):
    """The nightly door's kill: no planned-stop marker (ExecStop skipped), drain marker live.

    Red on the base code: the handler only consulted the takeover and planned-stop markers,
    so the door's SIGTERM read as an emergency kill and the verdict exited 1.
    """
    runner, flag = _handler(monkeypatch, takeover=False, planned_stop=False, drain=True)
    assert flag[0] is False, (
        "SIGTERM during an active external drain request must not be booked as an "
        "unplanned shutdown — the drain marker is the sanctioned planned-stop signal"
    )
    assert getattr(runner, "_signal_initiated_shutdown", False) is False
    # The stop itself still runs (gate → drain → teardown) and is still signal-driven.
    assert runner._stop_requested_by_signal is True


def test_sigterm_without_any_marker_stays_an_emergency(monkeypatch):
    """A bare kill (no takeover, no planned-stop marker, no drain request) keeps exit 1.

    The revival contract (#42675): an unexpected signal must exit non-zero so the service
    manager revives the gateway and the runtime state persists "running".
    """
    runner, flag = _handler(monkeypatch, takeover=False, planned_stop=False, drain=False)
    assert flag[0] is True
    assert runner._signal_initiated_shutdown is True


def test_planned_stop_marker_path_unchanged(monkeypatch):
    """The ExecStop/systemd_stop_mark path keeps working alongside the new signal."""
    runner, flag = _handler(monkeypatch, takeover=False, planned_stop=True, drain=False)
    assert flag[0] is False
    assert runner._stop_requested_by_signal is True
