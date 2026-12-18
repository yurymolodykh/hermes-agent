"""Host-load gate in front of the kanban spawn (starved host must not get another worker).

The incident this covers: a worker's turn died with "не смог связаться с процессом,
которому принадлежит хранилище сеансов" while the gateway was ``active`` with
``NRestarts=0`` and the port held by the same pid. Cause was CPU starvation — load 14.4 on
8 cores, six workers, heavy children — not a restart. The concurrency caps bound how MANY
workers exist; nothing bounded whether the host could run them.

Two checks are covered here:
1. ``spawn_gate`` itself: load above ``cores * ceiling`` or an owner probe that times out
   defers the spawn; a healthy host, an unknowable load, or no control socket does not.
2. The dispatcher wiring: ``dispatch_once`` spawns nothing, leaves the card ``ready`` and
   records the reason on the result when the gate defers; a later tick with a clear host
   spawns the same card without it having spent a failure.
"""

from __future__ import annotations

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_load_gate as gate
from hermes_cli import kanban_db_suppression as kbsupp

# Every test here exercises the gate itself, so the autouse stub that pins it to
# "allowed" must be bypassed (same contract as ``real_memory_guard``).
pytestmark = pytest.mark.real_load_gate


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with an empty kanban DB."""
    from pathlib import Path

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture(autouse=True)
def no_real_memory_psi(monkeypatch, tmp_path):
    """Never let a test read this host's real /proc/pressure/memory.

    The host is shared: a build on it can legitimately sit above the ceiling, which would
    make unrelated gate tests (loads, probes) fail for a reason they are not testing. Tests
    that exercise the memory gate point the reader at their own file or pass the reading in.
    """
    monkeypatch.setattr(gate, "_MEMORY_PRESSURE_PATH", str(tmp_path / "no-psi"))


@pytest.fixture
def gate_seam(monkeypatch):
    """Give the gate deterministic inputs: no config file, no real control socket."""
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: 1.0)
    monkeypatch.setattr(gate, "configured_gateway_cpu_ceiling", lambda: 4.0)
    monkeypatch.setattr(gate, "configured_max_live_runs", lambda: 12)
    monkeypatch.setattr(gate, "configured_memory_pressure_ceiling", lambda: 25.0)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: 1.5)


# ---------------------------------------------------------------------------
# spawn_gate: the admission observables (gateway CPU + live runs), not load
# ---------------------------------------------------------------------------
# The gate defers on the GATEWAY's own CPU (cgroup, 30-60s window) or on the live
# worker-run count — never on the 1-minute load, which punishes foreign work. The
# two gates FAIL OPEN (Nothing to measure -> Nothing imposed).


def test_gate_defers_when_gateway_cpu_exceeds_ceiling(gate_seam):
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=12.4, cores=8),
        reading=gate.GateReading(gateway_cpu=5.2, live_runs=3, load1=12.4),
        probe=lambda _t: 0.001,
    )
    assert allowed is False
    assert reason is not None
    assert "gateway cpu 5.20 cores > ceiling 4.00" in reason
    assert "30-60s loadprobe window" in reason


def test_gate_allows_when_gateway_cpu_is_under_ceiling_and_load_is_high(gate_seam):
    # The card's core case: load far above the old ceiling (12.4 > 8.0) must NOT defer —
    # foreign load punished our work. Only the gateway's own CPU and live runs matter.
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=12.4, cores=8),
        reading=gate.GateReading(gateway_cpu=2.1, live_runs=3, load1=12.4),
        probe=lambda _t: 0.001,
    )
    assert allowed is True
    assert reason is None


def test_gate_ceiling_is_exactly_at_the_gateway_cpu_boundary(gate_seam):
    # Ceiling 4.0: 4.0 itself is not "above" it, so the spawn goes ahead.
    allowed, _ = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=4.0, live_runs=1, load1=1.0),
        probe=lambda _t: 0.001,
    )
    assert allowed is True
    allowed, _ = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=4.01, live_runs=1, load1=1.0),
        probe=lambda _t: 0.001,
    )
    assert allowed is False


def test_gate_defers_when_live_runs_exceed_max(gate_seam):
    allowed, reason = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=1.0, live_runs=14, load1=1.0),
        probe=lambda _t: 0.0,
    )
    assert allowed is False
    assert reason is not None and "live runs 14 > max 12" in reason


def test_gate_allows_when_live_runs_are_within_max(gate_seam):
    allowed, reason = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=1.0, live_runs=8, load1=1.0),
        probe=lambda _t: 0.0,
    )
    assert allowed is True
    assert reason is None


def test_gate_disabled_ceiling_imposes_no_gateway_cpu_restriction(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_gateway_cpu_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_max_live_runs", lambda: None)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: None)
    allowed, reason = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=99.0, live_runs=99, load1=99.0),
    )
    assert allowed is True
    assert reason is None


def test_gate_fails_open_when_reading_is_unavailable(gate_seam, monkeypatch):
    """No loadprobe reading (collector down / unreadable): nothing to measure, nothing imposed."""
    monkeypatch.setattr(gate, "read_gate_reading", lambda: gate.GateReading(None, None, None))
    monkeypatch.setattr(gate, "sample_load", lambda: None)
    allowed, reason = gate.spawn_gate(probe=lambda _t: 0.0)
    assert (allowed, reason) == (True, None)


def test_gate_reference_load_warns_but_never_refuses(gate_seam, caplog):
    """spawn_load_ceiling is a REFERENCE safeguard: load above it warns (-> morning report)
    and still allows, because load includes foreign work the gateway did not create."""
    import logging

    with caplog.at_level(logging.WARNING):
        allowed, reason = gate.spawn_gate(
            reading=gate.GateReading(gateway_cpu=1.0, live_runs=1, load1=12.4),
            probe=lambda _t: 0.0,
        )
    assert allowed is True
    assert reason is None
    assert any("REFERENCE load" in r.message and "spawn_load_ceiling" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# spawn_gate: the memory-pressure admission gate (PSI some avg60)
# ---------------------------------------------------------------------------
# The 07.12 incident: gateway CPU and live-run gates both passed (0.7 cores / 5 runs) while
# the host spent 92.6 % of the last 10 s reclaiming pages and the fail-closed spawn hook
# stopped admitting even `uptime`. Admission now also reads memory pressure.


def test_memory_gate_allows_below_ceiling(gate_seam):
    allowed, reason = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=1.0, live_runs=2, load1=1.0),
        probe=lambda _t: 0.0,
        memory_pressure=3.4,
    )
    assert (allowed, reason) == (True, None)


def test_memory_gate_defers_above_ceiling_and_names_measurement_and_limit(gate_seam):
    allowed, reason = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=0.7, live_runs=5, load1=1.0),
        probe=lambda _t: 0.0,
        memory_pressure=92.6,
    )
    assert allowed is False
    assert reason == "memory pressure 92.6 % > ceiling 25.0 (avg60)"


def test_memory_gate_ceiling_boundary_is_not_above(gate_seam):
    allowed, _ = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=1.0, live_runs=1, load1=1.0),
        probe=lambda _t: 0.0,
        memory_pressure=25.0,
    )
    assert allowed is True


def test_memory_gate_fails_open_when_the_kernel_reports_no_psi(gate_seam, monkeypatch):
    """No /proc/pressure/memory (kernel without PSI, macOS, Windows): nothing to measure."""
    monkeypatch.setattr(gate, "read_memory_pressure", lambda: None)
    allowed, reason = gate.spawn_gate(
        reading=gate.GateReading(gateway_cpu=1.0, live_runs=1, load1=1.0),
        probe=lambda _t: 0.0,
    )
    assert (allowed, reason) == (True, None)


def test_memory_gate_uses_the_default_ceiling_when_the_key_is_unset(monkeypatch):
    """An unset key must apply the shipped default, never silently disable the gate."""
    monkeypatch.setattr("hermes_cli.config.load_config_readonly", lambda: {"kanban": {}})
    assert gate.configured_memory_pressure_ceiling() == gate.DEFAULT_SPAWN_MEMORY_PRESSURE_CEILING
    assert gate.DEFAULT_SPAWN_MEMORY_PRESSURE_CEILING > 0
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_gateway_cpu_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_max_live_runs", lambda: None)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: None)
    allowed, reason = gate.spawn_gate(memory_pressure=99.0)
    assert allowed is False
    assert reason is not None and "ceiling 25.0 (avg60)" in reason


def test_memory_gate_zero_disables_it(monkeypatch):
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"kanban": {"spawn_memory_pressure_ceiling": 0}},
    )
    assert gate.configured_memory_pressure_ceiling() is None
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_gateway_cpu_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_max_live_runs", lambda: None)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: None)
    allowed, reason = gate.spawn_gate(memory_pressure=92.6)
    assert (allowed, reason) == (True, None)


def test_read_memory_pressure_parses_some_avg60(monkeypatch, tmp_path):
    psi = tmp_path / "memory"
    psi.write_text(
        "some avg10=92.61 avg60=71.25 avg300=12.00 total=14432\n"
        "full avg10=79.60 avg60=55.50 avg300=8.00 total=12538\n",
        encoding="ascii",
    )
    monkeypatch.setattr(gate, "_MEMORY_PRESSURE_PATH", str(psi))
    # ``some`` is the early-warning line (any task stalled), avg60 the 1-minute window.
    assert gate.read_memory_pressure() == 71.25


def test_read_memory_pressure_returns_none_without_the_file(monkeypatch, tmp_path):
    monkeypatch.setattr(gate, "_MEMORY_PRESSURE_PATH", str(tmp_path / "missing"))
    assert gate.read_memory_pressure() is None


def test_read_memory_pressure_returns_none_on_garbage(monkeypatch, tmp_path):
    psi = tmp_path / "memory"
    psi.write_text("some avg10=oops\n", encoding="ascii")
    monkeypatch.setattr(gate, "_MEMORY_PRESSURE_PATH", str(psi))
    assert gate.read_memory_pressure() is None


def test_read_memory_pressure_is_a_real_number_on_this_host():
    value = gate.read_memory_pressure()
    if value is None:  # pragma: no cover — kernel without PSI
        pytest.skip("/proc/pressure/memory is not available on this host")
    assert 0.0 <= value <= 100.0


# ---------------------------------------------------------------------------
# spawn_gate: the owner-liveness probe
# ---------------------------------------------------------------------------


def test_gate_defers_when_owner_probe_times_out(gate_seam):
    def starved(_timeout):
        raise TimeoutError("no answer")

    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=3.1, cores=8), probe=starved
    )
    assert allowed is False
    assert reason is not None
    assert "owner probe timed out after 1.50 s" in reason
    assert "load 3.10" in reason


def test_gate_ignores_a_probe_it_cannot_make(gate_seam):
    """No control socket (dispatcher outside a gateway) is not evidence of starvation."""
    def no_socket(_timeout):
        raise OSError("no such file or directory")

    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=1.0, cores=8), probe=no_socket
    )
    assert allowed is True
    assert reason is None


def test_gate_disabled_probe_is_not_called(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: None)
    called = []
    gate.spawn_gate(sample=gate.LoadSample(0.0, 8), probe=lambda t: called.append(t))
    assert called == []


def test_gate_probe_timeout_string_names_the_pass_through(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: None)
    seen = {}

    def probe(timeout):
        seen["t"] = timeout
        return 0.0

    gate.spawn_gate(probe_timeout=0.25, sample=gate.LoadSample(0.0, 8), probe=probe)
    assert seen["t"] == 0.25


# ---------------------------------------------------------------------------
# reading and describing
# ---------------------------------------------------------------------------


def test_read_load1_returns_a_real_number():
    value = gate.read_load1()
    if value is None:  # pragma: no cover — non-Linux CI
        pytest.skip("/proc/loadavg and getloadavg both unavailable")
    assert value >= 0.0


def test_cpu_count_is_positive():
    assert gate.cpu_count() >= 1


def test_probe_owner_reports_no_socket_as_not_applicable(monkeypatch):
    """No control socket at all: the gate has nothing to measure, so it decides nothing."""
    def missing(*_a, **_k):
        raise FileNotFoundError(2, "no such file or directory")

    monkeypatch.setattr("hermes_cli.gateway_client.private_control_query", missing)
    assert gate.probe_owner(0.1) is None
    allowed, reason = gate.spawn_gate(
        ceiling=1.0, probe_timeout=0.1, sample=gate.LoadSample(load1=1.0, cores=8),
        probe=gate.probe_owner,
    )
    assert (allowed, reason) == (True, None)


def test_probe_owner_raises_when_the_dial_is_refused(monkeypatch):
    """Socket present, no listener: the starved-owner mode. Not "not applicable"."""
    def refused(*_a, **_k):
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr("hermes_cli.gateway_client.private_control_query", refused)
    with pytest.raises(ConnectionRefusedError):
        gate.probe_owner(0.1)


def test_probe_owner_raises_when_the_backlog_is_full(monkeypatch):
    """ECONNREFUSED/EAGAIN under starvation: the owner's accept loop is not running."""
    def jammed(*_a, **_k):
        raise BlockingIOError(11, "Resource temporarily unavailable")

    monkeypatch.setattr("hermes_cli.gateway_client.private_control_query", jammed)
    with pytest.raises(BlockingIOError):
        gate.probe_owner(0.1)


