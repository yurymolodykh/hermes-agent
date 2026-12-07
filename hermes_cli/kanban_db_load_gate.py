"""Host-load gate for the Kanban dispatcher: do not spawn a worker into a starved host.

Workers died "при живом шлюзе": the gateway was ``active`` with ``NRestarts=0`` and the
port held by the same pid, yet a worker's turn reported that it could not reach the owner
(the session store). The cause was not a restart but CPU starvation — ``load average``
14.4 on 8 cores, the gateway at 77 % CPU, six concurrent workers, and heavy children
(``tsc``, ``compileall``, ``dotnet``/RAG indexing) competing with the owner on equal
terms. The event loop could not serve the workers' internal requests in time, so a turn
died exactly as it would have during a restart.

The concurrency caps (``kanban.max_in_progress``) bound the *number* of workers, which
says nothing about what the host can actually run. This gate bounds the host's measured
load before each spawn, and the same tick asks the owner one cheap question over its
control socket: if the owner cannot answer within ``kanban.spawn_probe_timeout``, it is
starved, and starting another worker would only make it worse.

A third admission key covers the failure the first two could not see: on 07.12.2026 five
workers plus their children pushed the host into page reclaim — ``/proc/pressure/memory``
``some avg10 = 92.6 %``, ``full avg10 = 79.6 %`` — while the gateway was at 0.7 cores and
only 5 runs were live, so both CPU/run gates passed with zero memory headroom and the
process-spawn hook (fail-closed, 10 s) stopped admitting even ``uptime``. The gate now also
refuses a spawn while memory PSI stays above ``kanban.spawn_memory_pressure_ceiling``.

Both checks fail OPEN where the gate genuinely has nothing to measure: a host where
``/proc/loadavg`` is unreadable (macOS, Windows), or a dispatcher running outside a
gateway (no control socket at all). They do NOT fail open when the socket exists but does
not serve — a refused dial, a full accept backlog, a silent peer — because that is exactly
the starved-owner mode the gate exists for: under CPU starvation the owner's event loop
stops calling ``accept()``, the kernel fills the backlog and ``connect()`` returns
``EAGAIN``/``ECONNREFUSED``. Reading those as "not applicable" would let the very spawn
that must be deferred go ahead.
"""

from __future__ import annotations

import errno
import logging
import os
import time
from typing import List, NamedTuple, Optional

log = logging.getLogger(__name__)

# Defaults are deliberately conservative so the behaviour changes on the FIRST tick:
#   * 0.80 of the core count — the host keeps headroom for the owner and for the
#     interactive work a human is waiting on, instead of running at N×cores.
#   * 1.5 s for one round-trip on the owner's control socket; the measured healthy
#     answer on this host is ~1.5 ms, so this is three orders of magnitude of slack and
#     only trips on a genuinely wedged event loop.
DEFAULT_SPAWN_LOAD_CEILING = 0.80
DEFAULT_SPAWN_PROBE_TIMEOUT_S = 1.5
# Admission thresholds chosen from the operator's continuous 30 s loadprobe sampling
# (06.12.2026; profile durable/loadprobe). Healthy gateway is 1.0-2.5 cores and each
# worker 0.3-0.5 cores; the 28.11 starvation incident was the gateway at ~77 % of 8 cores
# with a wedged event loop. See the same justification in config_defaults.py.
DEFAULT_GATEWAY_CPU_CEILING = 4.0
DEFAULT_MAX_LIVE_RUNS = 12
# Memory PSI ceiling (percent of the 60 s window in which at least one task stalled on
# memory). Chosen from live sampling on this host: an idle/busy-but-healthy background sits
# at avg60 0.0-0.6 % even while builds run (avg300 up to ~30 % during heavy work), while the
# 07.12 incident held some avg10 = 92.6 % / full avg10 = 79.6 % with the spawn hook refusing
# even `uptime`. 25 % is >40x the healthy background and far below the stall that wedges the
# host — it defers only when a quarter of the last minute was spent reclaiming pages.
DEFAULT_SPAWN_MEMORY_PRESSURE_CEILING = 25.0
# Kernel PSI file; absent on kernels built without CONFIG_PSI and on macOS/Windows -> gate
# fails OPEN (nothing to measure), exactly like /proc/loadavg.
_MEMORY_PRESSURE_PATH = "/proc/pressure/memory"


