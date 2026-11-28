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

Both checks fail OPEN by design: a host where ``/proc/loadavg`` is unreadable (macOS,
Windows) or where the dispatcher runs outside a gateway imposes no new restriction — the
gate must never be the reason a healthy board stops dispensing work.
"""

from __future__ import annotations

import logging
import os
import time
from typing import NamedTuple, Optional

log = logging.getLogger(__name__)

# Defaults are deliberately conservative so the behaviour changes on the FIRST tick:
#   * 0.80 of the core count — the host keeps headroom for the owner and for the
#     interactive work a human is waiting on, instead of running at N×cores.
#   * 1.5 s for one round-trip on the owner's control socket; the measured healthy
#     answer on this host is ~1.5 ms, so this is three orders of magnitude of slack and
#     only trips on a genuinely wedged event loop.
DEFAULT_SPAWN_LOAD_CEILING = 0.80
DEFAULT_SPAWN_PROBE_TIMEOUT_S = 1.5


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


def probe_owner(timeout: float) -> Optional[float]:
    """Round-trip seconds for one ``identify`` on this home's gateway control socket.

    Returns the measured latency, or None when no probe could be made at all (no control
    socket — a dispatcher running outside a gateway, a crash-only CLI path). A None is a
    *not applicable*, never a failure: only a probe that TIMED OUT or was refused counts
    against the spawn.
    """
    from pathlib import Path

    try:
        from hermes_cli.gateway_client import private_control_query
        from hermes_constants import get_hermes_home

        request = b'{"protocol":1,"verb":"identify","id":1}\n'
        started = time.monotonic()
        answer = private_control_query(Path(get_hermes_home()), request, timeout=timeout)
        elapsed = time.monotonic() - started
    except FileNotFoundError:
        return None
    except OSError as exc:
        if isinstance(exc, (TimeoutError,)) or "timed out" in str(exc).lower():
            raise
        # No socket, a refused dial, a stale pointer: nothing to measure.
        return None
    except Exception as exc:  # discovery failures name missing/unsafe sockets
        name = type(exc).__name__
        if name in {"DiscoveryError", "GatewayClientError"}:
            return None
        raise
    if not answer or not answer.strip():
        raise TimeoutError("gateway control socket answered nothing")
    return elapsed


def spawn_gate(
    *,
    ceiling: Optional[float] = None,
    probe_timeout: Optional[float] = None,
    sample: Optional[LoadSample] = None,
    probe=None,
) -> tuple[bool, Optional[str]]:
    """``(allowed, reason)`` for one spawn attempt on this host.

    ``reason`` is a short, log-friendly string naming the measured value and the limit,
    so a deferred tick explains itself in the journal instead of looking idle:

        ``load 12.40 > ceiling 6.40 (8 cores x 0.80)``
        ``owner probe timed out after 1.50 s (load 3.10)``

    ``allowed=False`` means "defer this tick", never "fail the card": the caller leaves
    the card in ``ready`` and a later tick tries again.
    """
    active_ceiling = configured_load_ceiling() if ceiling is None else ceiling
    active_timeout = configured_probe_timeout() if probe_timeout is None else probe_timeout
    reading = sample_load() if sample is None else sample

    # Test/CI escape hatch. A DISABLED env var rather than a monkeypatched function
    # because test modules that purge ``sys.modules`` re-import this module and would
    # silently lose an attribute patch — leaving every dispatch test at the mercy of
    # the CI runner's live load average. Set by ``tests/conftest.py``; never set in
    # production, where the configured ceiling is the only control.
    if os.environ.get("HERMES_KANBAN_LOAD_GATE_DISABLED", "").strip() not in ("", "0", "false", "False"):
        return True, None

    if active_ceiling is not None and reading is not None:
        limit = reading.cores * active_ceiling
        if reading.load1 > limit:
            return False, (
                f"load {reading.load1:.2f} > ceiling {limit:.2f} "
                f"({reading.cores} cores x {active_ceiling:.2f})"
            )

    if active_timeout is not None:
        probe_fn = probe if probe is not None else probe_owner
        try:
            probe_fn(active_timeout)
        except TimeoutError:
            load_text = f"load {reading.load1:.2f}" if reading is not None else "load unknown"
            return False, f"owner probe timed out after {active_timeout:.2f} s ({load_text})"
        except Exception:  # an unmeasurable probe is not evidence of starvation
            log.debug("kanban dispatch: owner probe unusable, ignoring", exc_info=True)

    return True, None


def describe_gate(sample: Optional[LoadSample] = None) -> str:
    """One-line operator view of the gate's current verdict (``hermes kanban`` diagnostics)."""
    reading = sample_load() if sample is None else sample
    ceiling = configured_load_ceiling()
    timeout = configured_probe_timeout()
    parts = []
    if reading is not None and ceiling is not None:
        parts.append(
            f"load {reading.load1:.2f} / ceiling {reading.cores * ceiling:.2f} "
            f"({reading.cores} cores x {ceiling:.2f})"
        )
    elif ceiling is None:
        parts.append("load gate disabled")
    else:
        parts.append("load unknown")
    parts.append("owner probe disabled" if timeout is None else f"owner probe {timeout:.2f} s")
    return "; ".join(parts)


__all__ = [
    "DEFAULT_SPAWN_LOAD_CEILING",
    "DEFAULT_SPAWN_PROBE_TIMEOUT_S",
    "LoadSample",
    "configured_load_ceiling",
    "configured_probe_timeout",
    "cpu_count",
    "describe_gate",
    "probe_owner",
    "read_load1",
    "sample_load",
    "spawn_gate",
]