def test_probe_owner_raises_on_a_client_side_timeout(monkeypatch):
    """``GatewayClientError("Gateway bootstrap timed out")`` is a timeout, not "unknown"."""
    from hermes_cli.gateway_client import GatewayClientError

    def timed_out(*_a, **_k):
        raise GatewayClientError("Gateway bootstrap timed out")

    monkeypatch.setattr("hermes_cli.gateway_client.private_control_query", timed_out)
    with pytest.raises(GatewayClientError):
        gate.probe_owner(0.1)


def test_probe_owner_keeps_a_foreign_socket_out_of_the_gate(monkeypatch):
    """A socket that fails path/peer validation is not ours to measure (no starvation signal)."""
    from hermes_cli.gateway_runtime_discovery import DiscoveryError

    def foreign(*_a, **_k):
        raise DiscoveryError("unsafe_control_peer")

    monkeypatch.setattr("hermes_cli.gateway_client.private_control_query", foreign)
    assert gate.probe_owner(0.1) is None


# ---------------------------------------------------------------------------
# spawn_gate: busy-probe failures defer, unmeasurable ones do not
# ---------------------------------------------------------------------------


def _probe_raising(exc):
    def _probe(_timeout):
        raise exc

    return _probe


def test_gate_defers_when_the_owner_refuses_the_dial(gate_seam):
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=3.1, cores=8),
        probe=_probe_raising(ConnectionRefusedError(111, "Connection refused")),
    )
    assert allowed is False
    assert reason is not None and "refused" in reason and "load 3.10" in reason


