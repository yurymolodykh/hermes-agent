"""Observation-only memory-pressure candidate: synthetic traces on a scaled time axis (R2).

Owner decision 21.12.2026 (owner-decisions-20261221.md section 1): MemAvailable floor 2 GiB,
PSI full avg60 >= 5 %, 60 s hold, 120 s recovery, missing sample is not recovery, generation
change is not a delta.  These tests replay traces built in memory -- no wall-clock sleep --
and pin the four required behaviours plus the CLI exit codes.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "memory_pressure_observer.py"
GIB_KIB = 1024 * 1024


def _load():
    spec = importlib.util.spec_from_file_location("memory_pressure_observer", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module's string annotations through sys.modules.
    sys.modules.setdefault("memory_pressure_observer", mod)
    spec.loader.exec_module(mod)
    return mod


def _sample(mod, ts, *, mem_gib=8.0, psi=0.1, generation="gen-1", oom=None):
    # ``mem_gib`` / ``psi`` accept None to model a missing reading.
    """Build one synthetic sample; ``mem_gib``/``psi`` set to None model a missing reading."""
    return mod.Sample(
        ts=ts,
        generation=generation,
        mem_available_kib=None if mem_gib is None else int(mem_gib * GIB_KIB),
        psi_full_avg60=psi,
        oom_kill=oom,
    )


def _kind(events, kind):
    return [e for e in events if e["event"] == kind]


def test_short_burst_never_signals():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.5) for t in range(0, 55, 5)]  # 50 s of pressure
    trace += [_sample(m, t, mem_gib=8.0) for t in range(55, 130, 5)]  # then healthy
    events, state = m.replay(trace)
    assert _kind(events, "memory_pressure_signal") == []
    assert state.signals == 0
    assert state.phase == "normal"


def test_psi_only_pressure_holds_sixty_seconds_then_one_signal():
    m = _load()
    trace = [_sample(m, t, mem_gib=8.0, psi=6.0) for t in range(0, 180, 5)]
    events, state = m.replay(trace)
    signals = _kind(events, "memory_pressure_signal")
    assert len(signals) == 1
    assert signals[0]["ts"] == 60.0
    assert state.signals == 1
    assert state.phase == "signaled"
    assert signals[0]["threshold_mem_available_kib"] == 2 * GIB_KIB
    assert signals[0]["threshold_psi_full_avg60"] == 5.0


def test_mem_available_below_two_gib_also_counts_as_pressure():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.9, psi=0.0) for t in range(0, 70, 5)]
    events, _state = m.replay(trace)
    assert len(_kind(events, "memory_pressure_signal")) == 1


def test_threshold_boundary_is_not_pressure():
    m = _load()
    # Exactly 2 GiB is NOT below the floor; exactly 5.0 % IS at or above the PSI ceiling.
    trace = [_sample(m, t, mem_gib=2.0, psi=4.99) for t in range(0, 130, 5)]
    events, _state = m.replay(trace)
    assert _kind(events, "memory_pressure_signal") == []


def test_missing_samples_are_not_recovery():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0) for t in range(0, 65, 5)]
    # 300 s of missing metrics: must not read as a healthy window.
    trace += [_sample(m, t, mem_gib=None, psi=None) for t in range(70, 370, 5)]
    events, state = m.replay(trace)
    assert len(_kind(events, "memory_pressure_signal")) == 1
    assert _kind(events, "memory_pressure_recovered") == []
    assert state.phase == "signaled"
    assert state.normal_acc_s == 0.0


def test_missing_samples_break_the_hold_chain():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0) for t in range(0, 35, 5)]  # 30 s pressure
    trace += [_sample(m, t, mem_gib=None, psi=None) for t in range(35, 70, 5)]  # gap
    trace += [_sample(m, t, mem_gib=1.0) for t in range(70, 105, 5)]  # another 30 s
    events, _state = m.replay(trace)
    assert _kind(events, "memory_pressure_signal") == []


def test_absent_sampler_rows_break_the_hold_chain():
    """Rows simply absent (collector stopped) must not count as observed pressure time."""
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0) for t in range(0, 35, 5)]  # 30 s pressure
    trace += [_sample(m, t, mem_gib=1.0) for t in range(70, 105, 5)]  # 35 s of silence, 30 s pressure
    events, state = m.replay(trace)
    assert _kind(events, "memory_pressure_signal") == []
    assert state.pressure_acc_s < 60.0


def test_single_absent_row_does_not_carry_the_hold():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0) for t in (0, 5, 10)]  # 10 s pressure
    trace += [_sample(m, t, mem_gib=1.0) for t in (310, 315)]  # 300 s without rows
    events, _state = m.replay(trace)
    assert _kind(events, "memory_pressure_signal") == []


def test_absent_rows_break_the_recovery_window():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0) for t in range(0, 65, 5)]  # signal at 60
    trace += [_sample(m, t, mem_gib=8.0) for t in range(70, 200, 5)]  # healthy rows with holes
    trace = [s for s in trace if not (120 <= s.ts <= 140)]  # 25 s without rows in the middle
    events, state = m.replay(trace)
    assert len(_kind(events, "memory_pressure_signal")) == 1
    assert _kind(events, "memory_pressure_recovered") == []
    assert state.phase == "recovering"
    assert state.normal_acc_s < 120.0

    # After the hole, 120 s of continuous observed health is still required.
    trace += [_sample(m, t, mem_gib=8.0) for t in range(200, 325, 5)]
    events, state = m.replay(trace)
    recovered = _kind(events, "memory_pressure_recovered")
    assert len(recovered) == 1
    # The hole ended at 145: 120 s of observed health from there => ts 265, not 140+120=260.
    assert recovered[0]["ts"] == 265.0


def test_unreadable_metric_is_not_health_and_blocks_recovery():
    """One missing surface (PSI) is "no data", never a healthy window."""
    m = _load()
    trace = [_sample(m, t, mem_gib=8.0, psi=6.0) for t in range(0, 65, 5)]
    trace += [_sample(m, t, mem_gib=8.0, psi=None) for t in range(70, 200, 5)]
    events, state = m.replay(trace)
    assert len(_kind(events, "memory_pressure_signal")) == 1
    assert _kind(events, "memory_pressure_recovered") == []
    assert state.normal_acc_s == 0.0


def test_pressure_seen_by_one_readable_metric_still_signals():
    m = _load()
    trace = [_sample(m, t, mem_gib=None, psi=6.0) for t in range(0, 70, 5)]
    events, _state = m.replay(trace)
    assert len(_kind(events, "memory_pressure_signal")) == 1


def test_missing_meminfo_with_healthy_psi_is_not_health():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0, psi=1.0) for t in range(0, 65, 5)]
    trace += [_sample(m, t, mem_gib=None, psi=0.1) for t in range(70, 220, 5)]
    events, _state = m.replay(trace)
    assert _kind(events, "memory_pressure_recovered") == []


def test_recovery_needs_one_hundred_twenty_healthy_seconds():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0) for t in range(0, 65, 5)]
    trace += [_sample(m, t, mem_gib=8.0) for t in range(65, 180, 5)]  # 115 s healthy
    events, state = m.replay(trace)
    assert _kind(events, "memory_pressure_recovered") == []
    assert state.phase == "recovering"

    trace += [_sample(m, t, mem_gib=8.0) for t in range(180, 195, 5)]  # reaches 120 s
    events, state = m.replay(trace)
    assert len(_kind(events, "memory_pressure_recovered")) == 1
    assert state.phase == "normal"


def test_recovery_resets_and_second_pressure_signals_again():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0) for t in range(0, 65, 5)]
    trace += [_sample(m, t, mem_gib=8.0) for t in range(65, 190, 5)]
    trace += [_sample(m, t, mem_gib=1.0) for t in range(190, 260, 5)]
    events, state = m.replay(trace)
    assert len(_kind(events, "memory_pressure_signal")) == 2
    assert len(_kind(events, "memory_pressure_recovered")) == 1
    assert state.signals == 2


def test_generation_change_is_not_a_counter_delta():
    m = _load()
    trace = [
        _sample(m, 0, generation="gen-1", oom=5),
        _sample(m, 5, generation="gen-1", oom=7),  # +2 inside one generation
        _sample(m, 10, generation="gen-2", oom=500),  # new generation: not a +493 delta
        _sample(m, 15, generation="gen-2", oom=501),
    ]
    events, state = m.replay(trace)
    deltas = _kind(events, "oom_kill_delta")
    assert [d["delta"] for d in deltas] == [2, 1]
    assert all(d["generation"] in ("gen-1", "gen-2") for d in deltas)
    assert state.oom_kill_last == 501


def test_generation_change_resets_the_pressure_hold():
    m = _load()
    trace = [_sample(m, t, mem_gib=1.0, generation="gen-1") for t in range(0, 40, 5)]
    trace += [_sample(m, t, mem_gib=1.0, generation="gen-2") for t in range(40, 75, 5)]
    events, _state = m.replay(trace)
    assert _kind(events, "generation_reset")
    assert _kind(events, "memory_pressure_signal") == []


def test_cli_samples_trace_returns_zero(tmp_path: Path, capsys):
    m = _load()
    trace = tmp_path / "trace.jsonl"
    rows = [
        {"ts": t, "generation": "g1", "mem_available_kib": 1024 * 1024, "psi_full_avg60": 12.0}
        for t in range(0, 70, 5)
    ]
    trace.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    journal = tmp_path / "journal.jsonl"
    rc = m.main(["--samples", str(trace), "--journal", str(journal)])
    assert rc == 0
    printed = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert [e["event"] for e in printed] == ["memory_pressure_signal"]
    written = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert written == printed


def test_cli_once_reads_proc_without_state(tmp_path: Path, capsys, monkeypatch):
    m = _load()
    if not Path("/proc/meminfo").exists() or not Path("/proc/pressure/memory").exists():
        pytest.skip("no Linux /proc surfaces on this host")
    rc = m.main(["--once", "--ts", "1.5"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert out["ts"] == 1.5
    assert isinstance(out["mem_available_kib"], int)
    assert isinstance(out["psi_full_avg60"], float)
    assert out["pressure"] is False
    assert not (tmp_path / "journal.jsonl").exists()


def test_observer_signals_without_touching_processes(tmp_path: Path, capsys, monkeypatch):
    """A pressure episode is recorded as a journal event only: no signal is sent, no
    process is touched and -- without --journal -- no file is written."""
    import os
    import signal

    m = _load()
    sent: list[object] = []

    def _forbidden(*args, **kwargs):
        sent.append("kill")
        raise AssertionError("observer must never signal a process")

    monkeypatch.setattr(os, "kill", _forbidden)
    monkeypatch.setattr(signal, "raise_signal", _forbidden)

    trace = tmp_path / "trace.jsonl"
    rows = [
        {"ts": t, "generation": "g1", "mem_available_kib": 1024 * 1024, "psi_full_avg60": 0.1}
        for t in range(0, 70, 5)
    ]
    trace.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    before = set(tmp_path.iterdir())
    monkeypatch.chdir(tmp_path)
    rc = m.main(["--samples", str(trace)])
    assert rc == 0
    assert sent == []
    assert set(tmp_path.iterdir()) == before
    printed = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert [e["event"] for e in printed] == ["memory_pressure_signal"]
