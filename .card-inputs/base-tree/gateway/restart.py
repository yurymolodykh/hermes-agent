"""Shared gateway restart constants and supervisor detection helpers."""

import contextlib
import logging
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Iterator
from dataclasses import dataclass
from typing import Optional

from hermes_cli.config import DEFAULT_CONFIG

logger = logging.getLogger(__name__)

# EX_TEMPFAIL (sysexits.h): ask the service manager to restart after a graceful drain/reload.
GATEWAY_SERVICE_RESTART_EXIT_CODE = 75
# EX_CONFIG (sysexits.h): fatal configuration error (token collision, no platforms);
# the s6 finish script maps it to exit 125 so the supervisor stops restarting.
# See #51228.
GATEWAY_FATAL_CONFIG_EXIT_CODE = 78


def map_fatal_config_exit_for_launchd(returncode: int) -> int:
    """Translate gateway EX_CONFIG so launchd can park the job.

    systemd uses ``RestartPreventExitStatus=78``; s6 maps 78→125. launchd cannot
    gate on a specific status, and unconditional ``KeepAlive=true`` respawns 78
    forever (#89477). The generated plist uses ``KeepAlive.SuccessfulExit=false``;
    mapping 78→0 is a deliberate stop. Exit 75 (please restart) and other
    failures pass through so KeepAlive still relaunches them. Negative ``wait()``
    codes (signals) are left to the caller.
    """
    if returncode == GATEWAY_FATAL_CONFIG_EXIT_CODE:
        return 0
    return returncode

# Set by ``hermes gateway run --external-supervisor``. Unlike systemd's INVOCATION_ID
# and launchd's XPC_SERVICE_NAME, this survives wrappers that replace the child
# environment (e.g. ``sudo env -i``).
EXTERNAL_GATEWAY_SUPERVISOR_ENV = "HERMES_GATEWAY_EXTERNAL_SUPERVISOR"

# Forwarded by the stderr-timestamp launchd wrapper (hermes_cli/stderr_timestamp.py) to the gateway
# grandchild, which sees ``XPC_SERVICE_NAME=0``. Read only via :func:`launchd_job_label`.
LAUNCHD_LABEL_ENV = "HERMES_LAUNCHD_LABEL"

DEFAULT_GATEWAY_RESTART_DRAIN_TIMEOUT = float(DEFAULT_CONFIG["agent"]["restart_drain_timeout"])
DEFAULT_GATEWAY_SIGNAL_INTERRUPT_GRACE_TIMEOUT = float(DEFAULT_CONFIG["gateway"]["signal_interrupt_grace_timeout"])
DEFAULT_GATEWAY_POST_INTERRUPT_GRACE_TIMEOUT = 5.0

# In-band restart waits for active turns to finish *before* ``stop()`` begins; distinct from
# ``restart_drain_timeout``, the force-interrupt budget once ``stop()`` runs (short under TimeoutStopSec).
DEFAULT_GATEWAY_RESTART_AFTER_TURN_TIMEOUT = float(DEFAULT_CONFIG["agent"]["restart_after_turn_timeout"])

# Pre-drain restart gate fuse (``kanban.restart_gate_timeout``): both the gate and the supervisors stop
# envelope are sized from this one default, so they cannot drift apart.
DEFAULT_GATEWAY_RESTART_GATE_TIMEOUT = float(DEFAULT_CONFIG["kanban"]["restart_gate_timeout"])

# Floor under the ``stop()`` drain for cron jobs and api_server (/v1) runs. ``restart_drain_timeout``
# defaults to 0 because interrupting a *chat* turn is cheap and recoverable (user told, session
# resume_pending); an interrupted *cron* run is a permanent failure in jobs.json and an interrupted
# /v1 run fails its waiting caller — a 0s drain silently destroys work.
DEFAULT_GATEWAY_CRON_DRAIN_TIMEOUT = float(DEFAULT_CONFIG["agent"]["cron_drain_timeout"])
# Watchdog leash held back for post-drain work (interrupt agents, kill subprocesses, mark jobs,
# disconnect adapters). Waiting for cron past that trades a job killed *and recorded* for one
# SIGKILLed mid-write and wedged at ``last_status=running`` forever.
CRON_DRAIN_CLEANUP_RESERVE_S = 10.0
# systemd TimeoutStopSec headroom after the stop-path drain budget, and the floor when that
# budget is still the default immediate (0s) chat drain. Keep in lockstep with generate_systemd_unit().
# See #94759.
SYSTEMD_STOP_HEADROOM_S = 30.0
SYSTEMD_TIMEOUT_STOP_SEC_FLOOR = 60.0