def test_gate_defers_when_the_accept_backlog_is_full(gate_seam):
    """The incident mode: load below the ceiling, but the owner is not accepting."""
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=2.0, cores=8),
        probe=_probe_raising(BlockingIOError(11, "Resource temporarily unavailable")),
    )
    assert allowed is False
    assert reason is not None and "backlog full" in reason


def test_gate_defers_on_a_client_side_timeout(gate_seam):
    from hermes_cli.gateway_client import GatewayClientError

    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=2.0, cores=8),
        probe=_probe_raising(GatewayClientError("Gateway bootstrap timed out")),
    )
    assert allowed is False
    assert reason is not None and "timed out" in reason


def test_gate_defers_when_the_owner_answers_nothing(gate_seam):
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=2.0, cores=8),
        probe=_probe_raising(gate.OwnerUnavailable("answered nothing")),
    )
    assert allowed is False
    assert reason is not None and "timed out" in reason


def test_gate_ignores_a_probe_that_means_no_socket_of_ours(gate_seam):
    """``DiscoveryError`` (a foreign pointer) is still not evidence of starvation."""
    exc = type("DiscoveryError", (Exception,), {})("unsafe_control_pointer")
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=1.0, cores=8), probe=_probe_raising(exc)
    )
    assert (allowed, reason) == (True, None)


