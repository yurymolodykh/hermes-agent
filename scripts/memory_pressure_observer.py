#!/usr/bin/env python3
"""Observation-only memory-pressure candidate (R2, owner decision 21.12.2026).

Reads the two kernel surfaces the owner thresholds are defined on -- ``MemAvailable`` from
``/proc/meminfo`` and ``full avg60`` from ``/proc/pressure/memory`` -- and emits a journal
signal when the overload state has held long enough.  It NEVER manages processes, changes
limits, cgroups, configs, services or schedules: there is no subprocess, no signal, and the
only file it may write is the journal named by ``--journal``.

Thresholds and holds (owner-decisions-20261221.md section 1):
  * pressure = MemAvailable < 2 GiB  OR  PSI full avg60 >= 5 %
  * hold     = pressure observed continuously for 60 s before ONE signal
  * recovery = absence of pressure observed continuously for 120 s
  * a missing sample is neither pressure nor recovery: it breaks the observed chain, so
    the hold / recovery clock restarts instead of advancing across the gap -- a sampler
    gap (rows absent for longer than MAX_SAMPLE_GAP_SECONDS) breaks the chain the same way
  * health needs BOTH metrics read and below their thresholds: one unreadable surface is
    "no data", never recovery; pressure needs only one metric at/over its threshold
  * a generation change (boot id / collector pid / counter) resets the chain: values from
    two generations are never compared or differenced

Synthetic traces (scaled time) are replayed with ``--samples`` (JSONL); ``--once`` prints
the live classification of a single probe.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

MEM_AVAILABLE_FLOOR_KIB = 2 * 1024 * 1024  # 2 GiB
PSI_FULL_AVG60_CEIL = 5.0  # percent
HOLD_SECONDS = 60.0
RECOVERY_SECONDS = 120.0
# Nominal probe interval of the observer is 5 s; a longer silence between two observed rows
# means the sampler did not run, so the elapsed time was never observed and is not counted.
MAX_SAMPLE_GAP_SECONDS = 15.0

MEMINFO_PATH = "/proc/meminfo"
PSI_PATH = "/proc/pressure/memory"


@dataclass
class ObserverState:
    """Between-sample memory of the state machine."""

    generation: Optional[str] = None
    phase: str = "normal"  # normal | pressure_pending | signaled | recovering
    pressure_acc_s: float = 0.0
    normal_acc_s: float = 0.0
    last_ts: Optional[float] = None
    last_class: Optional[bool] = None  # pressure class of the previous observed sample
    signals: int = 0
    recoveries: int = 0
    oom_kill_last: Optional[int] = None
    oom_kill_generation: Optional[str] = None


@dataclass
class Sample:
    """One probe.  ``None`` in a metric means the kernel gave no reading for it."""

    ts: float
    generation: str
    mem_available_kib: Optional[int] = None
    psi_full_avg60: Optional[float] = None
    oom_kill: Optional[int] = None
    extra: dict[str, Any] = field(default_factory=dict)


def _pressure_from_sample(sample: Sample) -> Optional[bool]:
    """``True``/``False`` from the owner thresholds, ``None`` when a reading is missing.

    Pressure is coherent with ONE metric at/over its threshold: a read sensor showing pressure
    is an observation, so a missing other metric never hides it.  Health (``False``) requires
    BOTH metrics read and below their thresholds: a missing surface is "no data", never recovery.
    """
    low_mem = (
        None
        if sample.mem_available_kib is None
        else sample.mem_available_kib < MEM_AVAILABLE_FLOOR_KIB
    )
    high_psi = (
        None
        if sample.psi_full_avg60 is None
        else sample.psi_full_avg60 >= PSI_FULL_AVG60_CEIL
    )
    if low_mem is True or high_psi is True:
        return True
    if low_mem is None or high_psi is None:
        return None
    return False


def _reset_chain(state: ObserverState) -> None:
    state.phase = "normal"
    state.pressure_acc_s = 0.0
    state.normal_acc_s = 0.0
    state.last_class = None
    state.oom_kill_last = None
    state.oom_kill_generation = None


def _update_oom_counter(state: ObserverState, sample: Sample) -> Optional[int]:
    """Counter delta inside ONE generation; a generation change yields ``None``, not a jump."""
    if sample.oom_kill is None:
        return None
    if state.oom_kill_generation != sample.generation or state.oom_kill_last is None:
        state.oom_kill_generation = sample.generation
        state.oom_kill_last = sample.oom_kill
        return None
    delta = sample.oom_kill - state.oom_kill_last
    state.oom_kill_last = sample.oom_kill
    # A counter that moved backwards inside one generation is a reset, not a negative delta.
    return delta if delta > 0 else None


def _event(state: ObserverState, kind: str, sample: Sample, **fields: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "ts": sample.ts,
        "event": kind,
        "generation": sample.generation,
        "mem_available_kib": sample.mem_available_kib,
        "psi_full_avg60": sample.psi_full_avg60,
        "signals": state.signals,
    }
    record.update(fields)
    return record


def _advance_hold(state: ObserverState, sample: Sample, cls: bool) -> Optional[dict[str, Any]]:
    """Accumulate observed time for one class; emit on threshold crossing."""
    dt = 0.0
    chain_continues = False
    if state.last_class is cls and state.last_ts is not None:
        gap = sample.ts - state.last_ts
        if 0 < gap <= MAX_SAMPLE_GAP_SECONDS:
            chain_continues = True
            dt = gap
    if not chain_continues:
        # Chain broken: absent rows (sampler gap), missing metrics, generation change or the
        # first sample.  Elapsed time was not observed -> dt = 0 AND the accumulators restart.
        state.pressure_acc_s = 0.0
        state.normal_acc_s = 0.0
    if cls:
        state.pressure_acc_s += dt
        state.normal_acc_s = 0.0
        if state.phase in ("normal", "recovering"):
            state.phase = "pressure_pending"
        if state.phase == "pressure_pending" and state.pressure_acc_s >= HOLD_SECONDS:
            state.signals += 1
            state.phase = "signaled"
            return {
                "event": "memory_pressure_signal",
                "hold_seconds": round(state.pressure_acc_s, 3),
                "threshold_mem_available_kib": MEM_AVAILABLE_FLOOR_KIB,
                "threshold_psi_full_avg60": PSI_FULL_AVG60_CEIL,
                "max_sample_gap_seconds": MAX_SAMPLE_GAP_SECONDS,
            }
        return None

    state.normal_acc_s += dt
    state.pressure_acc_s = 0.0
    if state.phase == "signaled" or state.phase == "recovering":
        state.phase = "recovering"
        if state.normal_acc_s >= RECOVERY_SECONDS:
            state.recoveries += 1
            state.phase = "normal"
            state.normal_acc_s = 0.0
            return {
                "event": "memory_pressure_recovered",
                "recovery_seconds": round(RECOVERY_SECONDS, 3),
            }
        return None
    # normal / pressure_pending with a non-pressure sample: a short burst ends silently
    state.phase = "normal"
    return None


def observe(state: ObserverState, sample: Sample) -> list[dict[str, Any]]:
    """Feed one sample; returns journal events emitted by this sample (usually none)."""
    events: list[dict[str, Any]] = []
    if state.generation is not None and sample.generation != state.generation:
        _reset_chain(state)
        events.append(_event(state, "generation_reset", sample))
    state.generation = sample.generation

    delta = _update_oom_counter(state, sample)
    if delta is not None:
        events.append(_event(state, "oom_kill_delta", sample, delta=delta))

    pressure = _pressure_from_sample(sample)
    if pressure is None:
        # Missing reading (both metrics, or the healthy reading needs both): breaks the
        # observed chain; neither hold nor recovery advances and accumulators restart.
        state.last_class = None
        state.last_ts = sample.ts
        state.pressure_acc_s = 0.0
        state.normal_acc_s = 0.0
        return events

    emitted = _advance_hold(state, sample, pressure)
    if emitted is not None:
        kind = emitted.pop("event")
        events.append(_event(state, kind, sample, **emitted))
    state.last_class = pressure
    state.last_ts = sample.ts
    return events


def replay(samples: Iterable[Sample]) -> tuple[list[dict[str, Any]], ObserverState]:
    """Run the state machine over a trace; returns (events, final state)."""
    state = ObserverState()
    events: list[dict[str, Any]] = []
    for sample in samples:
        events.extend(observe(state, sample))
    return events, state


def read_proc_sample(generation: str, ts: float) -> Sample:
    """Read the two kernel surfaces once; missing/unreadable surfaces stay ``None``."""
    mem_available: Optional[int] = None
    try:
        for line in Path(MEMINFO_PATH).read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                mem_available = int(line.split()[1])
                break
    except (OSError, ValueError, IndexError):
        mem_available = None

    psi_full: Optional[float] = None
    try:
        for line in Path(PSI_PATH).read_text(encoding="ascii").splitlines():
            if not line.startswith("full "):
                continue
            for token in line.split()[1:]:
                name, _, value = token.partition("=")
                if name == "avg60":
                    psi_full = float(value)
                    break
    except (OSError, ValueError):
        psi_full = None
    return Sample(ts=ts, generation=generation, mem_available_kib=mem_available, psi_full_avg60=psi_full)


def load_samples(path: Path) -> list[Sample]:
    """JSONL trace: one object per line with ts/generation and optional metrics."""
    samples: list[Sample] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        row = json.loads(raw)
        samples.append(
            Sample(
                ts=float(row["ts"]),
                generation=str(row.get("generation", "gen-0")),
                mem_available_kib=row.get("mem_available_kib"),
                psi_full_avg60=row.get("psi_full_avg60"),
                oom_kill=row.get("oom_kill"),
            )
        )
    return samples


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--samples", type=Path, help="JSONL synthetic trace to replay")
    group.add_argument("--once", action="store_true", help="read /proc once and print state")
    parser.add_argument("--journal", type=Path, help="append emitted events to this JSONL file")
    parser.add_argument("--generation", default="live", help="generation label for --once")
    parser.add_argument("--ts", type=float, default=0.0, help="synthetic timestamp for --once")
    args = parser.parse_args(argv)

    if args.once:
        sample = read_proc_sample(args.generation, args.ts)
        events = [
            {
                "ts": sample.ts,
                "generation": sample.generation,
                "mem_available_kib": sample.mem_available_kib,
                "psi_full_avg60": sample.psi_full_avg60,
                "pressure": _pressure_from_sample(sample),
            }
        ]
    else:
        events, _state = replay(load_samples(args.samples))

    for event in events:
        line = json.dumps(event, ensure_ascii=False)
        print(line)
        if args.journal is not None:
            with args.journal.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