# launchd is the one supervisor whose stop budget the gateway cannot size:
# ``ExitTimeOut`` lives in the plist, and the per-user (gui) domain CLAMPS
# it — measured on macOS 26.6.1: plist 215 -> live 60, 90 -> 60, 60 -> 60,
# 30 -> 30. The gateway can only *read* the live value (``launchctl print
# gui/<uid>/<label>`` -> ``exit timeout = N``) and fit its SIGTERM-driven
# stop inside it. Draining past it is not "a longer drain" — launchd
# SIGKILLs at N seconds, mid-SQLite-write on a busy restart, which is the
# unclean-exit half of the state.db corruption class.
LAUNCHD_GUI_EXIT_TIMEOUT_CLAMP_S = 60
LAUNCHD_STOP_CLEANUP_RESERVE_S = 10.0
# How far before launchd's SIGKILL the thread watchdog must fire so its
# faulthandler dump + os._exit actually land (the dump is sub-second; the
# margin covers a slow disk).
LAUNCHD_WATCHDOG_DUMP_MARGIN_S = 2.0

_LAUNCHD_EXIT_TIMEOUT_RE = re.compile(r"^\s*exit timeout\s*=\s*(\d+)\s*$", re.MULTILINE)


def parse_launchd_exit_timeout(print_output: object) -> float | None:
    """Extract ``exit timeout = N`` from ``launchctl print`` output."""
    match = _LAUNCHD_EXIT_TIMEOUT_RE.search(str(print_output or ""))
    if match is None:
        return None
    return float(match.group(1))


def launchd_job_label(environ: Mapping[str, str] | None = None) -> str | None:
    """The ``ai.hermes.*`` launchd job label in *environ*, or ``None`` (no darwin gate).

    launchd stamps ``XPC_SERVICE_NAME`` only on the job process it spawns. The generated plist
    runs the stderr-timestamp wrapper there, so the gateway grandchild reads ``XPC_SERVICE_NAME=0``
    and finds its label only in the wrapper's re-export, ``HERMES_LAUNCHD_LABEL``. Both go through
    the same ``ai.hermes`` predicate: app-coalition labels (``application.<bundle>…``, exported
    into IDE integrated terminals) are not our job. ONE seam for every reader of launchd identity
    (drain cap, restart route, control-socket supervisor declaration).
    """
    env = os.environ if environ is None else environ
    for var in ("XPC_SERVICE_NAME", LAUNCHD_LABEL_ENV):
        label = str(env.get(var, "") or "").strip()
        if label.startswith("ai.hermes"):
            return label
    return None


def launchd_service_label(environ: Mapping[str, str] | None = None, *, platform: str = sys.platform) -> str | None:
    """Return this process's ``ai.hermes.*`` launchd job label, or ``None`` off darwin.

    ``launchctl print`` reports ``exit timeout = 1`` for app-coalition labels — treating those as
    a budget would cap the drain to 0 for a gateway Ctrl+C'd in an IDE terminal, hence the
    predicate in :func:`launchd_job_label`. ``platform`` is data so the mapping logic is testable
    on any host.
    """
    if platform != "darwin":
        return None
    return launchd_job_label(environ)