# ---------------------------------------------------------------------------
# the real socket: refused and backlog-full end to end
# ---------------------------------------------------------------------------


@pytest.fixture
def private_home(monkeypatch):
    """A HERMES_HOME whose ``gateway.sock`` the discovery layer will accept as ours.

    The home is deliberately created in a short base directory instead of under ``tmp_path``:
    an ``AF_UNIX`` path is capped at 108 bytes, and a deeply nested ``TMPDIR`` would make
    ``bind()`` raise ``OSError`` here — a fixture artefact that reads as a gate failure. The
    socket still sits at ``<home>/gateway.sock`` (the direct branch discovery validates); only
    the base is short. The base is removed in ``finally``.
    """
    import shutil
    import tempfile
    from pathlib import Path

    base = Path(tempfile.mkdtemp(prefix="lg", dir="/tmp"))
    home = base / "h"
    try:
        home.mkdir(mode=0o700)
        home.chmod(0o700)
        monkeypatch.setenv("HERMES_HOME", str(home))
        import hermes_constants

        monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda *a, **k: home)
        yield home
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _bind_gateway_socket(home, *, listen: bool):
    import socket as _socket

    path = home / "gateway.sock"
    encoded = str(path).encode()
    if len(encoded) > 100:
        pytest.skip(f"AF_UNIX limit 108 bytes: socket path is {len(encoded)} bytes ({path})")
    srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    srv.bind(str(path))
    path.chmod(0o600)
    if listen:
        srv.listen(0)  # backlog 0: one pending connect, and nothing ever accepts
    return srv


