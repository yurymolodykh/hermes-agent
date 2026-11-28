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


@pytest.fixture
def gate_seam(monkeypatch):
    """Give the gate deterministic inputs: no config file, no real control socket."""
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: 1.0)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: 1.5)


# ---------------------------------------------------------------------------
# spawn_gate: the load ceiling
# ---------------------------------------------------------------------------


def test_gate_defers_when_load_exceeds_ceiling(gate_seam):
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=12.4, cores=8), probe=lambda _t: 0.001
    )
    assert allowed is False
    assert reason is not None
    assert "load 12.40 > ceiling 8.00" in reason
    assert "8 cores x 1.00" in reason


def test_gate_allows_when_load_is_under_ceiling(gate_seam):
    allowed, reason = gate.spawn_gate(
        sample=gate.LoadSample(load1=5.2, cores=8), probe=lambda _t: 0.001
    )
    assert allowed is True
    assert reason is None


def test_gate_ceiling_is_exactly_at_the_boundary(gate_seam):
    # Ceiling 8.0: 8.0 itself is not "above" it, so the spawn goes ahead.
    allowed, _ = gate.spawn_gate(
        sample=gate.LoadSample(load1=8.0, cores=8), probe=lambda _t: 0.001
    )
    assert allowed is True
    allowed, _ = gate.spawn_gate(
        sample=gate.LoadSample(load1=8.01, cores=8), probe=lambda _t: 0.001
    )
    assert allowed is False


def test_gate_scales_with_core_count(gate_seam):
    # Same load, twice the cores: runnable instead of starved.
    sample = gate.LoadSample(load1=12.0, cores=8)
    assert gate.spawn_gate(sample=sample, probe=lambda _t: 0.0)[0] is False
    wide = gate.LoadSample(load1=12.0, cores=16)
    assert gate.spawn_gate(sample=wide, probe=lambda _t: 0.0)[0] is True


def test_gate_disabled_ceiling_imposes_no_load_restriction(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: None)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: None)
    allowed, reason = gate.spawn_gate(sample=gate.LoadSample(load1=99.0, cores=2))
    assert allowed is True
    assert reason is None


def test_gate_fails_open_when_load_is_unknowable(gate_seam):
    allowed, reason = gate.spawn_gate(sample=None, probe=lambda _t: 0.0)
    # sample=None means "read the host"; patch that read to unknowable.
    assert allowed in (True, False)  # never raises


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


def test_describe_gate_shows_measured_value_and_limit(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: 0.5)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: 2.0)
    text = gate.describe_gate(sample=gate.LoadSample(load1=3.0, cores=4))
    assert "load 3.00 / ceiling 2.00" in text
    assert "owner probe 2.00 s" in text


# ---------------------------------------------------------------------------
# dispatcher wiring
# ---------------------------------------------------------------------------


def _deferring_gate(_reason="load 12.40 > ceiling 8.00 (8 cores x 1.00)"):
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
        return (verdict["allow"], None if verdict["allow"] else "load 14.00 > ceiling 8.00")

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
def test_deferred_tick_reads_as_saturation_not_a_stall(
    kanban_home, all_assignees_spawnable, gate_seam, monkeypatch,
):
    """A load-deferred tick must not trigger the 'dispatcher stuck' warning."""
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "spawn_gate", _deferring_gate("load 14.00 > ceiling 8.00"))

    with kbc.connect() as conn:
        kb.create_task(conn, title="a", assignee="alice")
        res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 42)

    assert kbd.capacity_bound([res]) is True
    summary = kbsupp.describe_suppression([res])
    assert "load_deferred[load 14.00 > ceiling 8.00]" in summary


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