class GateReading(NamedTuple):
    """The two admission observables plus the reference load, at decision time.

    ``gateway_cpu`` is the gateway cgroup's CPU in CORES over a 30-60 s window, ``live_runs``
    the number of live worker runs, ``load1`` the 1-minute load (kept only as a reference).
    Any field may be ``None`` where the source is unavailable -> that gate fails OPEN.
    """

    gateway_cpu: Optional[float]
    live_runs: Optional[int]
    load1: Optional[float]


class LoadSample(NamedTuple):
    """One reading of the host's 1-minute load and its core count."""

    load1: float
    cores: int

    @property
    def ratio(self) -> float:
        return self.load1 / self.cores if self.cores > 0 else 0.0


def read_load1() -> Optional[float]:
    """1-minute load average, or None where the host does not report one.

    ``os.getloadavg`` is the portable call, but it silently returns ``(0, 0, 0)`` in
    some container/chroot setups where ``/proc`` is not mounted; ``0`` would read as
    "idle host" and defeat the gate, so the value is re-read from ``/proc/loadavg``
    when that file exists and a real number is required.
    """
    try:
        load1 = float(os.getloadavg()[0])
    except (OSError, AttributeError, ValueError, IndexError):
        load1 = None
    try:
        with open("/proc/loadavg", "r", encoding="ascii") as handle:
            from_proc = float(handle.read().split()[0])
        if load1 is None or from_proc > load1:
            return from_proc
        return load1
    except (OSError, ValueError, IndexError):
        return load1


def cpu_count() -> int:
    """Cores the host can actually run on (cgroup-aware via ``os.process_cpu_count``
    when available, so a container capped below the physical core count is not
    measured against cores it may not use)."""
    for getter in ("process_cpu_count", "cpu_count"):
        fn = getattr(os, getter, None)
        if fn is None:
            continue
        try:
            value = int(fn() or 0)
        except (OSError, ValueError, TypeError):
            continue
        if value > 0:
            return value
    return 1


def sample_load() -> Optional[LoadSample]:
    """A fresh (:class:`LoadSample`) reading, or None when load is unknowable."""
    load1 = read_load1()
    if load1 is None:
        return None
    return LoadSample(load1=load1, cores=cpu_count())


def configured_load_ceiling() -> Optional[float]:
    """``kanban.spawn_load_ceiling`` as a positive float, or None to disable the gate.

    The value is a multiple of the core count (``K`` in the card's wording, ``K <= 1.0``
    keeps the host answering its own workers). ``0`` disables the gate explicitly, which
    is how an operator turns it off without reverting the code.
    """
    try:
        from hermes_cli.config import load_config_readonly

        raw = (load_config_readonly() or {}).get("kanban", {}).get("spawn_load_ceiling")
    except Exception:
        return DEFAULT_SPAWN_LOAD_CEILING
    if raw is None:
        return DEFAULT_SPAWN_LOAD_CEILING
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SPAWN_LOAD_CEILING
    if value <= 0:
        return None
    return value


def configured_probe_timeout() -> Optional[float]:
    """``kanban.spawn_probe_timeout`` in seconds, or None to skip the owner probe."""
    try:
        from hermes_cli.config import load_config_readonly

        raw = (load_config_readonly() or {}).get("kanban", {}).get("spawn_probe_timeout")
    except Exception:
        return DEFAULT_SPAWN_PROBE_TIMEOUT_S
    if raw is None:
        return DEFAULT_SPAWN_PROBE_TIMEOUT_S
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SPAWN_PROBE_TIMEOUT_S
    return value if value > 0 else None