def test_probe_owner_against_a_real_refused_socket(private_home):
    import socket as _socket

    srv = _bind_gateway_socket(private_home, listen=False)
    try:
        with pytest.raises(ConnectionRefusedError):
            gate.probe_owner(0.2)
        allowed, reason = gate.spawn_gate(
            ceiling=1.0, probe_timeout=0.2, sample=gate.LoadSample(load1=2.0, cores=8),
            probe=gate.probe_owner,
        )
        assert allowed is False and reason is not None and "refused" in reason
    finally:
        srv.close()


def test_probe_owner_against_a_real_full_backlog(private_home):
    import socket as _socket

    srv = _bind_gateway_socket(private_home, listen=True)
    # Fill the single pending slot; nobody accepts, so this one is never served.
    filler = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    filler.settimeout(1.0)
    try:
        filler.connect(str(private_home / "gateway.sock"))
    except OSError:
        pytest.skip("kernel accepted the first connect into the backlog")
    try:
        with pytest.raises(OSError):
            gate.probe_owner(0.2)
        allowed, reason = gate.spawn_gate(
            ceiling=1.0, probe_timeout=0.2, sample=gate.LoadSample(load1=2.0, cores=8),
            probe=gate.probe_owner,
        )
        assert allowed is False
        assert reason is not None and ("backlog full" in reason or "timed out" in reason)
    finally:
        filler.close()
        srv.close()


# ---------------------------------------------------------------------------
# dispatcher wiring
# ---------------------------------------------------------------------------


def _deferring_gate(_reason="gateway cpu 5.20 cores > ceiling 4.00 (30-60s loadprobe window)"):
    def _gate(**_kw):
        return False, _reason

    return _gate


@pytest.mark.real_load_gate
def test_dispatch_defers_spawn_when_host_is_starved(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch,
):
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "spawn_gate", _deferring_gate())
    spawns = []

    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42

    with kbc.connect() as conn:
        task = kb.create_task(conn, title="a", assignee="alice")
        kb.create_task(conn, title="b", assignee="bob")
        res = kbd.dispatch_once(conn, spawn_fn=fake_spawn)
        row = kb.get_task(conn, task)

    assert spawns == []                       # nothing started
    assert res.spawned == []
    assert res.load_deferred and "ceiling" in res.load_deferred
    # Deprioritised, not failed: the card is still ready for a later tick.
    assert row is not None and row.status == "ready"
    assert row.consecutive_failures in (0, None)