def read_launchd_exit_timeout_s(
    label: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    uid: int | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    platform: str = sys.platform,
) -> float | None:
    """Live ``ExitTimeOut`` (seconds) launchd enforces for this gateway's job.

    Returns ``None`` — meaning "no launchd budget applies" — when the process
    is not launchd-owned (non-darwin, or no ``ai.hermes`` job label — see :func:`launchd_job_label`), ``launchctl`` is missing
    or fails, or the print output carries no ``exit timeout`` line. Callers
    must treat ``None`` as fail-open: the configured drain stands unchanged.
    """
    label = label or launchd_service_label(environ, platform=platform)
    if not label:
        return None
    if uid is None:
        getuid = getattr(os, "getuid", None)  # absent on Windows; label is None there anyway
        if getuid is None:
            return None
        uid = getuid()
    domain = "system" if uid == 0 else f"gui/{uid}"
    try:
        proc = run(
            ["launchctl", "print", f"{domain}/{label}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    return parse_launchd_exit_timeout(proc.stdout)


def resolve_launchd_capped_drain(
    drain_timeout: float,
    launchd_exit_timeout_s: float | None,
    *,
    cleanup_reserve_s: float = LAUNCHD_STOP_CLEANUP_RESERVE_S,
) -> float:
    """Clamp a SIGTERM-driven stop drain to what launchd will actually allow.

    ``launchd_exit_timeout_s`` is the live ``exit timeout`` for this job (see
    :func:`read_launchd_exit_timeout_s`); ``None`` means no launchd budget
    applies and the configured drain is returned untouched. Otherwise the
    drain may use at most ``exit_timeout - cleanup_reserve_s`` so the
    post-drain teardown (interrupt agents, disconnect adapters, checkpoint
    and close SQLite) still completes before launchd escalates to SIGKILL.
    Never *extends* the drain — an operator who configured a short one
    keeps it.
    """

    drain = _seconds(drain_timeout)
    budget = _seconds(launchd_exit_timeout_s)  # None / non-numeric → 0.0 → no budget applies
    if budget <= 0.0:
        return drain
    return min(drain, max(budget - _seconds(cleanup_reserve_s), 0.0))


def effective_stop_drain_timeout(runner: object) -> float:
    """Drain budget for the stop in progress on ``runner``.

    Signal-driven stops under launchd are timed by launchd's live
    ``ExitTimeOut`` (``runner._launchd_exit_timeout_s``, set at boot);
    everything else — in-band SIGUSR1 restart after the turn, ``--replace``
    takeover, tests — keeps the configured drain. Duck-typed and
    getattr-guarded on purpose: shutdown-path tests drive ``_stop_impl``
    from bare doubles that are not ``GatewayRunner`` instances.
    """
    drain = getattr(runner, "_restart_drain_timeout", DEFAULT_GATEWAY_RESTART_DRAIN_TIMEOUT)
    if not getattr(runner, "_stop_requested_by_signal", False):
        return drain
    return resolve_launchd_capped_drain(drain, getattr(runner, "_launchd_exit_timeout_s", None))


def effective_stop_watchdog_delay(runner: object, watchdog_delay: float) -> float:
    """Thread-watchdog leash for the stop in progress on ``runner``.

    ``watchdog_delay`` is the supervisor-agnostic leash (effective drain +
    grace). Under launchd a signal-driven stop is SIGKILLed at the live
    ``ExitTimeOut`` — with a 60s budget the default leash (50 + 60 = 110s)
    can never fire, so the forensic stack dump and ``os._exit`` the watchdog
    exists for are lost. Clamp the leash to ``ExitTimeOut -
    LAUNCHD_WATCHDOG_DUMP_MARGIN_S`` so the dump lands before SIGKILL. Same
    duck-typing / fail-open rules as :func:`effective_stop_drain_timeout`.
    """
    leash = _seconds(watchdog_delay)
    if not getattr(runner, "_stop_requested_by_signal", False):
        return leash
    return resolve_launchd_capped_drain(
        leash, getattr(runner, "_launchd_exit_timeout_s", None), cleanup_reserve_s=LAUNCHD_WATCHDOG_DUMP_MARGIN_S,
    )


_TRUTHY = {"1", "true", "yes", "on"}


def is_global_startup_conflict(error_code: str | None) -> bool:
    """True when an adapter's fatal error is a single-writer ownership conflict.

    Adapters emit ``{scope}_lock`` with ``retryable=True`` so a *mid-run* reconnect can
    recover; at startup a live foreign holder is a configuration conflict (two gateways
    cannot poll one token), not a transient blip.  Matches by error CODE only, never text.

    ``BasePlatformAdapter._acquire_platform_lock`` emits ``{scope}_lock`` with ``retryable=True`` on
    purpose: a *mid-run* reconnect must be able to recover once the live holder exits or a stale record is
    cleared (#54167). This matches by error CODE only (the ``{scope}_lock`` / ``lock_conflict`` families
    every adapter emits for scoped-lock and identity conflicts), never by message text.
    """
    code = (error_code or "").strip().lower()
    return bool(code) and (code == "lock_conflict" or code.endswith("_lock"))


def is_gateway_supervisor_process(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether this gateway process is owned by a supervisor that RESTARTS it.

    Selects the exit-75 restart route, so only markers of a manager with a restart policy count:
    systemd ``INVOCATION_ID``, launchd ``XPC_SERVICE_NAME`` (or the wrapper-forwarded
    ``HERMES_LAUNCHD_LABEL`` the grandchild sees), the s6 sentinel, or the explicit
    ``--external-supervisor`` opt-in. The generalized ``HERMES_SUPERVISED_CHILD`` launcher marker is
    deliberately NOT read here: the Windows Scheduled-Task launcher sets it without a restart policy
    (#113670), and routing its ``/restart`` through exit 75 would leave the gateway dead.
    """
    env = os.environ if environ is None else environ
    xpc_service = env.get("XPC_SERVICE_NAME", "")
    return bool(env.get("INVOCATION_ID") or env.get("HERMES_S6_SUPERVISED_CHILD") or (xpc_service and xpc_service != "0")
                or launchd_job_label(env)
                or str(env.get(EXTERNAL_GATEWAY_SUPERVISOR_ENV, "")).strip().lower() in _TRUTHY)


def is_supervised_gateway_launch(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether this gateway was launched by a generated service/launcher rather than a shell.

    Superset of :func:`is_gateway_supervisor_process` that also honours ``HERMES_SUPERVISED_CHILD``,
    the marker every generated launcher exports (systemd unit, launchd plist, s6 run script, Windows
    Scheduled Task — see ``hermes_cli.main._apply_profile_override``). This is the identity the
    self-targeting guards key on: a kill or lifecycle command issued from inside such a gateway takes
    down the process hosting the caller with nobody at a terminal to bring it back (#113667).
    """
    env = os.environ if environ is None else environ
    if env.get("HERMES_SUPERVISED_CHILD"):
        return True
    return is_gateway_supervisor_process(environ)


def is_container_restart_context() -> bool:
    """In a container (Docker/Podman) the detached setsid restart path dies with the cgroup,
    so exit-75 service restart is the only viable path.  Own function so tests can mock it."""
    return os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")


def _seconds(value: object, fallback: float = 0.0) -> float:
    """Non-negative float, or ``fallback`` on non-numeric input."""
    try:
        return max(float(value), 0.0)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback


def _parse_timeout_keeping_zero(raw: object, default: float, *, finite: bool = False) -> float:
    """Parse a timeout where ``0`` is a deliberate disable (must NOT fall through
    to ``default``), unlike None / blank / non-numeric (/ non-finite) input."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return default if finite and not math.isfinite(value) else max(0.0, value)


def parse_restart_drain_timeout(raw: object) -> float:
    """Parse a configured drain timeout; falsy (incl. ``0``) falls back to the shared default."""
    return _parse_timeout_keeping_zero(raw or None, DEFAULT_GATEWAY_RESTART_DRAIN_TIMEOUT)


def parse_restart_after_turn_timeout(raw: object) -> float:
    """Parse the after-turn wait cap for in-band restart (``0`` = legacy immediate drain)."""
    return _parse_timeout_keeping_zero(raw, DEFAULT_GATEWAY_RESTART_AFTER_TURN_TIMEOUT)


def parse_cron_drain_timeout(raw: object) -> float:
    """Parse the cron/api_server drain floor (``0`` = opt out; both interrupted on the chat budget).

    ``0`` is a deliberate opt-out — cron and api_server (/v1) work is then interrupted on the same budget as chat work, the
    pre-#82161 behaviour — and must not fall through to the default, unlike empty/missing input.
    """
    return _parse_timeout_keeping_zero(raw, DEFAULT_GATEWAY_CRON_DRAIN_TIMEOUT)


def parse_signal_interrupt_grace_timeout(raw: object) -> float:
    """Parse the unexpected-signal post-interrupt grace timeout."""
    return _parse_timeout_keeping_zero(raw, DEFAULT_GATEWAY_SIGNAL_INTERRUPT_GRACE_TIMEOUT, finite=True)


def resolve_cron_drain_budget(
    drain_timeout: float, cron_drain_timeout: float, *, watchdog_delay: float, elapsed: float = 0.0,
    cleanup_reserve_s: float = CRON_DRAIN_CLEANUP_RESERVE_S,
) -> float:
    """Seconds the stop drain may wait on in-flight cron and api_server (/v1) work.

    Clamped to what this process can honour: the watchdog hard-exits at ``watchdog_delay``,
    so waiting past that leash minus ``cleanup_reserve_s`` swaps a cleanly-interrupted job
    for a SIGKILL that leaves it wedged.  Never less than ``drain_timeout`` (only extends).
    """
    drain = _seconds(drain_timeout)
    floor = _seconds(cron_drain_timeout)
    if floor <= 0.0:
        return drain
    ceiling = _seconds(watchdog_delay) - _seconds(elapsed) - _seconds(cleanup_reserve_s, CRON_DRAIN_CLEANUP_RESERVE_S)
    return max(drain, min(floor, ceiling))


def resolve_systemd_timeout_stop_sec(
    drain_timeout: float, cron_drain_timeout: float = DEFAULT_GATEWAY_CRON_DRAIN_TIMEOUT, *,
    cleanup_reserve_s: float = CRON_DRAIN_CLEANUP_RESERVE_S, headroom_s: float = SYSTEMD_STOP_HEADROOM_S,
    floor_s: float = SYSTEMD_TIMEOUT_STOP_SEC_FLOOR, restart_gate_timeout: float = 0.0,
    watchdog_grace_s: float = 60.0,
) -> int:
    """Seconds systemd ``TimeoutStopSec`` must cover every phase the stop path can spend before exit.

    The stop path is: restart gate (wait for live cards/turns) -> drain (chat turns, then the cron /
    api_server floor + cleanup reserve) -> teardown. Sizing from the drain alone let systemd SIGKILL
    an in-budget stop, first when the cron floor arrived (#94759), and again once the restart gate
    started waiting before the drain: a gate firing under the old envelope spent its whole budget and
    then had the drain killed behind it. ``watchdog_grace_s`` is the thread watchdog's own grace on
    top of the drain — the leash must also land inside the envelope, or the watchdog's faulthandler
    dump and ``os._exit`` never fire. 0 for a timeout keeps it a deliberate opt-out.

    ``restart_drain_timeout`` is only the chat-turn interrupt budget (default 0).
    """
    drain = _seconds(drain_timeout)
    cron = _seconds(cron_drain_timeout)
    cron_budget = (cron + _seconds(cleanup_reserve_s)) if cron > 0.0 else 0.0
    gate = _seconds(restart_gate_timeout)
    grace = _seconds(watchdog_grace_s) if gate > 0.0 else 0.0
    stop_budget = gate + max(drain, cron_budget) + grace + _seconds(headroom_s)
    return int(max(_seconds(floor_s), stop_budget))


def resolve_restart_exit_wait_budget(
    drain_timeout: float, after_turn_timeout: float, cron_drain_timeout: float, *, headroom: float = 15.0,
) -> float:
    """Seconds a CLI waits for the gateway PID to exit after SIGUSR1: the in-band after-turn
    deferral, then the longest supervisor stop envelope — the one systemd's ``TimeoutStopSec`` is
    sized from (cron drain + cleanup reserve, supervisor headroom, floor; #94759) — then
    observer ``headroom``.

    A non-finite drain means "wait indefinitely", not a crash in the integer envelope.
    """
    if not all(math.isfinite(_seconds(value)) for value in (drain_timeout, cron_drain_timeout)):
        return math.inf
    return _seconds(after_turn_timeout) + resolve_systemd_timeout_stop_sec(drain_timeout, cron_drain_timeout) + _seconds(headroom)


# ─── Restart gate: dispatch pause shared by the shutdown path and the dispatcher ───
#
# The gateway's shutdown path (``gateway/run_shutdown.py::_stop_impl``) pauses NEW
# kanban dispatch before it drains, so ``running`` can actually fall instead of
# being refilled while the drain counts down. The pause is ONE process-wide state
# published to disk, not a second flag:
#
#   * the writer is the shutdown path (:func:`engage_restart_gate` /
#     :func:`disengage_restart_gate`), so the CLI and any other process can see it;
#   * the reader is the dispatcher's EXISTING pause predicate
#     (``gateway.kanban_watchers_common._kanban_dispatch_allowed``), which already
#     gates every auto-decompose / claim / promotion tick — this only adds a reason,
#     it does not add a check site.
#
# The marker carries the writer's pid and the instantiation epoch so a marker left
# behind by a killed gateway can never wedge dispatch forever: a dead pid or another
# machine instantiation reads as not paused. A live gateway that is merely slow to
# stop keeps the pause until it clears the marker itself.
RESTART_GATE_FILENAME = ".restart_gate.json"
#: A gate longer than its own ceiling plus this margin is an orphan, not a wait.
RESTART_GATE_MAX_AGE_S = 6 * 3600.0


def restart_gate_path(home=None):
    """Path of the restart-gate marker (``$HERMES_HOME/.restart_gate.json``)."""
    from pathlib import Path

    from hermes_constants import get_process_hermes_home

    base = Path(home) if home else get_process_hermes_home()
    return base / RESTART_GATE_FILENAME


def engage_restart_gate(*, reason: str = "restart", home=None) -> None:
    """Publish the dispatch pause for this restart. Best-effort: never raises.

    A restart must never be blocked by its own bookkeeping, so a write failure costs
    the pause (dispatch keeps running) rather than the restart.
    """
    import json
    import time as _time

    try:
        from gateway.drain_control import current_instantiation_epoch

        epoch = current_instantiation_epoch()
    except Exception:  # health: allow BLE001 -- an epoch probe must not break the gate
        epoch = ""
    payload = {
        "active": True,
        "reason": reason,
        "pid": os.getpid(),
        "started_at": _time.time(),
        "epoch": epoch,
    }
    try:
        path = restart_gate_path(home)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=None), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # health: allow BLE001 -- best-effort marker, see docstring
        logger.debug("restart gate: could not publish the dispatch pause", exc_info=True)


def disengage_restart_gate(*, home=None) -> bool:
    """Withdraw the pause (idempotent). Returns True when a marker was removed."""
    try:
        restart_gate_path(home).unlink()
        return True
    except OSError:
        return False


def read_restart_gate(*, home=None):
    """The marker body when it is ACTIVE and live, else ``None``. Never raises.

    Staleness (any one suffices) drops the pause: the writer pid is gone, the marker
    belongs to another machine instantiation (the durable home survived a container
    restart), or it is older than :data:`RESTART_GATE_MAX_AGE_S`. An unparseable
    marker is ambiguous — it reads as stale so a corrupt file cannot stop dispatch
    forever; the writer rewrites it on the next restart.
    """
    import json
    import time as _time

    path = restart_gate_path(home)
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    try:
        body = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict) or not body.get("active"):
        return None
    try:
        from gateway.drain_control import current_instantiation_epoch
        from gateway.status import _pid_exists

        current_epoch = current_instantiation_epoch()
        marker_epoch = body.get("epoch") or ""
        if current_epoch and marker_epoch and marker_epoch != current_epoch:
            return None
        pid = body.get("pid")
        if isinstance(pid, int) and not _pid_exists(pid):
            return None
        started = body.get("started_at")
        if isinstance(started, (int, float)) and (_time.time() - float(started)) > RESTART_GATE_MAX_AGE_S:
            return None
    except Exception:  # health: allow BLE001 -- a probe failure keeps the pause (fail safe for drain)
        return body
    return body


def restart_gate_paused(*, home=None) -> bool:
    """True while a live restart gate pauses NEW kanban dispatch."""
    return read_restart_gate(home=home) is not None


# ─── Restart gate settings ───

#: ``restart_gate_poll_interval`` may not exceed this: the gate re-reads the running count
#: while the service manager is counting down ``TimeoutStopSec``, so a slow poll spends the
#: stop budget on supervision instead of teardown.
RESTART_GATE_MAX_POLL_INTERVAL_S = 5.0

#: Hard cap on the PLANNED-stop card ceiling (``kanban.restart_gate_timeout_planned``). The owner
#: window for a sanctioned code activation is minutes, not hours: past this the wait itself becomes
#: the incident (workers burn their owner-silence budget, systemd's patience, the operator's time).
RESTART_GATE_PLANNED_MAX_S = 1800.0


@dataclass(frozen=True)
class RestartGateSettings:
    """Resolved ``kanban.restart_gate_*`` values for one gate run.

    Two budgets, because they protect two different things:

    * ``timeout_s`` (card budget) — how long the gate waits for the ``running`` *cards* to fall.
      Cards are long-lived work whose interruption is a lost run, so the operator wants the gate to
      wait them out; the ceiling is the fuse, not a target.
    * ``turn_timeout_s`` (turn budget) — how long the gate waits for live chat/managed *turns*.
      A turn answers the user in the same message loop the restart is competing with; holding the
      stop for the full card ceiling to let a chat reply finish turns every interactive restart into
      a 10-minute stall. 90s covers a normal reply and then the drain proceeds.

    Both are counted in the SAME open condition (``cards + turns <= max_running``); they only bound
    how long each half may keep the gate closed. See ``gateway.run_shutdown_kanban_gate``.
    """

    max_running: int
    timeout_s: float
    poll_interval_s: float
    #: ``None`` = "no separate turn budget was resolved" → the gate falls back to ``timeout_s``,
    #: i.e. the pre-split behaviour. ``0.0`` is an explicit "the turn half never waits".
    turn_timeout_s: float | None = None
    #: Card ceiling for a PLANNED, owner-sanctioned stop (code activation / in-band restart).
    #: Always ``>= timeout_s`` (a planned stop never waits less than an emergency one) and capped
    #: at ``RESTART_GATE_PLANNED_MAX_S``; the gate's own leashes clamp it further and log.
    planned_timeout_s: float = 1500.0

    @property
    def effective_turn_timeout_s(self) -> float:
        """The turn half's ceiling: its own budget when resolved, else the card ceiling."""
        return self.timeout_s if self.turn_timeout_s is None else min(self.turn_timeout_s, self.timeout_s)

    @property
    def wait_forever(self) -> bool:
        return False


def restart_gate_settings(cfg=None) -> RestartGateSettings:
    """Read ``kanban.restart_gate_*`` with the documented defaults and their clamps.

    ``max_running`` is floored at 0 (0 = wait for a fully idle board: the gate stops as soon
    as nothing runs). ``timeout_s`` keeps ``0`` as a deliberate disable, matching
    :func:`parse_restart_after_turn_timeout`. ``poll_interval_s`` is clamped into
    ``(0, RESTART_GATE_MAX_POLL_INTERVAL_S]`` — a 0/negative/absent value would otherwise spin
    the gate, and anything above 5s overshoots the ceiling by up to one interval.
    """
    if cfg is None:
        try:
            from hermes_cli.config import load_config_readonly

            cfg = load_config_readonly()
        except Exception:  # health: allow BLE001 -- defaults are a valid gate
            cfg = {}
    node = cfg.get("kanban") if isinstance(cfg, dict) else None
    node = node if isinstance(node, dict) else {}

    def _int(raw: object, default: int) -> int:
        try:
            return max(int(raw), 0)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default

    max_running = _int(node.get("restart_gate_max_running"), int(DEFAULT_CONFIG["kanban"]["restart_gate_max_running"]))
    timeout_s = _parse_timeout_keeping_zero(
        node.get("restart_gate_timeout"), float(DEFAULT_CONFIG["kanban"]["restart_gate_timeout"]), finite=True,
    )
    raw_poll = _parse_timeout_keeping_zero(
        node.get("restart_gate_poll_interval"), float(DEFAULT_CONFIG["kanban"]["restart_gate_poll_interval"]),
        finite=True,
    )
    poll_interval_s = raw_poll if raw_poll > 0 else 1.0
    poll_interval_s = min(poll_interval_s, RESTART_GATE_MAX_POLL_INTERVAL_S)
    default_turn_s = float(DEFAULT_CONFIG["kanban"]["restart_gate_turn_timeout"])
    turn_timeout_s = min(
        _parse_timeout_keeping_zero(
            node.get("restart_gate_turn_timeout"), default_turn_s, finite=True,
        ), timeout_s,
    )
    # Planned (owner-sanctioned) card ceiling: never below the emergency ceiling, capped at the
    # hard 1800s so a misconfigured value cannot hold the gateway open past the operator's window.
    # ``timeout_s == 0`` is the documented gate disable — the planned half honors it.
    default_planned_s = float(DEFAULT_CONFIG["kanban"]["restart_gate_timeout_planned"])
    planned_raw = _parse_timeout_keeping_zero(
        node.get("restart_gate_timeout_planned"), default_planned_s, finite=True,
    )
    planned_timeout_s = 0.0 if timeout_s <= 0 else min(max(planned_raw, timeout_s), RESTART_GATE_PLANNED_MAX_S)
    return RestartGateSettings(
        max_running=max_running, timeout_s=timeout_s, poll_interval_s=poll_interval_s,
        turn_timeout_s=turn_timeout_s, planned_timeout_s=planned_timeout_s,
    )


# ─── Host obligation coverage ───

@dataclass(frozen=True)
class ObligationCoverage:
    """Whether a restart onto ``serviced_sha`` discharges the armed host obligation.

    ``satisfied`` drives the gate; ``expected_sha``/``serviced_sha``/``detail`` are the
    report the gate refuses with, so the operator learns WHICH sha is owed instead of
    reading an endless "gateway restarted, but not on that code" warning. The record is
    only ever READ here — the update procedure clears it, never the gate.
    """

    satisfied: bool
    expected_sha: str = ""
    serviced_sha: str = ""
    detail: str = ""


def _git_is_ancestor(ancestor: str, descendant: str, repo=None) -> Optional[bool]:
    """``True``/``False`` when git can decide ancestry, ``None`` when it cannot.

    Two different questions hide here: "is ``descendant`` on top of ``ancestor``" is what the
    obligation means, but a shallow clone, a missing object or a bare checkout can make git
    unable to answer. ``None`` (not ``False``) keeps an unknowable host from being refused.
    """
    root = repo
    if root is None:
        try:
            from hermes_cli.code_skew_gate import _repo_dir

            root = _repo_dir()
        except Exception:  # health: allow BLE001 -- unknowable ancestry is None, not a refusal
            root = None
    if root is None:
        return None
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor", ancestor, descendant],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode == 0:
        return True
    if res.returncode == 1:
        return False
    return None


def obligation_coverage(serviced_sha: Optional[str] = None, *, repo=None) -> ObligationCoverage:
    """Does the code being serviced cover the armed obligation's ``expected_sha``?

    The obligation names the commit an INTERRUPTED update should have produced. It routinely
    lives on ``origin/main`` and not in the working branch, so comparing the restart against
    HEAD alone gives two equally wrong answers: a false "all matched" (HEAD differs, nothing
    checked) or an endless "restarted, but not on that code" warning (the expected sha never
    becomes reachable by the gate's own state).

    This asks the only question that matters — is the serviced code *equal to or descended
    from* ``expected_sha`` — and reports a precise mismatch when it is not:

    * unarmed record → satisfied (nothing is owed);
    * unreadable record or unknown sha on either side → satisfied with a note, so an
      unknowable host is never refused a restart it may legitimately need;
    * equal → satisfied (the trivial descendant);
    * git says ancestor → satisfied;
    * git says NOT an ancestor → NOT satisfied, and ``detail`` names both shas so the
      operator sees the debt instead of a mystery warning;
    * git cannot answer (``None``) → satisfied with a note.
    """
    try:
        from hermes_cli.update_host_obligation import read_host_obligation

        record = read_host_obligation()
    except Exception:  # health: allow BLE001 -- an unreadable record owes nothing provable
        record = None
    if not isinstance(record, dict):
        return ObligationCoverage(satisfied=True, serviced_sha=serviced_sha or "")
    expected = str(record.get("expected_sha") or "").strip()
    if not expected:
        return ObligationCoverage(satisfied=True, serviced_sha=serviced_sha or "",
                                  detail="obligation record carries no expected_sha")

    serviced = (serviced_sha or "").strip()
    if not serviced:
        try:
            from hermes_cli.code_skew_gate import disk_code_sha

            serviced = (disk_code_sha() or "").strip()
        except Exception:  # health: allow BLE001 -- unknown service sha is not a refusal
            serviced = ""
    if not serviced:
        return ObligationCoverage(satisfied=True, expected_sha=expected,
                                  detail="cannot resolve the serviced commit; coverage unproven")

    if serviced == expected or (len(serviced) >= 7 and serviced.startswith(expected[:len(serviced)])
                               or len(expected) >= 7 and expected.startswith(serviced[:len(expected)])):
        return ObligationCoverage(satisfied=True, expected_sha=expected, serviced_sha=serviced,
                                  detail="serviced commit equals expected_sha")

    ancestor = _git_is_ancestor(expected, serviced, repo)
    if ancestor is True:
        return ObligationCoverage(satisfied=True, expected_sha=expected, serviced_sha=serviced,
                                  detail="serviced commit descends from expected_sha")
    if ancestor is False:
        return ObligationCoverage(
            satisfied=False, expected_sha=expected, serviced_sha=serviced,
            detail=(
                f"serviced code {serviced[:12]} is not expected_sha {expected[:12]} and does not "
                f"descend from it — restarting would NOT discharge the host update obligation"
            ),
        )
    return ObligationCoverage(satisfied=True, expected_sha=expected, serviced_sha=serviced,
                              detail="git cannot decide ancestry here; coverage unproven")