def configured_gateway_cpu_ceiling() -> Optional[float]:
    """``kanban.spawn_gateway_cpu_ceiling`` in cores, or None to disable the gateway-CPU gate."""
    try:
        from hermes_cli.config import load_config_readonly

        raw = (load_config_readonly() or {}).get("kanban", {}).get("spawn_gateway_cpu_ceiling")
    except Exception:
        return DEFAULT_GATEWAY_CPU_CEILING
    if raw is None:
        return DEFAULT_GATEWAY_CPU_CEILING
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_GATEWAY_CPU_CEILING
    return value if value > 0 else None


def configured_max_live_runs() -> Optional[int]:
    """``kanban.spawn_max_live_runs`` as a positive int, or None to disable the live-runs gate."""
    try:
        from hermes_cli.config import load_config_readonly

        raw = (load_config_readonly() or {}).get("kanban", {}).get("spawn_max_live_runs")
    except Exception:
        return DEFAULT_MAX_LIVE_RUNS
    if raw is None:
        return DEFAULT_MAX_LIVE_RUNS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_LIVE_RUNS
    return value if value > 0 else None


def configured_memory_pressure_ceiling() -> Optional[float]:
    """``kanban.spawn_memory_pressure_ceiling`` in percent, or None to disable the gate.

    Unset keeps the conservative default rather than silently disabling the gate — an
    operator who never heard of the key still gets the protector. ``0`` disables it.
    """
    try:
        from hermes_cli.config import load_config_readonly

        raw = (load_config_readonly() or {}).get("kanban", {}).get("spawn_memory_pressure_ceiling")
    except Exception:
        return DEFAULT_SPAWN_MEMORY_PRESSURE_CEILING
    if raw is None:
        return DEFAULT_SPAWN_MEMORY_PRESSURE_CEILING
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SPAWN_MEMORY_PRESSURE_CEILING
    return value if value > 0 else None