@pytest.mark.real_load_gate
def test_dispatch_spawns_again_once_the_host_clears(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch,
):
    verdict = {"allow": False}

    def flaky_gate(**_kw):
        return (verdict["allow"], None if verdict["allow"] else "load 14.00 > ceiling 8.00 (reference, non-blocking)")

    monkeypatch.setattr(gate, "spawn_gate", flaky_gate)
    spawns = []

    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42

    with kbc.connect() as conn:
        task = kb.create_task(conn, title="a", assignee="alice")
        first = kbd.dispatch_once(conn, spawn_fn=fake_spawn)
        assert first.load_deferred
        assert spawns == []

        verdict["allow"] = True
        second = kbd.dispatch_once(conn, spawn_fn=fake_spawn)

    assert second.load_deferred is None
    assert spawns == [task]


@pytest.mark.real_load_gate
def test_deferred_tick_is_its_own_class_not_capacity(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch,
):
    """A load-deferred tick is its OWN class (host is the blocker), NOT 'saturation':
    it must neither read as capacity (workers proving host health) nor arm the
    'dispatcher stuck' warning — the watcher tracks it on a separate counter."""
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "spawn_gate", _deferring_gate("load 14.00 > ceiling 8.00 (reference, non-blocking)"))

    with kbc.connect() as conn:
        kb.create_task(conn, title="a", assignee="alice")
        res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 42)

    assert res.load_deferred
    # Not capacity: it must not collapse into "saturated ... workers are running".
    assert kbd.capacity_bound([res]) is False
    summary = kbsupp.describe_suppression([res])
    assert "load_deferred[load 14.00 > ceiling 8.00 (reference, non-blocking)]" in summary


@pytest.mark.real_load_gate
def test_load_gate_runs_after_reclaim_so_bookkeeping_stays_live(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch,
):
    """Promotion (todo -> ready) must still happen on a load-deferred tick."""
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "spawn_gate", _deferring_gate())

    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="parent", assignee="alice")
        child = kb.create_task(conn, title="child", assignee="alice", parents=[parent])
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (parent,))
        res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 42)
        row = kb.get_task(conn, child)

    assert res.load_deferred
    assert row is not None and row.status == "ready"


@pytest.mark.real_load_gate
def test_dispatch_still_spawns_when_the_gate_allows(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch,
):
    """Guard against an over-eager gate: a clear host must still get its worker."""
    monkeypatch.setattr(gate, "spawn_gate", lambda **_: (True, None))
    spawns = []

    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42

    with kbc.connect() as conn:
        task = kb.create_task(conn, title="a", assignee="alice")
        res = kbd.dispatch_once(conn, spawn_fn=fake_spawn)

    assert spawns == [task]
    assert res.load_deferred is None


# ---------------------------------------------------------------------------
# the explicit bypass: --ignore-load, and the CLI surfacing the fuse verdict
# ---------------------------------------------------------------------------


def _dispatch_parser(monkeypatch):
    """Return the ``dispatch`` argparse namespace builder for the CLI-path tests."""
    import argparse

    _root = argparse.ArgumentParser()
    from hermes_cli import kanban_parser

    parser = kanban_parser.build_parser(_root.add_subparsers())
    return parser


@pytest.mark.real_load_gate
def test_tick_budget_ignores_gate_only_with_explicit_flag(kanban_home, monkeypatch):
    """``ignore_load=True`` must not even call ``spawn_gate``, and must mark the result."""
    called = []

    def spy_gate(**_kw):
        called.append(True)
        return False, "gateway cpu 5.20 cores > ceiling 4.00 (30-60s loadprobe window)"

    monkeypatch.setattr(gate, "spawn_gate", spy_gate)
    import sqlite3 as _sqlite3

    res = kbd.DispatchResult()
    may_spawn, _ = kbd._tick_spawn_budget(
        conn=_sqlite3.connect(":memory:"), result=res, max_spawn=None,
        max_in_progress=None, board=None, ignore_load=True,
    )
    assert may_spawn is True
    assert called == []          # the fuse was NOT consulted
    assert res.load_ignored is True
    assert res.load_deferred is None

    # Without the flag the fuse is consulted and defers.
    res2 = kbd.DispatchResult()
    may_spawn2, _ = kbd._tick_spawn_budget(
        conn=_sqlite3.connect(":memory:"), result=res2, max_spawn=None,
        max_in_progress=None, board=None, ignore_load=False,
    )
    assert may_spawn2 is False
    assert not res2.load_ignored
    assert res2.load_deferred and "ceiling" in res2.load_deferred


