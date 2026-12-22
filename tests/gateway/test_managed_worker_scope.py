"""Managed chat turns must survive a gateway restart: they are spawned outside the service cgroup.

``KillMode=mixed`` + ``ExecStopPost=cgroup_cleanup`` tears the gateway cgroup down at the end of a
restart, and a managed worker lives inside it, so the 2026-11-28 14:04 stop killed live turns
(``active_work=10``, five of them ``managed:*``). The wait gate now covers those turns, but a wait
cannot outlive ``TimeoutStopSec`` — the worker also has to escape the cgroup. These tests pin the
spawn contract: scope-wrapped when a user bus exists, and a *degrade* (never a refused turn) when it
does not, because "no restart survival" must not become "no chat at all".
"""
from __future__ import annotations

import pytest

from gateway import session_managed_worker as smw

_ARGV = ["/usr/bin/python3", "-m", "agent.managed_worker"]


@pytest.fixture(autouse=True)
def _reset_scope_verdict():
    """The verdict is memoised per process: each test starts from an unprobed module."""
    smw._MANAGED_SCOPE_MODE = None
    yield
    smw._MANAGED_SCOPE_MODE = None


@pytest.mark.platforms("linux")
def test_managed_turn_is_scope_wrapped_when_a_user_bus_exists(monkeypatch):
    from tools import process_registry

    monkeypatch.setattr(process_registry, "_is_supervised_gateway_process", lambda: True)
    monkeypatch.setenv("INVOCATION_ID", "managed-service")
    monkeypatch.setattr(process_registry, "_systemd_run_user_scope_available", lambda: True)
    monkeypatch.setattr(
        process_registry, "_build_systemd_scope_argv",
        lambda argv, unit_suffix, *, slice_name=None: ["systemd-run", "--user", "--scope", f"--unit=hermes-worker-{unit_suffix}", *argv],
    )

    argv = smw._restart_safe_managed_argv(_ARGV, "session-abc")

    assert argv[:2] == ["systemd-run", "--user"], f"the turn stayed in the gateway cgroup: {argv}"
    assert argv[-3:] == _ARGV
    assert "hermes-worker-managed-session-abc" in " ".join(argv)
    assert smw._MANAGED_SCOPE_MODE == "scoped"


@pytest.mark.platforms("linux")
def test_no_user_bus_degrades_without_failing_the_turn(monkeypatch):
    """A host without a user D-Bus session keeps working: same argv, one warning, no exception."""
    from tools import process_registry

    monkeypatch.setattr(process_registry, "_is_supervised_gateway_process", lambda: True)
    monkeypatch.setenv("INVOCATION_ID", "managed-service")
    monkeypatch.setattr(process_registry, "_systemd_run_user_scope_available", lambda: False)
    monkeypatch.setattr(process_registry, "_scope_degraded_warned", False)

    argv = smw._restart_safe_managed_argv(_ARGV, "session-abc")

    assert argv == _ARGV
    assert smw._MANAGED_SCOPE_MODE == "degraded"


def test_scope_trouble_never_raises_into_the_turn(monkeypatch):
    """A resolver that blows up must still yield the plain argv — the user's turn runs."""
    from tools import process_registry

    def _boom(*_a, **_k):
        raise RuntimeError("D-Bus is on fire")

    monkeypatch.setattr(process_registry, "restart_safe_gateway_child_argv", _boom)

    assert smw._restart_safe_managed_argv(_ARGV, "session-abc") == _ARGV
    assert smw._MANAGED_SCOPE_MODE == "degraded"


def test_degraded_verdict_is_not_reprobed_per_turn(monkeypatch):
    """The probe costs a D-Bus round trip; a known-dead bus must not pay it for every turn."""
    from tools import process_registry

    calls = []
    monkeypatch.setattr(
        process_registry, "restart_safe_gateway_child_argv",
        lambda *a, **k: calls.append(a) or process_registry.GatewayChildDispatch("degraded", _ARGV),
    )

    for _ in range(3):
        assert smw._restart_safe_managed_argv(_ARGV, "session-abc") == _ARGV

    assert len(calls) == 1