def read_memory_pressure() -> Optional[float]:
    """Memory PSI ``some avg60`` in percent, or None where the kernel reports none.

    ``some`` counts any task stalled on memory: it is the early-warning line and is what the
    incident skewered (92.6 %). ``avg60`` rather than ``avg10`` because a single 10 s spike
    from one compile must not hold the queue — a minute of sustained reclaim is the state
    that starves every new process. No ``/proc/pressure/memory`` (kernel without PSI,
    macOS, Windows) means nothing to measure: the gate fails OPEN.
    """
    try:
        with open(_MEMORY_PRESSURE_PATH, "r", encoding="ascii") as handle:
            for line in handle:
                if not line.startswith("some "):
                    continue
                for field in line.split()[1:]:
                    if not field.startswith("avg60="):
                        continue
                    return float(field.split("=", 1)[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


# Loadprobe CSV lives under the active home's durable/loadprobe, written by the resident
# loadprobe-collect.service every 30 s with a fixed header; ``cpu_gate_s`` is CPU-seconds
# per 30-60 s window (cores = cpu_gate_s / 30) and ``live_runs`` the live worker-run count.
_LOADPROBE_REL = ("durable", "loadprobe", "data")
_STALE_AFTER_S = 120.0  # a reading older than this means the collector is not driving the gate


def _loadprobe_candidate_dirs() -> list[str]:
    """All places a loadprobe CSV series can live for this install.

    The collector runs from a profile-styled home (``profiles/<name>/durable/loadprobe``)
    and is installed once, while the spawn gate may run under the base home or under any
    profile home. Looking only at ``get_hermes_home()/durable`` made the gate read nothing
    at all and fail open silently — every spawn decision lost its real measurement.
    """
    try:
        from hermes_constants import get_hermes_home

        home = get_hermes_home()
    except Exception:
        return []
    out: list[str] = []
    out.append(os.path.join(home, *_LOADPROBE_REL))
    for root in (home, os.path.dirname(home), os.path.dirname(os.path.dirname(home))):
        prof = os.path.join(root, "profiles")
        try:
            names = sorted(os.listdir(prof))
        except OSError:
            continue
        out.extend(os.path.join(prof, n, *_LOADPROBE_REL) for n in names)
    return [d for d in dict.fromkeys(out) if os.path.isdir(d)]


def _loadprobe_data_dir() -> Optional[str]:
    """The candidate directory holding the freshest ``loadprobe-*.csv`` series."""
    best: Optional[str] = None
    best_mtime = -1.0
    for d in _loadprobe_candidate_dirs():
        try:
            newest = sorted(f for f in os.listdir(d) if f.startswith("loadprobe-") and f.endswith(".csv"))
        except OSError:
            continue
        if not newest:
            continue
        try:
            mtime = os.path.getmtime(os.path.join(d, newest[-1]))
        except OSError:
            continue
        if mtime > best_mtime:
            best, best_mtime = d, mtime
    return best


def read_gate_reading() -> GateReading:
    """Fresh ``cpu_gate_s``/``live_runs``/``load1`` from the loadprobe collector, or a fully
    ``None`` reading when the source is absent or stale.

    Fails OPEN: an unreadable/stale loadprobe CSV imposes no restriction on the spawn. Only a
    fresh reading can defer one.
    """
    data_dir = _loadprobe_data_dir()
    if not data_dir:
        return GateReading(None, None, None)
    try:
        # The collector writes one CSV per calendar day plus a header; pick the newest.
        csvs = [f for f in os.listdir(data_dir) if f.startswith("loadprobe-") and f.endswith(".csv")]
        if not csvs:
            return GateReading(None, None, None)
        newest = sorted(csvs)[-1]
        with open(os.path.join(data_dir, newest), "r", encoding="ascii") as fh:
            lines = fh.read().splitlines()
        if len(lines) < 2:
            return GateReading(None, None, None)
        last = lines[-1].split(";")
        if len(last) < 11:
            return GateReading(None, None, None)
        try:
            import datetime as _dt
            stamp = float(time.mktime(_dt.datetime.fromisoformat(last[0]).timetuple()))
        except (TypeError, ValueError, OverflowError):
            stamp = None
        if stamp is not None and (time.time() - stamp) > _STALE_AFTER_S:
            return GateReading(None, None, None)
        cpu_s = float(last[1])  # cpu_gate_s over the ~30 s window
        cores = cpu_s / 30.0 if cpu_s >= 0 else None
        live = int(last[9])
        load1 = float(last[4])
        return GateReading(cores, live, load1)
    except (OSError, ValueError, IndexError):
        return GateReading(None, None, None)


class OwnerUnavailable(RuntimeError):
    """The control socket exists but did not serve the probe: the owner is too busy.

    Distinct from a *missing* socket (``None`` from :func:`probe_owner`), which means the
    gate has nothing to measure. This one means the gate measured a non-answering owner.
    """


# errno values whose meaning is "the socket is there, nobody is accepting on it".
_BUSY_ERRNOS = {
    errno.ECONNREFUSED,
    errno.EAGAIN,
    errno.EWOULDBLOCK,
    errno.ETIMEDOUT,
    errno.ECONNRESET,
    errno.EPIPE,
}


def _busy_reason(exc: BaseException) -> Optional[str]:
    """Short phrase when *exc* means "the owner exists but cannot answer", else None.

    ``None`` is the honest "not applicable": no socket at all, or a path/peer the gate is
    not allowed to measure. Everything else that reaches this point happened *after* a
    dial to this home's own socket, so it is evidence about the owner, not about the gate.
    """
    if isinstance(exc, (TimeoutError, OwnerUnavailable)):
        return "timed out"
    if isinstance(exc, (ConnectionRefusedError, BlockingIOError)):
        return "refused" if isinstance(exc, ConnectionRefusedError) else "backlog full (EAGAIN)"
    name = type(exc).__name__
    if name == "GatewayClientError":  # a dial that got nowhere, a silent or broken peer
        return "timed out" if "timed out" in str(exc).lower() else "no valid answer"
    if isinstance(exc, OSError):
        if exc.errno in _BUSY_ERRNOS:
            return "refused" if exc.errno == errno.ECONNREFUSED else f"dial failed ({errno.errorcode.get(exc.errno, exc.errno)})"
        if "timed out" in str(exc).lower():
            return "timed out"
    return None


def probe_owner(timeout: float) -> Optional[float]:
    """Round-trip seconds for one ``identify`` on this home's gateway control socket.

    Returns the measured latency, or None when no probe could be made **at all** — there is
    no control socket, or the pointer/peer fails validation (a dispatcher running outside a
    gateway, a crash-only CLI path). A None is a *not applicable*, never a failure.

    Where the socket exists but does not serve — the dial is refused, the accept backlog is
    full (``EAGAIN``), or the peer accepts and then says nothing — this raises
    :class:`OwnerUnavailable` (or lets the timeout through). That is the starved-owner mode
    the gate exists for: under CPU starvation the owner's event loop stops calling
    ``accept()``, so reading it as "not applicable" would let exactly the spawn that must be
    deferred go ahead.
    """
    from pathlib import Path

    try:
        from hermes_cli.gateway_client import private_control_query
        from hermes_constants import get_hermes_home
    except Exception as exc:  # pragma: no cover — a broken install is not starvation
        raise OwnerUnavailable(f"gateway client unavailable: {type(exc).__name__}") from exc

    try:
        request = b'{"protocol":1,"verb":"identify","id":1}\n'
        started = time.monotonic()
        answer = private_control_query(Path(get_hermes_home()), request, timeout=timeout)
        elapsed = time.monotonic() - started
    except FileNotFoundError:
        return None  # no socket: the gate has nothing to measure
    except OSError as exc:
        if exc.errno in _BUSY_ERRNOS or "timed out" in str(exc).lower():
            raise  # the socket is there and the owner did not serve it
        return None  # ENOENT/ENOTDIR on a stale pointer, permission on the directory
    except Exception as exc:
        name = type(exc).__name__
        if name == "DiscoveryError":
            return None  # a foreign/unsafe socket: not ours to measure, not starvation
        if name == "GatewayClientError":
            raise
        raise
    if not answer or not answer.strip():
        raise OwnerUnavailable("gateway control socket answered nothing")
    return elapsed


def spawn_gate(
    *,
    ceiling: Optional[float] = None,
    probe_timeout: Optional[float] = None,
    sample: Optional[LoadSample] = None,
    probe=None,
    reading: Optional[GateReading] = None,
    memory_pressure: Optional[float] = None,
) -> tuple[bool, Optional[str]]:
    """``(allowed, reason)`` for one spawn attempt on this host.

    ``reason`` is a short, log-friendly string naming the measured value and the limit,
    so a deferred tick explains itself in the journal instead of looking idle. Three
    admission gates decide, all FAILING OPEN when their observable is unavailable:

        ``gateway cpu 5.20 cores > ceiling 4.00 (30-60s loadprobe window)``
        ``live runs 14 > max 12``
        ``memory pressure 92.6 % > ceiling 25.0 (avg60)``

    ``memory_pressure`` is the kernel's memory PSI ``some avg60`` in percent; ``None``
    means "read it from ``/proc/pressure/memory`` now" (an explicit float, including one
    from a test, is used as-is). No PSI file at all is a not-applicable, not a refusal.

    ``load1`` (``spawn_load_ceiling``) is now a REFERENCE safeguard only: an over-ceiling
    load writes a journal warning (and thus reaches the operator morning report) but does
    NOT refuse the spawn — load punishes foreign work (own load tests, /proc polling), while
    the gateway's own CPU and the live-run count are what actually starve it.

    ``allowed=False`` means "defer this tick", never "fail the card": the caller leaves
    the card in ``ready`` and a later tick tries again.

    A probe that raised a *busy* failure (refused dial, full backlog, a peer that accepted
    and said nothing, a client-side timeout) defers the spawn. Only a probe with nothing to
    measure — ``None``, or a failure that means "no socket of ours here" — passes through.
    """
    active_ceiling = configured_load_ceiling() if ceiling is None else ceiling
    active_timeout = configured_probe_timeout() if probe_timeout is None else probe_timeout
    reading = read_gate_reading() if reading is None else reading

    # Test/CI escape hatch. A DISABLED env var rather than a monkeypatched function
    # because test modules that purge ``sys.modules`` re-import this module and would
    # silently lose an attribute patch — leaving every dispatch test at the mercy of
    # the CI runner's live load average. Set by ``tests/conftest.py``; never set in
    # production, where the configured ceiling is the only control.
    if os.environ.get("HERMES_KANBAN_LOAD_GATE_DISABLED", "").strip() not in ("", "0", "false", "False"):
        return True, None

    # REFERENCE load safeguard: warn, never refuse. Foreign load must not defer our own work.
    if active_ceiling is not None and reading is not None and reading.load1 is not None:
        log.warning(
            "kanban dispatch: REFERENCE load %.2f exceeds spawn_load_ceiling %.2f; "
            "admission decided by gateway cpu + live runs, not load (load is not a refusal)",
            reading.load1, active_ceiling,
        )

    # ADMISSION GATE #1: gateway cgroup CPU over the 30-60 s window (its OWN key, not load).
    cpu_ceiling = configured_gateway_cpu_ceiling()
    if cpu_ceiling is not None and reading is not None and reading.gateway_cpu is not None:
        if reading.gateway_cpu > cpu_ceiling:
            return False, (
                f"gateway cpu {reading.gateway_cpu:.2f} cores > ceiling {cpu_ceiling:.2f} "
                f"(30-60s loadprobe window)"
            )

    # ADMISSION GATE #2: live worker runs already present.
    max_live = configured_max_live_runs()
    if max_live is not None and reading is not None and reading.live_runs is not None:
        if reading.live_runs > max_live:
            return False, f"live runs {reading.live_runs} > max {max_live}"

    # ADMISSION GATE #3: memory pressure (PSI ``some avg60``). The 07.12 incident: both gates
    # above passed at 0.7 gateway cores / 5 live runs while the host spent 92.6 % of the last
    # 10 s in page reclaim and the fail-closed spawn hook stopped admitting even `uptime`.
    # CPU and run count cannot see that; sustained memory stall can, and a new worker's own
    # resident set makes it worse. A missing PSI file (or an explicit None from a caller that
    # measured one) imposes nothing.
    mem_ceiling = configured_memory_pressure_ceiling()
    mem_value = read_memory_pressure() if memory_pressure is None else memory_pressure
    if mem_ceiling is not None and mem_value is not None and mem_value > mem_ceiling:
        return False, f"memory pressure {mem_value:.1f} % > ceiling {mem_ceiling:.1f} (avg60)"

    if active_timeout is not None:
        probe_fn = probe if probe is not None else probe_owner
        # Report whichever load measurement is actually in hand: the fresh loadprobe reading,
        # else the sampled /proc/loadavg of this tick (tests and probe-less callers pass one).
        if reading is not None and reading.load1 is not None:
            load_text = f"load {reading.load1:.2f}"
        elif sample is not None and sample.load1 is not None:
            load_text = f"load {sample.load1:.2f}"
        else:
            load_text = "load unknown"
        try:
            probe_fn(active_timeout)
        except Exception as exc:
            busy = _busy_reason(exc)
            if busy is None:  # genuinely unmeasurable, not evidence of starvation
                log.debug("kanban dispatch: owner probe unusable, ignoring", exc_info=True)
            elif busy == "timed out":
                return False, f"owner probe timed out after {active_timeout:.2f} s ({load_text})"
            else:
                return False, f"owner probe {busy} after {active_timeout:.2f} s ({load_text})"

    return True, None


__all__ = [
    "DEFAULT_GATEWAY_CPU_CEILING",
    "DEFAULT_MAX_LIVE_RUNS",
    "DEFAULT_SPAWN_LOAD_CEILING",
    "DEFAULT_SPAWN_MEMORY_PRESSURE_CEILING",
    "DEFAULT_SPAWN_PROBE_TIMEOUT_S",
    "GateReading",
    "LoadSample",
    "OwnerUnavailable",
    "configured_gateway_cpu_ceiling",
    "configured_load_ceiling",
    "configured_max_live_runs",
    "configured_memory_pressure_ceiling",
    "configured_probe_timeout",
    "cpu_count",
    "probe_owner",
    "read_gate_reading",
    "read_load1",
    "read_memory_pressure",
    "sample_load",
    "spawn_gate",
]