@pytest.mark.real_load_gate
def test_dispatch_bypasses_load_fuse_with_ignore_load(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch,
):
    """The bypass flag is the only way past the fuse; the result reports it."""
    monkeypatch.setattr(gate, "spawn_gate", _deferring_gate("load 14.00 > ceiling 8.00 (reference, non-blocking)"))
    spawns = []

    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42

    with kbc.connect() as conn:
        task = kb.create_task(conn, title="a", assignee="alice")
        res = kbd.dispatch_once(conn, spawn_fn=fake_spawn, ignore_load=True)

    assert res.load_ignored is True
    assert res.load_deferred is None
    assert spawns == [task]


@pytest.mark.real_load_gate
def test_cli_dispatch_prints_load_deferral_reason(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch, capsys,
):
    """The CLI path must surface the fuse verdict with numbers, not defer silently."""
    from hermes_cli import kanban_ops

    monkeypatch.setattr(gate, "spawn_gate", _deferring_gate("gateway cpu 5.20 cores > ceiling 4.00 (30-60s loadprobe window)"))
    spawns = []

    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42

    with kbc.connect() as conn:
        kb.create_task(conn, title="a", assignee="alice")
        res = kbd.dispatch_once(conn, spawn_fn=fake_spawn)

    # Drive the real CLI handler over a patched dispatch_once so we assert the
    # handler's own printing, not just the result fields.
    def fake_dispatch_once(conn, **kwargs):
        return res

    monkeypatch.setattr(kanban_ops.kbd, "dispatch_once", fake_dispatch_once)
    parser = _dispatch_parser(monkeypatch)
    ns = parser.parse_args(["dispatch"])
    rc = kanban_ops._cmd_dispatch(ns)
    err = capsys.readouterr().err
    assert rc == 0
    assert "Load deferred: gateway cpu 5.20 cores > ceiling 4.00 (30-60s loadprobe window)" in err
    # Numbers, not a bare "no spawn". Load itself is a reference safeguard now, so the
    # deferred line names the two values that actually decide admission — the gateway's own
    # CPU and the live-run count — and the ceiling it crossed (asserted above).
    assert "gateway cpu 5.20 cores" in err and "ceiling 4.00" in err

    # The plain path must NOT claim a bypass.
    assert "BYPASSED" not in err


@pytest.mark.real_load_gate
def test_cli_dispatch_ignore_load_prints_bypass(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch, capsys,
):
    """A bypass must be visible: the flag spawns past the fuse and says so."""
    from hermes_cli import kanban_ops

    monkeypatch.setattr(gate, "spawn_gate", _deferring_gate("load 14.00 > ceiling 8.00 (reference, non-blocking)"))
    spawns = []

    def fake_spawn(task, workspace, board=None):
        spawns.append(task.id)
        return 42

    with kbc.connect() as conn:
        kb.create_task(conn, title="a", assignee="alice")
        res = kbd.dispatch_once(conn, spawn_fn=fake_spawn, ignore_load=True)

    def fake_dispatch_once(conn, **kwargs):
        return res

    monkeypatch.setattr(kanban_ops.kbd, "dispatch_once", fake_dispatch_once)
    parser = _dispatch_parser(monkeypatch)
    ns = parser.parse_args(["dispatch", "--ignore-load"])
    assert ns.ignore_load is True
    rc = kanban_ops._cmd_dispatch(ns)
    err = capsys.readouterr().err
    assert rc == 0
    assert "BYPASSED" in err
    assert res.load_ignored is True
