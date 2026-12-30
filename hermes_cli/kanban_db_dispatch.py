# health: allow FILE_LINES -- shared provider queue gate: one branch in the lane plus tick_state wiring; the rules live in kanban_db_provider_slots
"""Dispatcher: crash/stale/orphan detection, failure accounting and the respawn circuit breaker, memory-aware concurrency caps, the one-shot ``dispatch_once`` pass, worker spawning (``_default_spawn``), worker-log rotation and the long-lived ``run_daemon`` loop.

Split out of ``hermes_cli.kanban_db``; origin-resident helpers are reached
late-bound via ``_kb`` (import-cycle breaking) so monkeypatching
``kanban_db.<name>`` keeps working.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any
from typing import Callable
from typing import Iterable
from typing import Iterator
from typing import Mapping
from typing import Optional
from typing import TYPE_CHECKING

from hermes_cli import kanban_card_lifetime as _kblife
from hermes_cli import kanban_db_capacity as _kbcap
from hermes_cli import kanban_auto_continue as _kac
from hermes_cli import kanban_db_day_window as _kbday
from hermes_cli import kanban_db_load_gate as _kbgate
from hermes_cli import kanban_db_open_inputs as _kboi
from hermes_cli import kanban_db_provider_slots as _kbslots
from hermes_cli import kanban_db_schedule as _kbschedule
from hermes_cli import kanban_db_worker_env as _kbenv
from hermes_cli import kanban_run_progress as _krp
from hermes_cli import kanban_db_idle_reclaim as _kbir
from hermes_cli.quiet_single_query import KANBAN_WORKER_EXIT_TRAILER

if TYPE_CHECKING:
    from hermes_cli.kanban_db import Task


# After this many consecutive non-success attempts on a task/profile the
# dispatcher parks the task in ``blocked`` with a reason — prevents retry storms.
DEFAULT_FAILURE_LIMIT = 2

# Keep a little wall-clock budget for the worker to observe a terminal timeout
# and make a terminal board call (kanban_block/kanban_complete/kanban_request_review)
# before max_runtime_seconds kills it. Re-exported for importers of this module.
KANBAN_TERMINAL_TIMEOUT_GRACE_SECONDS = _kbenv.KANBAN_TERMINAL_TIMEOUT_GRACE_SECONDS

# A healthy worker is still alive for a while after kanban_complete /
# kanban_request_review returns (final assistant turn, session persistence), so
# a run's retained worker is only reaped once ended_at is at least this old
# (two default dispatch ticks).
TERMINAL_WORKER_REAP_GRACE_SECONDS = 120

# ---------------------------------------------------------------------------
# Respawn guard constants
# ---------------------------------------------------------------------------

# Patterns in last_failure_error that indicate a quota / auth blocker.
# These errors won't resolve by retrying immediately — auto-block instead.
# The auth family is a curated list, not an open `auth\w*` stem: that stem
# also matched ordinary English words like "author"/"authored"/"authoring"/
# "authoritative" in worker progress prose, parking a healthy card forever
# (#117009).
_RESPAWN_BLOCKER_RE = re.compile(
    r"\b(quota|rate[\s_\-]?limit|429|403|"
    r"auth|authenticat(?:e|es|ed|ing|ion)|authoriz(?:e|es|ed|ing|ation)|"
    r"authoris(?:e|es|ed|ing|ation)|authz|"
    r"unauthorized|forbidden|billing|subscription|"
    r"access[\s_]denied|permission[\s_]denied|"
    r"invalid[\s_]api[\s_]key)\b",
    re.IGNORECASE,
)

# Within this window a completed run counts as "recent proof"; don't re-spawn.
_RESPAWN_GUARD_SUCCESS_WINDOW = 3600  # 1 hour

# Terminal run outcomes that prove the card got past whatever the persisted
# ``last_failure_error`` text describes. A requeue stamp (rate-limit / gateway
# restart / owner lost) is written without counting a failure, so once a later
# run ends in one of these the leftover text is stale context: it must not park
# the card in ``blocker_auth`` forever (#119070).
_RESPAWN_BLOCKER_SUPERSEDED_OUTCOMES = frozenset(
    {"completed", "review_requested", "changes_requested", "crashed", "code_skew", "key_slot_wait",
     "persisted_without_ack"}
)

# Newest-run ordering. ``ended_at`` has one-second resolution, so two runs that
# end inside the same second tie and an arbitrary row used to win — a
# rate-limited run could shadow the normal run that superseded it. The
# (ended_at, id) pair is the only trustworthy "latest run" order.
_LATEST_RUN_ORDER = "ORDER BY ended_at DESC, id DESC LIMIT 1"

# Cooldown after a rate-limited (quota-wall) requeue before re-spawning. Without
# it the task would re-spawn on the very next tick and bounce off the same quota
# wall, burning a worker slot every tick for hours. Overridable via
# ``HERMES_KANBAN_RATE_LIMIT_COOLDOWN_SECONDS``.
DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 300  # 5 minutes

# Cooldown after a ``code_skew`` requeue (see ``_kb.KANBAN_CODE_SKEW_EXIT_CODE``). A refused start
# costs one spawn and no budget, but nothing changes until an operator restarts the gateway, so the
# retry is spaced instead of firing on every tick. Kept SHORT (60 s) on purpose: the same restart
# that heals the skew makes the next spawn succeed, and the gate is re-read on every start.
DEFAULT_CODE_SKEW_COOLDOWN_SECONDS = 60

# Within this window a GitHub PR URL in a comment blocks re-spawn.
_RESPAWN_GUARD_PR_WINDOW = 86400  # 24 hours

_RESPAWN_GUARD_PR_URL_RE = re.compile(
    r"https?://github\.com/[^/\s]+/[^/\s]+/pull/\d+",
    re.IGNORECASE,
)


@dataclass
class DispatchResult:
    """Outcome of a single ``dispatch`` pass.

    ``kanban.default_assignee`` applied this tick before spawning (#27145). Surfaces the auto-assignment to
    telemetry / CLI / dashboard so the operator can see when the dispatcher is acting on the fallback rule
    ``kanban.max_in_progress_per_profile`` (#21582). Each entry is ``(task_id, assignee,
    current_running_count)``. NOT an operator-actionable failure — the task will be picked up on a
    subsequent tick when the assignee has capacity. Separate bucket so telemetry / dashboards can show "this
    profile is busy" vs
    the board's dispatch lock (issue #35240). A losing dispatcher does no DB writes this tick — the lock
    holder is making progress on the same board. This is the steady-state signal that a single-writer guard
    is
    """

    reclaimed: int = 0
    promoted: int = 0
    woken_by_timer: list[str] = field(default_factory=list)
    """Parked (``scheduled``) cards whose ``scheduled_until`` deadline had passed
    and were woken this tick (event ``woken_by_timer``). Woken cards are promoted
    in the same tick, so they usually also appear in ``spawned``. NOT a failure
    signal: a late catch-up shows up here once, not as a storm."""
    reconciled_orphans: list[str] = field(default_factory=list)
    """``running`` cards requeued by :func:`reconcile_orphaned_running` (broken
    claim bookkeeping, dead/gone worker)."""
    sent_to_triage: list[tuple[str, str]] = field(default_factory=list)
    """Cards refused a spawn because they already used their lifetime budget and the
    ANALYSIS BUDGET was spent too — handed to ``triage`` for a human
    (``hermes_cli.kanban_card_lifetime``). Each entry is ``(task_id, reason)``.
    Operator-actionable: the card is not stuck, it is misshapen."""
    routed_to_analysis: list[tuple[str, str]] = field(default_factory=list)
    """Cards refused a spawn because they used their lifetime budget and were routed to a
    разбор card instead of ``triage`` (``hermes_cli.kanban_card_lifetime``). Each entry is
    ``(task_id, analysis_card_id)``. NOT operator-actionable: the analysis card decides."""
    reaped_terminal_workers: list[str] = field(default_factory=list)
    """Task ids whose closed-run worker evidence :func:`reap_terminal_workers`
    retired this tick. A worker that is still running is never signalled, so
    this only ever holds rows no longer in the candidate set (empty today)."""
    spawned: list[tuple[str, str, str]] = field(default_factory=list)
    """``(task_id, assignee, workspace_path)`` triples."""
    skipped_unassigned: list[str] = field(default_factory=list)
    """Ready task ids with no assignee at all — operator-actionable (usually a
    misfiled task waiting for routing)."""
    open_inputs_wait: list[str] = field(default_factory=list)
    """Ready task ids held back because the body still carries a non-empty
    «ОТКРЫТЫЕ ВХОДЫ» / «ОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ» section (event
    ``open_inputs_wait``). The card waits for the owner's answer, not for
    capacity: the owner edits the body, the next tick spawns."""
    skipped_anonymous: list[str] = field(default_factory=list)
    """Ready/review task ids refused on the LIVE board because they carry no
    author and only an assignee no real profile can run (a placeholder such as
    ``default``, or a generic noun such as ``worker``). The creation fuse
    (``create_task``) stops new ones; this bucket covers rows that predate it —
    probe leftovers that would otherwise crash-loop the queue and page a human.
    Never operator-actionable as work: the card must be archived or given a
    real author/assignee. Empty on throwaway boards."""
    auto_assigned_default: list[str] = field(default_factory=list)
    """Unassigned task ids that had ``kanban.default_assignee`` applied this
    tick before spawning, so telemetry/CLI/dashboard can show the dispatcher
    acting on the fallback rule rather than explicit assignments."""
    skipped_nonspawnable: list[str] = field(default_factory=list)
    """Ready task ids whose assignee names a control-plane lane (e.g. a Claude
    Code terminal like ``orion-cc``), not a Hermes profile. Expected steady-state
    on multi-lane setups, NOT operator-actionable; tracked apart so health
    telemetry can tell "stuck" from "correctly idle"."""
    skipped_per_profile_capped: list[tuple[str, str, int]] = field(default_factory=list)
    """``(task_id, assignee, current_running_count)`` deferred because the
    assignee is at ``kanban.max_in_progress_per_profile``. Picked up on a later
    tick; separate bucket so dashboards show "profile busy" vs "stuck"."""
    skipped_keypool_capped: list[str] = field(default_factory=list)
    """Ready/review task ids deferred this tick because every card API key is
    occupied (``agent/kanban_key_pool``). The card stays in ``ready`` and is
    picked up on a later tick when a key frees up — it is NOT blocked and NOT
    operator-actionable. Spawning it now would only crash the worker at key
    resolution and burn the retry budget. Empty when no pool is configured."""
    skipped_no_capacity: list[str] = field(default_factory=list)
    """Ready/review ids deferred because every provider in ``kanban.provider_order``
    was at its slot limit (``hermes_cli.kanban_db_provider_slots``) and the card's
    pin, if any, was full too. The card stays ``ready``. Empty without that config."""
    skipped_env_unready: list[tuple[str, str]] = field(default_factory=list)
    """``(task_id, reason)`` deferred because the card's WORKSPACE cannot boot a
    worker yet — its tree has no committed dependency environment and the shared
    one could not be linked in (no running install, no source directory, no
    permission). The card stays ``ready`` and costs no failure: nothing about the
    card ran, only its environment was missing. See
    :mod:`hermes_cli.kanban_db_worker_env`."""
    skipped_worktree_capacity: list[str] = field(default_factory=list)
    """Claimed task ids deferred because card worktree provisioning hit a
    scheduler-level bound (``kanban.max_live_worktrees`` ceiling or low free
    disk). The card returns to ``ready``, consumes no attempt, records no
    ``last_failure_error``, and journals ``worktree_ceiling_wait`` — a wave of
    cards no longer burns retry budget on the worktree ceiling."""
    skipped_same_cause: list[str] = field(default_factory=list)
    """Ready task ids refused a spawn because their latest blocking outcome
    (``blocked``/deterministic ``spawn_failed``) carries the SAME cause and
    the card's work fingerprint (body/environment) has NOT changed since. A
    re-dispatch would only re-record the same outcome, so the card is returned
    to ``blocked`` with an explicit ``dispatch_refused_same_cause`` verdict
    instead of burning a fresh run. It re-enters ``ready`` only after the
    body/environment is edited, the assignee or reason changes, a comment is
    added, or an explicit sanction clears it."""
    crashed: list[str] = field(default_factory=list)
    """Task ids reclaimed because their worker PID disappeared."""
    crash_loop_dlq: list[tuple[str, int, int]] = field(default_factory=list)
    """``(task_id, wasteful_runs, limit)`` dead-lettered by the crash-loop DLQ
    guard: the card accumulated ``wasteful_runs`` non-successful runs (crashed /
    timed_out / non-infrastructure spawn_failed / blocked) since its last
    ``completed`` run, at/over ``limit``, so the dispatcher parked it in
    ``blocked`` with an explicit ``crash_loop_dlq`` event instead of respawning
    it into another doomed run."""
    auto_blocked: list[str] = field(default_factory=list)
    """Task ids auto-blocked by the spawn-failure circuit breaker."""
    timed_out: list[str] = field(default_factory=list)
    """Task ids whose workers exceeded ``max_runtime_seconds``."""
    stale: list[str] = field(default_factory=list)
    """Task ids reclaimed for no heartbeat within ``dispatch_stale_timeout_seconds``."""
    paused: Optional[str] = None
    """Set when this tick was held back entirely because NEW dispatch is paused, naming
    the cause: ``"restart_gate"`` (the gateway is stopping, see
    :func:`gateway.restart.restart_gate_paused`) or ``"estop"`` (``hermes pause``).
    Reclaim/stale/zombie sweeps still ran — they only ever REMOVE running work — but no
    card was promoted to ``ready`` and none was claimed, so already-running workers can
    finish instead of being replaced. NOT a failure: nothing is wrong with the board."""
    respawn_guarded: list[tuple[str, str]] = field(default_factory=list)
    """``(task_id, reason)`` skipped by the respawn guard: ``"blocker_auth"``
    (quota/auth error — also auto-blocked), ``"recent_success"`` (completed run
    within guard window), ``"active_pr"`` (GitHub PR URL in a recent comment)."""
    rate_limited: list[str] = field(default_factory=list)
    """Task ids whose workers bailed on a provider rate-limit / quota wall
    (EX_TEMPFAIL sentinel exit) and were released to ``ready`` WITHOUT counting
    a failure — a long quota window must never trip the circuit breaker."""
    key_slot_wait: list[str] = field(default_factory=list)
    """Task ids whose workers found every per-card key taken and were released to
    ``ready`` WITHOUT counting a failure. Deliberately NOT ``rate_limited``: the
    provider quota was intact, the per-card key pool was full. Kept apart so the run
    history, the board and the alerts name capacity instead of an exhausted quota."""
    keypool_reaped: list[dict] = field(default_factory=list)
    """Reservations this tick's sweep dropped: their owner process was gone."""
    closed_orphaned_runs: list[int] = field(default_factory=list)
    """``task_runs`` ids closed because the run was still open on a task that is
    no longer ``running`` and whose worker is gone. These rows were counting
    against ``kanban.max_in_progress`` without a live worker behind them."""
    useless_reclaimed: list[tuple[str, str]] = field(default_factory=list)
    """``(task_id, reason)`` pairs parked by ``reclaim_useless_runs``: attempts that
    took no step or kept failing on the model transport. Closed early instead of
    burning their wall, blocked as ``capability``."""
    skipped_locked: bool = False
    """True when another process held the board's dispatch lock: this tick did
    no DB writes; the lock holder is making progress on the same board."""
    memory_pressure: Optional[str] = None
    """Memory pressure that restricted this tick: ``"critical"`` (no new
    workers), ``"elevated"`` (at most one), ``None`` (no restriction).
    Reclaim/promotion bookkeeping still ran; deferred tasks stay queued."""
    budget_hold: Optional[str] = None
    """Which concurrency cap stopped this tick before the lane loops ran:
    ``"max_in_progress"`` (host-level, every slot in use) or ``"max_spawn"``
    (per-board cap). The tick returns with an otherwise EMPTY result in that
    case — no skipped bucket is filled — which is why :func:`capacity_bound`
    needs this marker: a full host cap is saturation, not a stall."""
    load_deferred: Optional[str] = None
    """Why the host-load gate deferred this tick's spawns, or ``None`` when it let
    them through: ``"load 12.40 > ceiling 6.40 (8 cores x 0.80)"`` or
    ``"owner probe timed out after 1.50 s (load 3.10)"``. The card stays
    ``ready`` — the host is the blocker, not the card, and a later tick retries
    without spending a failure. The same string goes to the journal, so a
    deferred tick explains itself instead of looking idle."""
    load_ignored: bool = False
    """True when this dispatch deliberately ran with the host-load fuse bypassed
    (``--ignore-load`` or the equivalent gateway option). A bypass must be
    visible in the output — an operator is trading host headroom for a spawn —
    so the CLI prints it rather than letting the spawn look like a normal one."""
    spawn_gateway_cpu: Optional[float] = None
    """Gateway cgroup CPU in cores (30-60 s loadprobe window) at decision time.
    The decision line shows it so a tick (and the operator) can see that admission
    was judged on the gateway's own CPU and the live-run count, not on load."""
    spawn_live_runs: Optional[int] = None
    """Live worker runs at decision time; shown alongside ``spawn_gateway_cpu`` in the
    dispatcher's decision line. ``None`` when the loadprobe source was unavailable."""
    spawn_memory_pressure: Optional[float] = None
    """Kernel memory PSI (``/proc/pressure/memory`` ``some avg60``) in percent at decision
    time, or ``None`` where the kernel reports no PSI. Recorded so a deferred tick shows the
    measured pressure next to the ceiling it crossed, not just the verdict."""
    load_warning: Optional[str] = None
    """Reference-load safeguard text when ``spawn_load_ceiling`` was exceeded at
    decision time. Load never defers a spawn; it only warns and reaches the morning
    report through the journal."""
    auto_split: list[str] = field(default_factory=list)
    """Cards this tick split into child cards after burning their retry counter
    twice in one generation (``kanban.auto_continue``)."""
    auto_split_failed: list[str] = field(default_factory=list)
    """Cards whose split could not be produced (no auxiliary LLM client, API
    error, malformed reply). They went back into work with an ``auto_continued``
    event carrying the reason — never blocked, never losing their workspace."""


def describe_suppression(results: Iterable[Optional[DispatchResult]]) -> str:
    """Repr of the tick's holds; the body lives in ``kanban_db_suppression``.

    Kept here as the name every caller (``kanban_ops``, the gateway watchers,
    the tests) imports: the module may only shrink, so new logic goes to the
    sibling and this stays a one-line hop.
    """
    from hermes_cli.kanban_db_suppression import describe_suppression as _impl
    return _impl(results)


def capacity_bound(results: Iterable[Optional[DispatchResult]]) -> bool:
    """True when the tick(s) held NO work back for any reason but capacity.

    A saturated pool is health, not a stall: the dispatcher deferred every
    ready/review card because the card API keys are all leased
    (``skipped_keypool_capped``) or the assignee is at
    ``max_in_progress_per_profile`` (``skipped_per_profile_capped``). The
    workers already running are proof the host is fine, so the "dispatcher
    stuck … check profile health (venv, PATH, credentials)" warning must not
    fire on this tick — that hint sent a 21.11 investigation into a venv that
    had no defect.

    Any other hold (``env_unready``, respawn guard, ``rate_limited``,
    ``skipped_locked``, memory pressure, unassigned/nonspawnable rows) makes
    this ``False``: those stay operator-actionable warnings.

    ``budget_hold`` outranks everything else on its own tick. The reclaim
    phase runs BEFORE the spawn-budget gate, so a tick stopped by a full host
    cap can also carry ``crashed``/``stale``/``timed_out`` (a dead worker was
    requeued a line earlier, freeing nothing this tick). Those are lifecycle
    facts already written to ``task_events`` and must not turn a saturated
    tick into a "check profile health" warning — measured live on 22.11: one
    of 22 saturated ticks carried ``crashed`` and re-armed the false alarm.
    """
    saw_capacity = False
    for res in results:
        if res is None:
            continue
        if res.key_slot_wait:
            # A card that waited for a free per-card key is the same saturation as
            # ``skipped_keypool_capped``: the pool is full, the host is healthy. It is
            # read on the same tick as any other bucket, so no early ``continue``.
            saw_capacity = True
        if res.respawn_guarded or res.rate_limited or res.skipped_env_unready:
            return False
        if res.skipped_locked or res.memory_pressure:
            return False
        if getattr(res, "paused", None):
            # A deliberate pause (restart gate / hermes pause) spawns nothing by design;
            # it is neither a stall nor saturation, so it must not arm either warning.
            return False
        if res.budget_hold:  # the cap stopped the tick before the lane loops
            saw_capacity = True
            continue
        if res.load_deferred:
            # The HOST is the blocker: deferral by load is its OWN class, not
            # "saturation". Saturation means the running workers prove the host
            # is healthy; a load-deferred tick can hold every ready card back
            # with ZERO workers running (05.12: load 15-23 vs ceiling 8.8, 0
            # cards in work), so it must not read as capacity and must not reset
            # the "stuck" counter. The watcher tracks it separately.
            return False
        if res.skipped_unassigned or res.skipped_nonspawnable or res.auto_blocked \
                or res.crashed or res.stale or res.timed_out:
            return False
        no_capacity = getattr(res, "skipped_no_capacity", None) or []
        if res.skipped_keypool_capped or res.skipped_per_profile_capped or no_capacity:
            saw_capacity = True
    return saw_capacity


# Bounded registry of recently-reaped worker exits, filled by the reap loop in
# ``dispatch_once`` and read by ``detect_crashed_workers`` to classify a dead-pid
# task. Entry: ``pid -> (raw_wait_status, reaped_at_epoch)``; raw status kept so
# both WIFEXITED/WEXITSTATUS and WIFSIGNALED can be consulted. Trimmed by age
# plus a total size cap. Process-local by nature (``waitpid`` only reaps our own
# children): a per-tick ``hermes kanban dispatch`` process finds it empty, so
# ``_classify_dead_worker_exit`` falls back to the exit trailer the worker
# leaves in its own log (``KANBAN_WORKER_EXIT_TRAILER``).
_RECENT_WORKER_EXIT_TTL_SECONDS = 600
_RECENT_WORKER_EXITS_MAX = 4096
_recent_worker_exits: dict[int, tuple[int, float]] = {}

# Windows has no ``waitpid(-1)``: a child's exit code is only recoverable
# through a live handle, so ``_default_spawn`` parks each worker's ``Popen``
# here (Windows only) and ``reap_worker_zombies`` polls it. Entry: ``pid -> Popen``.
_live_worker_procs: dict[int, subprocess.Popen] = {}


def _wait_status_from_returncode(returncode: int) -> int:
    """Encode a ``Popen.returncode`` in the wait-status layout the registry stores."""
    return (int(returncode) & 0xFF) << 8


def _record_worker_exit(pid: int, raw_status: int) -> None:
    """Record a reaped child's exit status; duplicate pids overwrite (latest wins)."""
    if not pid or pid <= 0:
        return
    now = time.time()
    _recent_worker_exits[int(pid)] = (int(raw_status), now)
    if len(_recent_worker_exits) > _RECENT_WORKER_EXITS_MAX // 2:
        cutoff = now - _RECENT_WORKER_EXIT_TTL_SECONDS
        for _pid in [p for p, (_s, t) in _recent_worker_exits.items() if t < cutoff]:
            _recent_worker_exits.pop(_pid, None)
    if len(_recent_worker_exits) > _RECENT_WORKER_EXITS_MAX:
        # Drop oldest half.
        ordered = sorted(_recent_worker_exits.items(), key=lambda kv: kv[1][1])
        for _pid, _ in ordered[: len(ordered) // 2]:
            _recent_worker_exits.pop(_pid, None)


def _classify_worker_exit(pid: int) -> tuple[str, Optional[int]]:
    """``(kind, code)`` for a reaped worker PID: ``clean_exit`` (rc 0 while
    still ``running`` = protocol violation), ``rate_limited``
    (``KANBAN_RATE_LIMIT_EXIT_CODE``, a provider quota wall, never counts as a
    failure), ``key_slot_wait`` (``KANBAN_KEY_SLOT_WAIT_EXIT_CODE``, a full
    per-card key pool — also never a failure, but NOT a quota wall),
    ``nonzero_exit``, ``signaled`` (``code`` is the signal), ``unknown`` (pid
    not in the reap registry; ``code`` None)."""
    entry = _recent_worker_exits.get(int(pid))
    if entry is None:
        return ("unknown", None)
    raw, _ = entry
    # Bit-level POSIX wait-status decode instead of os.WIFEXITED/WEXITSTATUS/
    # WIFSIGNALED/WTERMSIG: those helpers do not exist on Windows, where the
    # registry is fed by reap_worker_zombies' Popen poll. Low 7 bits = signal
    # (0 = normal exit, 0x7F = stopped), bits 8-15 = exit code.
    raw = int(raw)
    signal_number = raw & 0x7F
    if signal_number == 0:
        return _exit_code_kind((raw >> 8) & 0xFF)
    if signal_number != 0x7F:
        return ("signaled", signal_number)
    return ("unknown", None)


def _exit_code_kind(code: int) -> tuple[str, int]:
    """``(kind, code)`` for a worker's exit code, however it was observed."""
    if code == 0:
        return ("clean_exit", 0)
    if code == _kb.KANBAN_RATE_LIMIT_EXIT_CODE:
        return ("rate_limited", code)
    if code == _kb.KANBAN_TERMINAL_PROVIDER_EXIT_CODE:
        return ("terminal_provider", code)
    if code == _kb.KANBAN_OWNER_LOST_EXIT_CODE:
        return ("owner_lost", code)
    if code == _kb.KANBAN_WORKER_LOST_EXIT_CODE:
        return ("worker_lost", code)
    if code == _kb.KANBAN_PERSIST_UNACKED_EXIT_CODE:
        return ("persist_unacked", code)
    if code == _kb.KANBAN_CODE_SKEW_EXIT_CODE:
        return ("code_skew", code)
    if code == _kb.KANBAN_KEY_SLOT_WAIT_EXIT_CODE:
        return ("key_slot_wait", code)
    return ("nonzero_exit", code)


_EXIT_TRAILER_RE = re.compile(
    r"^" + re.escape(KANBAN_WORKER_EXIT_TRAILER) + r"(\d+)\s*$", re.MULTILINE,
)


def _worker_log_exit_code(task_id: str, board: Optional[str] = None) -> Optional[int]:
    """Exit code from the trailer the worker CLI wrote to its own log; None when absent.

    The durable twin of ``_recent_worker_exits``: written by the worker itself
    (``hermes_cli.quiet_single_query.exit_single_query``), so it is there whether
    or not the process running this sweep ever reaped the worker. Last trailer
    wins — the log is append-mode across re-runs.
    """
    try:
        raw = _kb.read_worker_log(task_id, tail_bytes=4000, board=board)
    except Exception:
        return None
    matches = _EXIT_TRAILER_RE.findall(raw or "")
    return int(matches[-1]) if matches else None


def reap_worker_zombies() -> list[int]:
    """Reap exited workers without blocking; returns reaped PIDs. POSIX reaps
    every child via ``waitpid(-1)``; Windows polls the ``Popen`` handles
    parked by ``_default_spawn`` (the only way to learn a child's exit code
    there), so the rate-limit sentinel exit is classified on both hosts."""
    reaped: list[int] = []
    if _kb._IS_WINDOWS:
        for pid, proc in list(_live_worker_procs.items()):
            returncode = proc.poll()
            if returncode is None:
                continue
            _record_worker_exit(pid, _wait_status_from_returncode(returncode))
            _live_worker_procs.pop(pid, None)
            reaped.append(pid)
        return reaped
    try:
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                break
            _record_worker_exit(pid, status)
            reaped.append(pid)
    except Exception:
        pass
    return reaped


def _pid_alive(pid: Optional[int]) -> bool:
    """Return True if ``pid`` is still running on this host.

    Uses ``gateway.status._pid_exists`` (OpenProcess on Windows, ``os.kill(pid, 0)``
    on POSIX). **DO NOT** call ``os.kill(pid, 0)`` directly on Windows — there
    ``sig=0`` is ``CTRL_C_EVENT`` broadcast to the console group, potentially
    killing unrelated processes.

    Zombies (exited, not yet reaped) still pass the existence check, so a
    worker would look "alive" forever between exit and reap. Linux: peek at
    ``/proc/<pid>/status`` and treat ``State: Z`` as dead; macOS: ask ``ps``
    for the BSD ``stat`` field and treat ``Z`` as dead.
    """
    if not pid or pid <= 0:
        return False
    from gateway.status import _pid_exists
    if not _pid_exists(int(pid)):
        return False
    if sys.platform == "linux":
        try:
            with open(f"/proc/{int(pid)}/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("State:"):
                        # "State:\tZ (zombie)" → dead
                        if "Z" in line.split(":", 1)[1]:
                            return False
                        break
        except (FileNotFoundError, PermissionError, OSError):
            # proc entry gone → already reaped; treat as dead.
            pass
    elif sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(int(pid))],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True, encoding='utf-8', errors='replace',
                timeout=1,
                check=False,
            )
            if proc.returncode != 0:
                return False
            if "Z" in (proc.stdout or "").strip():
                return False
        except (OSError, subprocess.SubprocessError, TimeoutError):
            # If the secondary probe fails, keep the kill(0) answer.
            pass
    return True


# ``worker_started_at`` value for a spawn whose fingerprint could not be captured. Distinct from the
# NULL legacy row (pre-fingerprint spawn): such a worker is held (its claim is never released beside
# the live PID) but NEVER signalled — missing process identity is refusal, not permission (#99558).
UNVERIFIED_WORKER_FINGERPRINT = "unverified"


def _process_fingerprint(pid: int) -> Optional[str]:
    """Restart-stable identity of a live process: ``"<instantiation epoch>|<start time>"``. The start
    time alone (``/proc/<pid>/stat`` field 22 on Linux) is clock ticks since THIS boot, so a row that
    survives a reboot could match an unrelated process with the same PID and the same tick value;
    ``gateway.drain_control.current_instantiation_epoch`` (``boot_id`` + PID-1 start) changes on every
    reboot / container recreate, so the composed value never survives one. ``None`` when unreadable."""
    from gateway.drain_control import current_instantiation_epoch
    from gateway.status import get_process_start_time
    start = get_process_start_time(int(pid))
    if start is None:
        return None
    return f"{current_instantiation_epoch()}|{start}"


def _worker_alive(pid: Optional[int], started_at) -> bool:
    """True when ``pid`` is live AND is still the worker we spawned. ``started_at`` is the fingerprint
    recorded by ``_set_worker_pid``; after a reboot (or any PID recycle) an unrelated process can own
    the number, so bare existence is never enough to extend a claim or to signal. A legacy row without
    a fingerprint keeps the existence answer: killing it is the pre-fingerprint behaviour and the row is
    rewritten with a fingerprint on its next spawn. An UNVERIFIED spawn also keeps the existence answer
    (a claim is never released beside a possibly-live worker) but ``_terminate_reclaimed_worker``
    refuses to signal it."""
    if not _kb._pid_alive(pid):
        return False
    if started_at == UNVERIFIED_WORKER_FINGERPRINT:
        return True
    return not _pid_recycled(pid, started_at)


def _pid_recycled(pid: Optional[int], started_at) -> bool:
    """True when a live ``pid`` is NOT the process fingerprinted at spawn (or the fingerprint can no
    longer be read). Signalling it would hit a stranger. ``None`` fingerprint = legacy row, never
    recycled; the UNVERIFIED marker is always foreign. An integer fingerprint (rows written before the
    boot witness was added) compares the start time only."""
    if started_at is None or not pid:
        return False
    if started_at == UNVERIFIED_WORKER_FINGERPRINT:
        return True
    if isinstance(started_at, str) and "|" in started_at:
        return _process_fingerprint(int(pid)) != started_at
    from gateway.status import _start_times_agree, get_process_start_time
    current = get_process_start_time(int(pid))
    if current is None:
        return True
    try:
        return not _start_times_agree(current, started_at)
    except (TypeError, ValueError):
        return True


def _kill_fn(signal_fn) -> Optional[Callable[[int, int], None]]:
    """``signal_fn`` test hook, else ``os.kill`` when the platform has one."""
    if signal_fn is not None:
        return signal_fn
    return os.kill if hasattr(os, "kill") else None


def _poll_worker_exit(pid: int, started_at: Optional[int] = None) -> bool:
    """Poll ~5 s (10 x 0.5 s) for ``pid`` to die; True once it is gone."""
    for _ in range(10):
        if not _worker_alive(pid, started_at):
            return True
        time.sleep(0.5)
    return False


def _sigkill(kill, pid: int) -> bool:
    """Best-effort SIGKILL; True when the signal was delivered."""
    try:
        # signal.SIGKILL doesn't exist on Windows; SIGTERM maps to TerminateProcess.
        kill(int(pid), getattr(signal, "SIGKILL", signal.SIGTERM))
        return True
    except (ProcessLookupError, OSError):
        return False


_ORPHAN_SESSION_TERM_GRACE_SECONDS = 10


def _fingerprint_starttime(started_at) -> Optional[int]:
    """Extract the worker's Linux start-time (``/proc/<pid>/stat`` field 22 units) from its fingerprint.

    The spawn fingerprint is ``"<boot witness>|<start time>"``; a legacy row stores just the start
    time. ``None``/``UNVERIFIED_WORKER_FINGERPRINT`` carry no comparable value.
    """
    if started_at is None or started_at == UNVERIFIED_WORKER_FINGERPRINT:
        return None
    if isinstance(started_at, str) and "|" in started_at:
        try:
            return int(started_at.rsplit("|", 1)[1])
        except (ValueError, TypeError):
            return None
    try:
        return int(started_at)
    except (TypeError, ValueError):
        return None


def _reap_orphan_session(
    pid: Optional[int],
    started_at,
    *,
    run_id: Optional[int] = None,
    task_id: Optional[str] = None,
    signal_fn: Optional[Callable[[int, int], None]] = None,
) -> list[int]:
    """Reap the dead leader's orphaned session: SIGTERM the group, 10 s grace, SIGKILL stragglers.

    A worker spawns with ``start_new_session=True`` (``setsid``), so ``sid == worker_pid`` and every
    descendant of the run lives in that session. When the worker reaches a terminal outcome
    (``crashed``/``gave_up``/``reclaimed``/forced release) its lead process is already gone but its
    children (subprocesses from ``execute_code``/``terminal``) inherit the orphaned session and would
    keep running under the session manager. This sweep kills exactly that session.

    Safety guards (best effort, never raises, never outlives a live worker):
    - Linux + ``/proc`` only; macOS/Windows are a silent no-op.
    - A live ``pid`` — our worker **or** a PID-reused stranger now holding the number — is never
      touched: its session is either a live worker's (forbidden) or not provably ours (reused).
    - Descendants must report ``sid == pid`` (field 6) AND a start time (field 22) not earlier than
      the worker's own (PID-reuse of a descendant carried past a reboot).
    - Idempotent: after a successful sweep there is nothing left in the session, so a second call
      logs nothing and returns ``[]``.

    Returns the pids signalled; the caller's card-state release never depends on this.
    """
    if sys.platform != "linux" or not os.path.isdir("/proc"):
        return []
    if not pid or int(pid) <= 0 or int(pid) == os.getpid():
        return []
    pid = int(pid)
    if _pid_alive(pid):
        # Live worker (matching start time) OR a PID-reused stranger: never touch the session.
        return []
    worker_start = _fingerprint_starttime(started_at)

    members: list[tuple[int, int]] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for name in entries:
        if not name.isdigit():
            continue
        try:
            stat = Path(f"/proc/{name}/stat").read_bytes().rsplit(b")", 1)[1].split()
        except (FileNotFoundError, OSError, IndexError):
            continue
        # After ``rsplit(b')')`` token 0 = field 3 (state); field 6 (session) -> token 3,
        # field 22 (start time in ticks) -> token 19 (mirrors ``gateway.status._get_process_start_time``).
        if len(stat) <= 19:
            continue
        try:
            st = int(stat[19])
        except (ValueError, IndexError):
            continue
        if int(stat[3]) != pid:
            continue
        if worker_start is not None and st < worker_start:
            continue  # started before the worker: a reused session number, not our run's child.
        members.append((int(name), st))
    if not members:
        return []

    kill = _kill_fn(signal_fn)
    if kill is None:
        return []
    for member, _st in members:
        with contextlib.suppress(ProcessLookupError, OSError):
            kill(member, signal.SIGTERM)
    if _ORPHAN_SESSION_TERM_GRACE_SECONDS > 0:
        time.sleep(_ORPHAN_SESSION_TERM_GRACE_SECONDS)
    remaining = []
    for member, _st in members:
        if _pid_alive(member):
            with contextlib.suppress(ProcessLookupError, OSError):
                kill(member, getattr(signal, "SIGKILL", signal.SIGTERM))
                remaining.append(member)
    if task_id or run_id:
        _kb._log.info(
            "kanban dispatcher: reaped %d orphan child process(es) of run %s %s(pids=%s)",
            len(remaining) or len(members), run_id if run_id is not None else "?",
            f"task {task_id} " if task_id else "", sorted(members),
        )
    return members


def _write_stop_reason(
    reason: Optional[str],
    *,
    task_id: Optional[str] = None,
    workspace: Optional[str] = None,
    pid: Optional[int] = None,
    detail: Optional[str] = None,
    source: Optional[str] = None,
    run_id: Optional[int] = None,
) -> bool:
    """Record WHY a worker is about to be killed, before the signal (best effort, never raises).

    ``unknown`` is the ABSENCE of the record, so only a known reason writes one. A workspace that
    is missing or read-only must not turn "the worker could not be told why" into "the worker was
    not stopped": every failure degrades to today's silent kill.

    ``run_id`` scopes the record to the attempt being killed — without it the read side cannot
    tell this cause from one an earlier attempt left in the same workspace.
    """
    try:
        from hermes_cli import kanban_stop_reason as ksr
        if not reason or reason not in ksr.KNOWN:
            return False
        return ksr.write_reason_for_task(
            str(task_id) if task_id else "", reason, detail=detail, source=source, pid=pid,
            workspace=workspace,
            workspaces_root=_kb.workspaces_root() if not workspace else None,
            run_id=run_id,
        )
    except Exception:
        return False


def _terminate_reclaimed_worker(
    pid: Optional[int],
    claim_lock: Optional[str],
    *,
    signal_fn=None,
    started_at=None,
    stop_reason: Optional[str] = None,
    stop_detail: Optional[str] = None,
    task_id: Optional[str] = None,
    workspace: Optional[str] = None,
    run_id: Optional[int] = None,
) -> dict[str, Any]:
    """Best-effort host-local worker termination for reclaim paths. ``started_at`` is the spawn-time
    fingerprint: when the live process no longer matches it, the PID was recycled and nothing is
    signalled — the worker is gone, which is what the reclaim wanted (``terminated`` = True). An
    UNVERIFIED spawn (fingerprint capture failed) that is still live is never signalled either, but
    it is reported as surviving (``signal_refused``) so the reclaim holds the claim instead of
    spawning a duplicate beside it.

    ``stop_reason`` is WHY this worker is being told to die (``limit_exceeded``, ``reassigned``,
    ``archived``, ``shutdown``); it is written to the card's stop-reason file before the signal, so
    the dying worker can name its own cause instead of leaving a bare ``EOFError`` behind. A
    missing/unknown reason writes nothing (``unknown`` IS the absence of the file) and the kill
    proceeds exactly as before: recording the cause never gates the stop.
    """
    info: dict[str, Any] = {
        "prev_pid": int(pid) if pid else None,
        "host_local": False,
        "termination_attempted": False,
        "terminated": False,
        "sigkill": False,
    }
    if not pid or pid <= 0 or not claim_lock:
        return info
    if not str(claim_lock).startswith(_kb._host_prefix()):
        return info
    info["host_local"] = True

    kill = _kill_fn(signal_fn)
    if kill is None:
        return info
    if started_at == UNVERIFIED_WORKER_FINGERPRINT:
        # Never signal by bare number: a dead PID is "gone" (reclaim proceeds), a live one is held.
        info["signal_refused"] = True
        info["terminated"] = not _kb._pid_alive(pid)
        return info
    if _kb._pid_alive(pid) and _pid_recycled(pid, started_at):
        info["terminated"] = True
        info["pid_recycled"] = True
        return info

    _write_stop_reason(stop_reason, task_id=task_id, workspace=workspace, pid=pid,
                       detail=stop_detail, source="reclaim", run_id=run_id)
    info["termination_attempted"] = True
    if stop_reason:
        info["stop_reason"] = stop_reason
    try:
        kill(int(pid), signal.SIGTERM)
    except OSError:
        # Already gone = successful termination (Windows reports an absent pid as a bare OSError, not
        # ProcessLookupError). Leaving terminated=False would make the reclaim defer forever.
        info["terminated"] = not _worker_alive(pid, started_at)
        return info

    if _poll_worker_exit(pid, started_at):
        info["terminated"] = True
        _reap_orphan_session(pid, started_at, run_id=run_id, task_id=task_id, signal_fn=signal_fn)
        return info
    if _worker_alive(pid, started_at):
        if not _sigkill(kill, pid):
            return info
        info["sigkill"] = True
    info["terminated"] = not _worker_alive(pid, started_at)
    if info["terminated"]:
        # The leader is gone; its setsid session (children of this run) may outlive it.
        # Reap the orphaned session now — processes are best effort, the card state is separable.
        _reap_orphan_session(pid, started_at, run_id=run_id, task_id=task_id, signal_fn=signal_fn)
    return info


def reap_terminal_workers(conn: sqlite3.Connection, *, signal_fn=None) -> list[str]:
    """Retire the retained pid + spawn fingerprint of closed runs whose worker is gone.

    ``reap_terminal_workers`` used to force-kill a worker that was still alive after its run
    closed (issue #111791). ``ended_at`` is stamped at the card's transition
    (``review_requested``, ``kanban_complete``), not at the process's exit, so "still alive
    past the grace" proves nothing about the worker being finished: a worker finalising its
    turn was killed mid-write, which lost the session row and left the owner's admissions
    refused for the gateway's lifetime (issue #157057). Liveness is therefore a kill
    precondition, never a reason to signal: a live worker is left alone (its row stays in the
    candidate set and is re-checked on the next tick) and only an exited one has its evidence
    retired. A legacy row (NULL fingerprint) is never touched; a recycled PID is stale
    evidence and is dropped. One row's failure (/proc probe, write) is logged and skips only
    that row. Returns the task ids whose worker this sweep ended — empty as long as nothing is
    signalled; ``signal_fn`` stays a test hook."""
    rows = conn.execute(
        "SELECT id, task_id, worker_pid, worker_started_at, claim_lock FROM task_runs "
        "WHERE ended_at IS NOT NULL AND ended_at <= ? "
        "AND worker_pid IS NOT NULL AND worker_started_at IS NOT NULL",
        (int(time.time()) - TERMINAL_WORKER_REAP_GRACE_SECONDS,),
    ).fetchall()
    host_prefix = _kb._host_prefix()
    reaped: list[str] = []
    for row in rows:
        try:
            _reap_terminal_worker_row(conn, row, host_prefix, signal_fn, reaped)
        except Exception:
            _kb._log.debug(
                "kanban dispatch: terminal worker reap failed for run %s (task %s)",
                row["id"], row["task_id"], exc_info=True,
            )
    return reaped


def _reap_terminal_worker_row(conn, row, host_prefix: str, signal_fn, reaped: list[str]) -> None:
    pid, fingerprint = int(row["worker_pid"]), row["worker_started_at"]
    if pid == os.getpid() or not str(row["claim_lock"] or "").startswith(host_prefix):
        return
    if fingerprint == UNVERIFIED_WORKER_FINGERPRINT and _kb._pid_alive(pid):
        return  # unproven identity: never signalled; its evidence is cleared once the pid is gone
    if _worker_alive(pid, fingerprint):
        # The run row closed at the card's transition, not at the worker's exit: a live pid may
        # still be writing its result. Defer, never signal (issue #157057).
        _kb._log.debug(
            "kanban dispatch: worker pid %s of task %s is still alive after its run closed; "
            "deferring the reap to the next tick", pid, row["task_id"],
        )
        return
    with _kb.write_txn(conn):
        conn.execute(
            "UPDATE task_runs SET worker_pid = NULL, worker_started_at = NULL "
            "WHERE id = ? AND worker_pid = ? AND worker_started_at = ?",
            (row["id"], pid, fingerprint),
        )


def _worker_survived_termination(termination: dict) -> bool:
    """True when we tried to kill our own host-local worker and it is still alive.

    Reclaiming then would release the claim and spawn a second worker while the
    first still runs — the duplication loop. Only host-local workers we actually
    signalled count; a non-local lock or no-op attempt (no ``os.kill``) must fall
    through to the normal release path since we cannot manage that worker anyway.
    """
    return bool(
        termination.get("host_local")
        and (termination.get("termination_attempted") or termination.get("signal_refused"))
        and not termination.get("terminated")
    )


def _defer_reclaim_for_live_worker(
    conn: sqlite3.Connection,
    task_id: str,
    claim_lock: Optional[str],
    now: int,
    termination: dict,
    *,
    reason: str,
) -> None:
    """Hold a claim whose worker survived termination instead of releasing it.

    Extends ``claim_expires`` by ``RECLAIM_DEFER_GRACE_SECONDS`` so the task
    stays ``running`` (no duplicate spawn) and records ``reclaim_deferred``.
    The next tick retries the kill; not spawning a duplicate is what lets the
    throttled worker finally die.
    """
    grace = now + _kb.RECLAIM_DEFER_GRACE_SECONDS
    with _kb.write_txn(conn):
        cur = conn.execute(
            "UPDATE tasks SET claim_expires = ? "
            "WHERE id = ? AND status = 'running' AND claim_lock IS ?",
            (grace, task_id, claim_lock),
        )
        if cur.rowcount != 1:
            return
        run_id = _kb._current_run_id(conn, task_id)
        if run_id is not None:
            conn.execute("UPDATE task_runs SET claim_expires = ? WHERE id = ?", (grace, run_id))
        payload = {"reason": reason, "claim_lock": claim_lock, "claim_expires_now": grace}
        payload.update(termination)
        _kb._append_event(conn, task_id, "reclaim_deferred", payload, run_id=run_id)


def heartbeat_worker(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    note: Optional[str] = None,
    expected_run_id: Optional[int] = None,
) -> bool:
    """Record a ``heartbeat`` event + touch ``last_heartbeat_at``.

    Liveness signal orthogonal to the PID check: a worker whose forked child
    (train loop, crawl) is stuck can still have a live Python process.
    Returns False if the task is not running or its claim expired.
    """
    now = int(time.time())
    with _kb.write_txn(conn):
        sql = "UPDATE tasks SET last_heartbeat_at = ? WHERE id = ? AND status = 'running'"
        params: tuple = (now, task_id)
        if expected_run_id is not None:
            sql += " AND current_run_id = ?"
            params += (int(expected_run_id),)
        cur = conn.execute(sql, params)
        if cur.rowcount != 1:
            return False
        run_id = (
            int(expected_run_id)
            if expected_run_id is not None
            else _kb._current_run_id(conn, task_id)
        )
        if run_id is not None:
            conn.execute("UPDATE task_runs SET last_heartbeat_at = ? WHERE id = ?", (now, run_id))
        _kb._append_event(
            conn, task_id, "heartbeat",
            {"note": note} if note else None,
            run_id=run_id,
        )
    return True


def enforce_max_runtime(conn: sqlite3.Connection, *, signal_fn=None,
                        failure_limit: int = DEFAULT_FAILURE_LIMIT) -> list[str]:
    """Terminate workers whose per-task ``max_runtime_seconds`` has elapsed.

    SIGTERM, short grace, then SIGKILL. Emits ``timed_out`` and restores the
    task's source phase so the next tick re-spawns the same kind of worker —
    unless the circuit breaker already gave up, leaving it blocked. Host-local
    only (same reasoning as ``detect_crashed_workers``). ``signal_fn`` is a test hook.
    ``failure_limit`` is the threshold ``_run_reclaim_phase`` resolved from
    ``kanban.failure_limit`` (it used to be ignored here, so a configured 3 ran as 2).
    """
    timed_out: list[str] = []
    now = int(time.time())
    host_prefix = _kb._host_prefix()

    rows = conn.execute(
        "SELECT t.id, t.worker_pid, t.worker_started_at, "
        "       COALESCE(r.started_at, t.started_at) AS active_started_at, "
        "       t.max_runtime_seconds, t.claim_lock, t.workspace_path, t.current_run_id "
        "FROM tasks t "
        "LEFT JOIN task_runs r ON r.id = t.current_run_id "
        "WHERE t.status = 'running' AND t.max_runtime_seconds IS NOT NULL "
        "  AND COALESCE(r.started_at, t.started_at) IS NOT NULL "
        "  AND t.worker_pid IS NOT NULL"
    ).fetchall()
    from hermes_cli.kanban_owner_recovery import owner_reclaim_blocked, owner_reclaim_blocked_after_kill
    for row in rows:
        if owner_reclaim_blocked(conn, row["id"]):
            continue
        lock = row["claim_lock"] or ""
        if not lock.startswith(host_prefix):
            continue
        # Runtime is per attempt: ``tasks.started_at`` records the FIRST start,
        # so retries must be measured from the active task_runs row.
        elapsed = now - (_kb._to_epoch(row["active_started_at"]) or now)  # unreadable clock: never kill
        limit = int(row["max_runtime_seconds"])
        if elapsed < limit:
            continue

        pid = int(row["worker_pid"])
        tid = row["id"]
        run_id: Optional[int] = None
        started_at = _kb._row_get(row, "worker_started_at")
        if started_at == UNVERIFIED_WORKER_FINGERPRINT and _kb._pid_alive(pid):
            # Fingerprint capture failed at spawn: we cannot prove this live PID is our worker, so
            # it is neither signalled nor released beside (duplicate). It is reclaimed once it exits.
            _kb._log.warning("kanban: task %s worker pid %s exceeded max runtime but has no verified "
                             "identity; not signalled", tid, pid)
            continue
        # SIGTERM then SIGKILL after 5 s grace; workers wanting a cleaner
        # shutdown install their own SIGTERM handler. A recycled PID (fingerprint
        # mismatch) is never signalled: the worker is already gone.
        killed = False
        kill = _kill_fn(signal_fn)
        if kill is not None and not (_kb._pid_alive(pid) and _pid_recycled(pid, started_at)):
            # WHY before the signal: the dying worker names its own cause in the event log
            # instead of the gateway seeing only a bare ``EOFError``.
            _write_stop_reason("limit_exceeded", task_id=tid, pid=pid, source="enforce_max_runtime",
                               workspace=row["workspace_path"],
                               detail=f"остановлен: лимит времени {limit} с "
                                      f"(прошло {int(elapsed)} с)",
                               run_id=_kb._opt_int(_kb._row_get(row, "current_run_id")))
            with contextlib.suppress(ProcessLookupError, OSError):
                kill(pid, signal.SIGTERM)
            # Short polling wait — no time.sleep on the write txn.
            _poll_worker_exit(pid, started_at)
            if _worker_alive(pid, started_at):
                killed = _sigkill(kill, pid)

        error = f"elapsed {int(elapsed)}s > limit {limit}s"
        run_id = _kb._opt_int(_kb._row_get(row, "current_run_id"))
        # Evidence for the breaker: a wall reached WITHOUT a single tool call is not the
        # card's work being slow, it is the attempt never starting (10.12.2026: four such
        # walls in a row on one card). That shape must park the card instead of
        # auto-continuing into a fifth wall — the counter still moves either way.
        # ``had_tool_progress`` answers ``None`` on any unreadable evidence, never raises.
        tool_progress = _krp.had_tool_progress(row["workspace_path"], run_id)
        with _kb.write_txn(conn):
            # Again under the write lock, after the kill wait: an interpreter that bound
            # meanwhile is invisible to the pid/claim CAS below. Host-local by the filter above.
            if owner_reclaim_blocked_after_kill(conn, tid, signalled=True):
                continue
            retry_status = _kb._retry_status_for_run(conn, tid)
            cur = conn.execute(
                "UPDATE tasks SET status = ?, claim_lock = NULL, "
                "claim_expires = NULL, worker_pid = NULL, worker_started_at = NULL, "
                "last_heartbeat_at = NULL "
                "WHERE id = ? AND status = 'running' "
                "  AND worker_pid = ? AND claim_lock IS ?",
                (retry_status, tid, pid, row["claim_lock"]),
            )
            if cur.rowcount == 1:
                payload = {
                    "pid": pid,
                    "elapsed_seconds": int(elapsed),
                    "limit_seconds": limit,
                    "sigkill": killed,
                    "retry_status": retry_status,
                    "stop_reason": "limit_exceeded",
                    "stop_detail": f"остановлен: лимит времени {limit} с",
                }
                run_id = _kb._end_run(
                    conn, tid, outcome="timed_out", status="timed_out",
                    error=error, metadata=payload,
                )
                _kb._append_event(conn, tid, "timed_out", payload, run_id=run_id)
                timed_out.append(tid)
        # Outside the write_txn above because ``_record_task_failure`` opens its
        # own. If the breaker trips this flips the task to ``blocked`` and emits
        # ``gave_up`` on top of the ``timed_out`` already emitted.
        if cur.rowcount == 1:
            _record_task_failure(
                conn, tid,
                error=error,
                outcome="timed_out",
                failure_limit=failure_limit,
                release_claim=False,
                end_run=False,
                event_payload_extra={
                    "pid": pid, "sigkill": killed, "retry_status": retry_status,
                    "tool_progress": tool_progress,
                },
            )
            _release_dead_card_key(tid)  # killed worker: no atexit release
            # The leader is gone and the run closed as ``timed_out``/``gave_up``; its setsid session
            # (children of this run) may still be alive holding cores. Reap the orphaned session now,
            # outside the write txn (the 10 s grace must never hold the write lock). Processes are
            # best effort — the card state above is already committed, and a reap error never rolls it back.
            _reap_orphan_session(pid, started_at, run_id=run_id, task_id=tid, signal_fn=signal_fn)
    return timed_out


# A running task with no heartbeat for this long is inactive regardless of
# ``dispatch_stale_timeout_seconds`` (spec: ">4h started + no commits in 1h").
_STALE_HEARTBEAT_GAP_SECONDS = 3600


def close_orphaned_runs_of_terminal_tasks(conn: sqlite3.Connection) -> list[int]:
    """Close ``task_runs`` rows left open on a task that is no longer running.

    Capacity is counted from run rows, not from liveness: an ``ended_at IS NULL``
    row of an archived/completed card keeps a ``kanban.max_in_progress`` slot busy
    for as long as the row exists (runs 117/118/119 of 19.11 sat a week on archived
    probe cards; ``hermes kanban reclaim`` refused them with "not running or
    unknown id", so only a hand-written UPDATE freed the slots).

    Scope is deliberately narrow: the task must not be ``running`` AND its recorded
    worker must be provably gone. A live worker is never touched, and neither is a
    task in ``running`` — that state belongs to :func:`_reclaim_dead_workers`,
    :func:`detect_stale_running` and the owner-recovery guards, which know how to
    tell our worker from a stranger's. Returns the closed run ids.
    """
    rows = conn.execute(
        "SELECT r.id AS run_id, r.task_id, r.worker_pid, r.worker_started_at, r.claim_lock, t.status "
        "FROM task_runs r JOIN tasks t ON t.id = r.task_id "
        "WHERE r.ended_at IS NULL AND t.status <> 'running'"
    ).fetchall()
    if not rows:
        return []
    host_prefix = _kb._host_prefix()
    closed: list[int] = []
    for row in rows:
        pid = _kb._opt_int(row["worker_pid"])
        if pid is not None:
            if pid == os.getpid():
                continue
            if not str(row["claim_lock"] or "").startswith(host_prefix):
                continue  # another host's worker: its own dispatcher owns the row
            if _worker_alive(pid, _kb._row_get(row, "worker_started_at")):
                continue  # a live process may still be writing: never close under it
        with _kb.write_txn(conn):
            cur = conn.execute(
                "UPDATE task_runs SET status = 'crashed', outcome = 'crashed', "
                "       summary = COALESCE(summary, 'task is no longer running'), "
                "       error = COALESCE(error, 'stale run of a task that is no longer running'), "
                "       ended_at = ?, claim_expires = NULL "
                " WHERE id = ? AND ended_at IS NULL",
                (int(time.time()), row["run_id"]),
            )
            if cur.rowcount != 1:
                continue
            _kb._append_event(
                conn, row["task_id"], "open_run_closed",
                {"run_id": int(row["run_id"]), "task_status": row["status"],
                 "reason": "run still open on a task that is no longer running"},
                run_id=int(row["run_id"]),
            )
            closed.append(int(row["run_id"]))
    return closed


def detect_stale_running(
    conn: sqlite3.Connection,
    *,
    stale_timeout_seconds: int = 0,
    signal_fn=None,
) -> list[str]:
    """Reclaim ``running`` tasks with no heartbeat progress; returns their ids.

    Stale = running longer than ``stale_timeout_seconds`` (active run's
    ``started_at``, else ``tasks.started_at``) AND ``last_heartbeat_at`` NULL or
    older than ``_STALE_HEARTBEAT_GAP_SECONDS``. Task returns to its source
    phase, run closes ``outcome='stale'``, a live host-local worker is killed.
    ``0`` disables the check; ``signal_fn`` is a test hook. Deliberately NOT
    counted via ``_record_task_failure``: an absent heartbeat is not a worker
    failure, and counting it would let long-running tasks trip the breaker.
    """
    if stale_timeout_seconds <= 0:
        return []

    now = int(time.time())
    reclaimed: list[str] = []

    rows = conn.execute(
        "SELECT t.id, t.worker_pid, t.worker_started_at, t.last_heartbeat_at, t.claim_lock, "
        "       t.workspace_path, t.current_run_id, "
        "       COALESCE(r.started_at, t.started_at) AS active_started_at "
        "FROM tasks t "
        "LEFT JOIN task_runs r ON r.id = t.current_run_id "
        "WHERE t.status = 'running'"
    ).fetchall()

    from hermes_cli.kanban_owner_recovery import owner_reclaim_blocked, owner_reclaim_blocked_after_kill
    for row in rows:
        if owner_reclaim_blocked(conn, row["id"]):
            continue
        if row["active_started_at"] is None:
            continue
        elapsed = now - (_kb._to_epoch(row["active_started_at"]) or now)  # unreadable clock: never reclaim
        if elapsed < stale_timeout_seconds:
            continue

        last_hb = _kb._to_epoch(row["last_heartbeat_at"])
        hb_age = (now - last_hb) if last_hb is not None else None
        if hb_age is not None and hb_age < _STALE_HEARTBEAT_GAP_SECONDS:
            continue

        pid = row["worker_pid"]
        tid = row["id"]
        lock = row["claim_lock"] or ""

        termination = _kb._terminate_reclaimed_worker(
            pid, lock, signal_fn=signal_fn, started_at=_kb._row_get(row, "worker_started_at"),
            stop_reason="reassigned", task_id=tid, workspace=row["workspace_path"],
            stop_detail="остановлен: нет heartbeat (перепризнание stale-карточки)",
            run_id=_kb._opt_int(_kb._row_get(row, "current_run_id")),
        )

        # Never release a claim while our own worker is still alive: that would
        # spawn a duplicate beside it. Hold the claim and retry next tick.
        if _worker_survived_termination(termination):
            _defer_reclaim_for_live_worker(
                conn, tid, lock, now, termination,
                reason="heartbeat_stale_worker_alive",
            )
            continue

        with _kb.write_txn(conn):
            # Again under the write lock, after the termination wait (see enforce_max_runtime).
            if owner_reclaim_blocked_after_kill(conn, tid, signalled=bool(termination.get("termination_attempted"))):
                continue
            retry_status = _kb._retry_status_for_run(conn, tid)
            cur = conn.execute(
                "UPDATE tasks SET status = ?, claim_lock = NULL, "
                "claim_expires = NULL, worker_pid = NULL, worker_started_at = NULL, "
                "last_heartbeat_at = NULL "
                "WHERE id = ? AND status = 'running' "
                "  AND claim_lock IS ?",
                (retry_status, tid, row["claim_lock"]),
            )
            if cur.rowcount != 1:
                continue

            payload = {
                "elapsed_seconds": int(elapsed),
                "last_heartbeat_at": _kb._opt_int(last_hb),
                "heartbeat_age_seconds": _kb._opt_int(hb_age),
                "timeout_seconds": stale_timeout_seconds,
                "pid": int(pid) if pid else None,
                "retry_status": retry_status,
                "stop_reason": "reassigned",
                "stop_detail": "остановлен: нет heartbeat (перепризнание stale-карточки)",
            }
            payload.update(termination)

            run_id = _kb._end_run(
                conn, tid,
                outcome="stale", status="stale",
                error=(
                    f"no heartbeat for {int(hb_age)}s "
                    if hb_age is not None
                    else "no heartbeat ever"
                ) + f" after {int(elapsed)}s running",
                metadata=payload,
            )
            _kb._append_event(conn, tid, "stale", payload, run_id=run_id)
            reclaimed.append(tid)
        # Outside the write_txn: the release touches the pool's own state file.
        if cur.rowcount == 1:
            _release_dead_card_key(tid)  # terminated worker: no atexit release

    return reclaimed


def reconcile_orphaned_running(conn: sqlite3.Connection) -> list[str]:
    """Requeue ``running`` cards with broken claim bookkeeping; returns their ids.

    A task ``running`` with NULL ``claim_lock``/``claim_expires`` (crash
    mid-claim, manual SQL, DB restore) is a zombie forever: ``release_stale_claims``
    needs ``claim_expires``, ``detect_crashed_workers`` needs a host-local lock +
    pid, ``detect_stale_running`` is off by default. Orphans go back to ``ready``
    with a comment, leaked run closed, ``reconciled`` event; a row with a live
    host-local PID is deferred so no duplicate spawns beside it.
    """
    now = int(time.time())
    reconciled: list[str] = []
    rows = conn.execute(
        "SELECT id, claim_lock, claim_expires, worker_pid, worker_started_at FROM tasks "
        "WHERE status = 'running' "
        "  AND (claim_lock IS NULL OR claim_expires IS NULL)"
    ).fetchall()
    from hermes_cli.kanban_owner_recovery import owner_reclaim_blocked
    for row in rows:
        if owner_reclaim_blocked(conn, row["id"]):
            continue
        tid = row["id"]
        pid = row["worker_pid"]
        if pid and _worker_alive(pid, _kb._row_get(row, "worker_started_at")):
            # Never requeue beside a live process. Retry next tick.
            _kb._log.debug(
                "kanban reconcile: task %s has broken claim bookkeeping but "
                "pid %s is alive on this host — deferring", tid, pid,
            )
            continue
        with _kb.write_txn(conn):
            if owner_reclaim_blocked(conn, tid):
                continue
            cur = conn.execute(
                "UPDATE tasks SET status = 'ready', claim_lock = NULL, "
                "claim_expires = NULL, worker_pid = NULL, worker_started_at = NULL, "
                "last_heartbeat_at = NULL "
                "WHERE id = ? AND status = 'running' "
                "  AND claim_lock IS ? AND claim_expires IS ?",
                (tid, row["claim_lock"], row["claim_expires"]),
            )
            if cur.rowcount != 1:
                continue
            payload = {
                "reason": "orphaned_running",
                "claim_lock": row["claim_lock"],
                "claim_expires": _kb._to_epoch(row["claim_expires"]),
                "worker_pid": int(pid) if pid else None,
                "now": now,
            }
            run_id = _kb._end_run(
                conn, tid,
                outcome="reclaimed", status="reclaimed",
                error="orphaned running card (broken claim bookkeeping)",
                metadata=payload,
            )
            _kb._insert_comment(
                conn, tid, "dispatcher",
                "reconciliation: card was 'running' with no valid claim "
                "(dead/gone worker) — requeued to ready",
                now,
            )
            _kb._append_event(conn, tid, "reconciled", payload, run_id=run_id)
            reconciled.append(tid)
        _kb._log.info(
            "kanban reconcile: requeued orphaned running task %s "
            "(claim_lock=%r, worker_pid=%r)", tid, row["claim_lock"], pid,
        )
    return reconciled


def _error_fingerprint(error_text: str) -> str:
    """Normalize an error message (strip PIDs, timestamps) so same-root-cause errors group."""
    fp = re.sub(r'\bpid \d+\b', 'pid N', error_text[:80])
    fp = re.sub(r'\b\d{10,}\b', '<TS>', fp)
    return fp.lower().strip()


# ~96% of "clean exit without a terminal tool call" tasks complete on a later
# run, so a protocol violation gets a bounded retry before the breaker trips.
# The budget is a violation-only STREAK (``_protocol_violation_streak``),
# independent of ``consecutive_failures``: other failure kinds neither consume
# nor extend it. Per-task ``max_retries`` overrides it.
_PROTOCOL_VIOLATION_FAILURE_LIMIT = 3

# Closed runs to walk when counting the streak; it trips at a handful anyway.
_PROTOCOL_VIOLATION_SCAN_LIMIT = 50


def _protocol_violation_streak(conn: sqlite3.Connection, task_id: str) -> int:
    """Count the task's trailing run of clean-exit protocol violations.

    Walks closed runs newest-first (including the one ``detect_crashed_workers``
    just closed). ``rate_limited`` runs are neutral and skipped (a quota wall
    says nothing about the task); any other closed run breaks the streak, so
    the budget counts ONLY protocol violations. Violations are recognized by the
    ``protocol_violation`` run-metadata marker, with the error text as fallback
    for runs recorded before the marker existed.
    """
    streak = 0
    rows = conn.execute(
        "SELECT outcome, error, metadata FROM task_runs "
        "WHERE task_id = ? AND ended_at IS NOT NULL "
        "ORDER BY id DESC LIMIT ?",
        (task_id, _PROTOCOL_VIOLATION_SCAN_LIMIT),
    ).fetchall()
    for row in rows:
        outcome = row["outcome"] or ""
        if outcome == "rate_limited":
            continue
        head = (row["error"] or "").partition(WORKER_OUTPUT_SEP)[0]  # never the worker's own words
        if outcome == "crashed" and (
                _kb._json_dict(row["metadata"]).get("protocol_violation") or "protocol violation" in head):
            streak += 1
            continue
        break
    return streak


WORKER_OUTPUT_SEP = " Worker's last output: "  # dead-worker error text: our words, then the worker's
_PROTOCOL_VIOLATION_ERROR = (
    # Worker subprocess returned 0 but its task is still ``running`` in the DB — it exited without calling
    # ``kanban_complete`` / ``kanban_block`` / ``kanban_request_review``. Overwhelmingly the work itself succeeded and only the
    # paperwork was skipped, so a retry usually completes; the corrective sentence below is surfaced to the
    # retry worker via the prior-attempt error in ``build_worker_context`` (guidance approach from #61817).
    # Keep this short: ``_record_task_failure`` caps the stored error at 500 chars and the worker's own
    # last output (``_worker_final_output``, up to 400 chars) is appended after it — a longer preamble
    # truncates away the worker's explanation, which is the part the board and the retry worker need.
    "worker exited cleanly (rc=0) without kanban_complete, kanban_block "
    "or kanban_request_review — protocol violation. "
    "If the prior run already did the work, verify it and "
    "report it via kanban_complete (or kanban_request_review); "
    "a run without a terminal kanban call counts as failed no "
    "matter what it did."
)


# Rich panel/rule chrome around the rendered response, and the CLI's own preamble lines.
_LOG_CHROME = re.compile(r"[─━═╭╮╰╯│┃┌┐└┘]+|☤\s*Hermes")


def _exit_summary_marker() -> str:
    """The CLI exit-summary header (``cli_session_mixin.show_exit_summary``), in the active language."""
    from agent.i18n import t
    return t("cli.session.exit_resume_hint")


def _log_noise_prefixes() -> tuple[str, ...]:
    from agent.i18n import t
    return ("session_id:", "Query:", t("cli.chat.initializing_agent"))


def _worker_final_output(task_id: str, board: Optional[str] = None) -> str:
    """Best-effort read of a dead worker's last printed text, for the board diagnostic.

    A ``chat -q`` worker's stdout/stderr are redirected to its per-task log
    (``_default_spawn``), so when it exits without a terminal board call the
    reason is usually sitting there: the model's own explanation of why it could
    not comply (#88603), or the rendered provider error (#46593). The reap used to
    discard it in favour of a canned message on every retry. Trims the CLI exit
    summary, rule lines and the ``session_id:`` trailer; returns "" (never raises)
    on a missing/empty log.

    ``board`` must come from the dispatching tick: ambient current-board resolution
    is wrong for every board but the one the dispatcher thread happens to call
    "current", so the log would silently not be found.
    """
    try:
        raw = _kb.read_worker_log(task_id, tail_bytes=4000, board=board)
    except Exception:
        return ""
    if not raw:
        return ""
    raw = _EXIT_TRAILER_RE.sub("", raw)
    cut = raw.rfind(_exit_summary_marker())
    if cut != -1:
        raw = raw[:cut]
    lines = []
    for ln in raw.splitlines():
        ln = _LOG_CHROME.sub("", ln).strip()
        if ln and not ln.startswith(_log_noise_prefixes()):
            lines.append(ln)
    return " ".join(lines)[-400:]


@dataclass
class _DeadWorker:
    """How ``detect_crashed_workers`` should book one dead worker."""

    kind: str
    code: Optional[int]
    error_text: str
    event_kind: str
    event_payload: dict
    protocol_violation: bool = False
    rate_limited: bool = False
    terminal_provider: bool = False
    """``KANBAN_TERMINAL_PROVIDER_EXIT_CODE``: the provider rejected the worker's
    credential/model — trips the breaker on this first occurrence."""
    host_interrupted: bool = False
    """The gateway that owned this turn stopped it for a restart/shutdown: the host's
    condition, not the card's work. Requeued WITHOUT counting a failure, like a quota wall."""
    owner_lost: bool = False
    """``KANBAN_OWNER_LOST_EXIT_CODE``: the submitter outlived its owner's silence budget. The
    owner was absent, not the work wrong — requeued WITHOUT counting a failure (OPS-15)."""
    worker_lost: bool = False
    """``KANBAN_WORKER_LOST_EXIT_CODE``: the owner lost the execution it admitted and no
    ``worker_result`` exists (a host watchdog kill, an OOM, a manual kill). A platform loss, not
    the card's fault — requeued WITHOUT counting a failure, run outcome ``interrupted`` (OPS-16)."""
    code_skew: bool = False
    """``KANBAN_CODE_SKEW_EXIT_CODE``: the worker refused to start because the checkout on disk
    speaks a different ``worker.persist`` contract than the running owner (26.11.2026). Nothing of
    the card ran and no retry can change the tree, so it is requeued WITHOUT counting a failure and
    the respawn guard spaces it until the gateway is restarted onto this checkout."""
    key_slot_wait: bool = False
    """``KANBAN_KEY_SLOT_WAIT_EXIT_CODE``: every per-card key was taken, so the worker reserved
    none and no turn ran. A CAPACITY wait, not a provider quota wall — the card is requeued without
    counting a failure and the run outcome says ``key_slot_wait`` (04.12.2026: these were booked
    ``rate_limited`` and read as an exhausted quota whose provider answered HTTP 200)."""

    persist_unacked: bool = False
    """``KANBAN_PERSIST_UNACKED_EXIT_CODE``: the turn's result is saved but its ack was lost — the
    persistence RPC could not reach the gateway owner (`owner_unavailable`) inside the
    handshake/receipt budget. A transport break, not an un-saved write, so it is requeued WITHOUT
    counting a failure and the run outcome reads ``persisted_without_ack`` (04.12.2026 waves)."""

    @property
    def run_outcome(self) -> str:
        # A rate-limited requeue is recorded as ``rate_limited`` so board history
        # doesn't show a phantom crash for a quota wall.
        if self.rate_limited:
            return "rate_limited"
        # A full key pool is capacity, not a quota wall: giving it the quota outcome is exactly
        # the masking this code fixes.
        if self.key_slot_wait:
            return "key_slot_wait"
        # An absent owner is an infrastructure requeue, not a card failure.
        if self.owner_lost:
            return "owner_lost"
        # A refused start on split code is a host condition with its own name, so a run history
        # cannot read it as the card having failed.
        if self.code_skew:
            return "code_skew"
        # A turn whose result is saved but whose ack to the owner was lost is not a card failure:
        # the work landed, only the acknowledgement is missing, so the board reads
        # ``persisted_without_ack`` instead of ``crashed``.
        if self.persist_unacked:
            return "persisted_without_ack"
        # A restart/shutdown interruption is an infrastructure requeue, not a card failure.
        # So is a lost execution: the platform dropped the attempt, the card did nothing wrong —
        # the same ``interrupted`` a gateway restart books, so the card is not read as broken.
        return "interrupted" if (self.host_interrupted or self.worker_lost) else "crashed"


# The stop causes a gateway records on a turn it ended itself (``gateway.run``'s
# ``_INTERRUPT_REASON_GATEWAY_RESTART`` / ``_INTERRUPT_REASON_GATEWAY_SHUTDOWN``, carried to the
# board as ``worker_result.interrupt_message``). A user's Stop has none of these, so only a
# host-caused interruption is exempt from the failure budget.
_HOST_INTERRUPT_MARKERS = ("gateway restarting", "gateway shutting down")


def _host_interrupt_cause(interrupt_message) -> bool:
    """True when *interrupt_message* names a gateway restart/shutdown as the stop cause."""
    text = str(interrupt_message or "").strip().lower()
    return any(marker in text for marker in _HOST_INTERRUPT_MARKERS)



def _classify_dead_worker(
    pid: int, claimer: Optional[str], exit_code=None, *, task_id: Optional[str] = None,
    board: Optional[str] = None, interrupt_message=None,
) -> _DeadWorker:
    """Map a dead worker's reaped exit status to its reclaim bookkeeping.

    A clean exit or a crash carries the worker's own last output (``worker_output``
    in the event payload, appended to the error text) so the board and the retry
    worker see WHY instead of a bare label; a rate-limited requeue does not need it.
    """
    dead = _classify_dead_worker_exit(pid, claimer, exit_code, task_id=task_id, board=board)
    if _host_interrupt_cause(interrupt_message):
        # The owning gateway stopped this turn for its restart/shutdown. Nothing about the
        # card's work failed, so requeue it with no failure counted — exactly like a quota
        # wall: any restart of the gateway would otherwise block every running card.
        cause = str(interrupt_message)[:200]
        return _DeadWorker(
            dead.kind, dead.code,
            f"pid {pid} interrupted by its gateway ({cause}) — requeued without counting a failure",
            "interrupted",
            {"pid": pid, "claimer": claimer, "exit_code": dead.code,
             "interrupt_message": cause, "host_interrupted": True},
            host_interrupted=True,
        )
    if task_id and not dead.rate_limited:
        worker_output = _worker_final_output(task_id, board=board)
        if worker_output:
            dead.error_text += f"{WORKER_OUTPUT_SEP}{worker_output!r}"
            dead.event_payload["worker_output"] = worker_output
    return dead


def _classify_dead_worker_exit(
    pid: int,
    claimer: Optional[str],
    exit_code=None,
    *,
    task_id: Optional[str] = None,
    board: Optional[str] = None,
) -> _DeadWorker:
    """Exit status -> reclaim bookkeeping, before the worker's own words are folded in.

    ``exit_code`` is the authority's exact-run result for a managed worker (a child of the
    profile owner, never of this dispatcher, so it cannot be reaped here). Otherwise the reap
    registry only knows children of THIS process; a per-tick dispatcher reads the exit trailer
    the worker left in its log instead, so the same death gets the same booking (protocol
    violation / rate-limit requeue / crash) as under the gateway-embedded dispatcher. A worker
    that never reached its exit epilogue (killed, OOM) leaves no trailer and stays a plain crash.
    """
    kind, code = _classify_worker_exit(pid)
    if exit_code is not None:
        kind, code = _exit_code_kind(int(exit_code))
    elif kind == "unknown" and task_id:
        logged = _worker_log_exit_code(task_id, board=board)
        if logged is not None:
            kind, code = _exit_code_kind(logged)
    if kind == "clean_exit":
        # rc=0 while still ``running``: usually the work succeeded and only the
        # paperwork was skipped; the corrective sentence reaches the retry
        # worker via ``build_worker_context``.
        return _DeadWorker(
            kind, code, _PROTOCOL_VIOLATION_ERROR, "protocol_violation",
            # ``protocol_violation`` is the durable marker for
            # _protocol_violation_streak: _end_run copies this payload into the
            # run metadata.
            {"pid": pid, "claimer": claimer, "exit_code": code, "protocol_violation": True},
            protocol_violation=True,
        )
    if kind == "rate_limited":
        # Quota wall — NOT a task failure. Release to the source phase and do
        # NOT count a failure so a long quota window can't trip the breaker.
        return _DeadWorker(
            kind, code,
            f"pid {pid} exited rate-limited (quota wall) — requeued without counting a failure",
            "rate_limited",
            {"pid": pid, "claimer": claimer, "exit_code": code},
            rate_limited=True,
        )
    if kind == "key_slot_wait":
        # Every per-card key was taken. The card never started, so this is a WAIT for capacity,
        # not a failure and not a quota wall: no attempt is charged, and the text names the pool
        # (the word "quota" must stay out of it — ``_RESPAWN_BLOCKER_RE`` would park the card in
        # ``blocker_auth`` on the strength of a capacity wait).
        return _DeadWorker(
            kind, code,
            f"pid {pid} waited for a free card key (the per-card key pool was full) — "
            "no free card key slot; requeued without counting a failure",
            "key_slot_wait",
            {"pid": pid, "claimer": claimer, "exit_code": code, "key_slot_wait": True,
             "reason": "no_free_card_key_slot"},
            key_slot_wait=True,
        )
    if kind == "terminal_provider":
        # The worker classified its own provider failure as unhealable (credential
        # revoked, model gone): every further spawn would hit the same wall, so
        # ``_account_crashes`` trips the breaker now instead of after ``failure_limit``.
        return _DeadWorker(
            kind, code,
            f"pid {pid} exited on a terminal provider error (exit {code}): the provider rejected "
            "this profile's credential or model — fix the configuration, then unblock.",
            "crashed",
            {"pid": pid, "claimer": claimer, "exit_kind": kind, "exit_code": code, "terminal_provider": True},
            terminal_provider=True,
        )
    if kind == "owner_lost":
        # The owner stayed silent past the submitter's >=10 min budget (OPS-15). The gateway was
        # absent, not the card's work wrong — requeue silently, exactly like a quota wall.
        return _DeadWorker(
            kind, code,
            f"pid {pid} outlived its owner's silence budget (exit {code}) — requeued without "
            "counting a failure",
            "owner_lost",
            {"pid": pid, "claimer": claimer, "exit_kind": kind, "exit_code": code},
            owner_lost=True,
        )
    if kind == "worker_lost":
        # The owner lost the execution it admitted and no worker_result exists (OPS-16): a host
        # watchdog kill, an OOM or a manual kill dropped the attempt mid-flight. The platform lost
        # it — the card's work did not fail — so requeue without charging, and book the run as
        # ``interrupted`` so the board reads a platform condition, not a broken card.
        return _DeadWorker(
            kind, code,
            f"pid {pid} lost its execution on the owner (exit {code}) — the platform dropped this "
            "attempt with no recorded result; requeued without counting a failure",
            "interrupted",
            {"pid": pid, "claimer": claimer, "exit_kind": kind, "exit_code": code},
            worker_lost=True,
        )
    if kind == "code_skew":
        # The gate refused before its first dial: the checkout on disk cannot speak the running
        # owner's ``worker.persist`` contract (26.11.2026 — a new agent's ``usage.main`` met an old
        # gateway's ``invalid_params`` and every turn died ~60 s in). Nothing of the card ran and
        # retrying cannot change the tree, so requeue WITHOUT counting a failure, name both commits
        # and the one fix, and let the respawn guard space the retries until the gateway restarts.
        return _DeadWorker(
            kind, code,
            f"pid {pid} refused to start (exit {code}): the code on disk is not the code the running "
            "gateway serves, so its persistence RPCs would be rejected — restart the gateway onto "
            "this checkout (`hermes gateway restart`) or move the checkout back to the gateway's "
            "commit; requeued without counting a failure",
            "code_skew",
            {"pid": pid, "claimer": claimer, "exit_kind": kind, "exit_code": code, "code_skew": True},
            code_skew=True,
        )
    if kind == "persist_unacked":
        # The turn's result is saved but the ack to the owner was lost (04.12.2026 waves): the
        # persistence RPC could not reach the gateway owner inside the handshake/receipt budget.
        # A transport break, not an un-saved write, so requeue WITHOUT counting a failure and book
        # the run ``persisted_without_ack`` — it is not a card crash.
        return _DeadWorker(
            kind, code,
            f"pid {pid} closed its turn with the result saved but no ack from the owner (exit {code}) "
            "— the gateway was unreachable for the persistence ack; requeued without counting a "
            "failure",
            "persist_unacked",
            {"pid": pid, "claimer": claimer, "exit_kind": kind, "exit_code": code, "persist_unacked": True},
            persist_unacked=True,
        )
    if kind == "nonzero_exit":
        error_text = f"pid {pid} exited with code {code}"
    elif kind == "signaled":
        error_text = f"pid {pid} killed by signal {code}"
    else:
        error_text = f"pid {pid} not alive"
    event_payload = {"pid": pid, "claimer": claimer}
    if code is not None and kind != "unknown":
        event_payload["exit_kind"] = kind
        event_payload["exit_code"] = code
    return _DeadWorker(kind, code, error_text, "crashed", event_payload)


@dataclass
class _CrashSweep:
    """Everything ``detect_crashed_workers`` collects inside its reclaim txn."""

    crashed: list[str] = field(default_factory=list)
    rate_limited: list[str] = field(default_factory=list)
    key_slot_wait: list[str] = field(default_factory=list)
    # ``(task_id, pid, claimer, dead_worker)``: accounted after the txn via
    # ``_record_task_failure`` (needs its own write_txn).
    crash_details: list[tuple[str, int, str, _DeadWorker]] = field(default_factory=list)
    # Worker-exit observer payloads, fired only after every reclaim/accounting
    # txn has committed.
    exited_hook_payloads: list[dict] = field(default_factory=list)
    # ``(pid, started_at, run_id, task_id)`` of host-local released crashes whose setsid
    # session may hold orphaned children; reaped AFTER the reclaim txn (best effort).
    reap_targets: list[tuple[int, Any, Optional[int], str]] = field(default_factory=list)


def _reclaim_dead_workers(conn: sqlite3.Connection, board: Optional[str] = None) -> _CrashSweep:
    """Release every host-local ``running`` task whose worker PID is dead."""
    sweep = _CrashSweep()
    with _kb.write_txn(conn):
        rows = conn.execute(
            "SELECT id, worker_pid, worker_started_at, claim_lock, started_at, assignee "
            "FROM tasks "
            "WHERE status = 'running' AND worker_pid IS NOT NULL"
        ).fetchall()
        host_prefix = _kb._host_prefix()
        from hermes_cli.kanban_owner_recovery import (
            apply_attempt_note, managed_run_exit_code, managed_run_interrupt_cause, owner_reclaim_blocked,
        )
        for row in rows:
            lock = row["claim_lock"] or ""
            if not lock.startswith(host_prefix):
                continue
            # Launch-window grace so a freshly-spawned worker isn't reclaimed
            # before its PID is visible on /proc.
            started_at = _kb._to_epoch(_kb._row_get(row, "started_at"))
            if started_at is not None and time.time() - started_at < _kb._resolve_crash_grace_seconds():
                continue
            if _worker_alive(row["worker_pid"], _kb._row_get(row, "worker_started_at")):
                continue
            # An ambiguous receipt holds the card while the attempt may still run; once nothing
            # can be executing it (a dead bound interpreter, or a run that never bound one): crash.
            if owner_reclaim_blocked(conn, row["id"], crash_sweep=True):
                continue

            pid = int(row["worker_pid"])
            # A managed run's authority-recorded exit (its bound interpreter's, under this claim).
            exit_code = managed_run_exit_code(conn, row["id"], pid, row["claim_lock"])
            interrupt_cause = managed_run_interrupt_cause(conn, row["id"], pid, row["claim_lock"])
            dead = _classify_dead_worker(pid, row["claim_lock"], exit_code, task_id=row["id"], board=board,
                                         interrupt_message=interrupt_cause)
            apply_attempt_note(conn, row["id"], pid, dead)
            retry_status = _kb._retry_status_for_run(conn, row["id"])
            dead.event_payload["retry_status"] = retry_status
            cur = conn.execute(
                "UPDATE tasks SET status = ?, claim_lock = NULL, "
                "claim_expires = NULL, worker_pid = NULL, worker_started_at = NULL "
                "WHERE id = ? AND status = 'running' "
                "  AND worker_pid = ? AND claim_lock IS ?",
                (retry_status, row["id"], pid, row["claim_lock"]),
            )
            if cur.rowcount != 1:
                continue
            run_id = _kb._end_run(
                conn, row["id"],
                outcome=dead.run_outcome, status=dead.run_outcome,
                error=dead.error_text,
                metadata=dict(dead.event_payload),
            )
            _kb._append_event(conn, row["id"], dead.event_kind, dead.event_payload, run_id=run_id)
            sweep.exited_hook_payloads.append({
                "task_id": row["id"],
                "assignee": row["assignee"],
                "run_id": run_id,
                "worker_pid": pid,
                "exit_kind": dead.kind,
                "exit_code": dead.code,
                "outcome": dead.run_outcome,
                "retry_status": retry_status,
            })
            # The worker is dead; its setsid session (children of this run) may still be alive.
            # Collected here for a post-txn reap so the 10 s grace sleep never holds the write lock.
            sweep.reap_targets.append((pid, _kb._row_get(row, "worker_started_at"), run_id, row["id"]))
            if dead.rate_limited or dead.protocol_violation or dead.host_interrupted or dead.owner_lost \
                    or dead.worker_lost or dead.code_skew or dead.key_slot_wait or dead.persist_unacked:
                # Stamp last_failure_error WITHOUT touching ``consecutive_failures``:
                # a rate-limited requeue must show ``check_respawn_guard`` a quota
                # blocker; a below-budget protocol violation never reaches
                # ``_record_task_failure`` (which stamps this column), yet the
                # board UI and retry worker need the corrective message. A host
                # interruption (gateway restart/shutdown) is the host's condition,
                # not the card's, so it must not spend the failure budget either.
                conn.execute(
                    "UPDATE tasks SET last_failure_error = ? WHERE id = ?",
                    (dead.error_text[:500], row["id"]),
                )
            if dead.rate_limited:
                sweep.rate_limited.append(row["id"])
            elif dead.key_slot_wait:
                # Capacity wait: released to ``ready`` like a quota wall, but under its own
                # bucket so the tick log and the board say "no free card key", not "quota".
                sweep.key_slot_wait.append(row["id"])
            elif dead.persist_unacked:
                # The result is saved but its ack was lost (04.12.2026 waves): a transport break, not
                # a card crash. Requeued with no failure counted and released like a rate-limited key;
                # ``_account_crashes`` never sees it (its ``persist_unacked`` early-continue), so the
                # run stays ``persisted_without_ack`` instead of ``crashed``.
                sweep.rate_limited.append(row["id"])
            else:
                sweep.crashed.append(row["id"])
                sweep.crash_details.append((row["id"], pid, row["claim_lock"], dead))
    return sweep


def _account_crashes(conn: sqlite3.Connection, crash_details: list, *,
                     failure_limit: int = DEFAULT_FAILURE_LIMIT) -> list[str]:
    """Count each crash against the breaker; returns the task ids it tripped.

    Protocol violations get a BOUNDED violation-only budget independent of
    ``consecutive_failures`` (per-task ``max_retries`` takes precedence);
    systemic same-error crashes (>= 3 identical fingerprints this tick) and
    terminal provider errors (credential revoked, model gone — a retry cannot
    heal them) trip immediately. ``failure_limit`` carries ``kanban.failure_limit``
    here from ``_run_reclaim_phase``; without it the crash path booked the default.
    """
    auto_blocked: list[str] = []
    fp_counts: dict[str, int] = {}
    for _, _, _, dead in crash_details:
        if dead.host_interrupted or dead.owner_lost or dead.worker_lost or dead.code_skew or dead.persist_unacked:
            continue  # a host-caused requeue is not evidence of a systemic card fault
        fp = _error_fingerprint(dead.error_text)
        fp_counts[fp] = fp_counts.get(fp, 0) + 1
    for tid, pid, claimer, dead in crash_details:
        error_text = dead.error_text
        if dead.host_interrupted:
            # The owning gateway stopped this turn for a restart/shutdown: the host's
            # condition, not the card's work. Already requeued above with no failure
            # counted, so it must not consume the unified budget or trip the breaker —
            # otherwise every gateway restart blocks every running card (OPS-12).
            continue
        if dead.owner_lost:
            # The owner was silent past the submitter's budget (OPS-15): already requeued with
            # no failure counted, and an absent host is not evidence of a card fault.
            continue
        if dead.worker_lost:
            # The platform lost the attempt's execution (OPS-16): already requeued with no failure
            # counted. A dropped execution is an infrastructure condition, never a card fault.
            continue
        if dead.code_skew:
            # The gate refused before anything ran (26.11.2026): the tree cannot change by retrying,
            # so a failure counter here would only block five cards for one host condition. Already
            # requeued with no failure counted; ``check_respawn_guard`` spaces the attempts.
            continue
        if dead.persist_unacked:
            # The result is saved, only the ack was lost (04.12.2026 waves): a transport break, not
            # a card fault. Already requeued with no failure counted; a failure counter here would
            # only block many cards for one gateway stall.
            continue
        if dead.protocol_violation:
            streak = _protocol_violation_streak(conn, tid)
            trow = conn.execute("SELECT max_retries FROM tasks WHERE id = ?", (tid,)).fetchone()
            if trow is None:
                continue  # task deleted mid-loop
            task_override = _kb._row_get(trow, "max_retries")
            violation_limit = (
                int(task_override) if task_override is not None else _PROTOCOL_VIOLATION_FAILURE_LIMIT
            )
            if streak < violation_limit:
                # Below budget: already back at ``ready`` with the error stamped.
                # No ``_record_task_failure`` — must not consume the unified budget.
                continue
            # ``force_trip``: the decision (incl. per-task ``max_retries``) was
            # already made against the violation streak above.
            tripped = _record_task_failure(
                conn, tid,
                error=error_text,
                outcome="crashed",
                failure_limit=violation_limit,
                force_trip=True,
                release_claim=False,
                end_run=False,
                event_payload_extra={
                    "pid": pid,
                    "claimer": claimer,
                    "protocol_violations": streak,
                    "protocol_violation_limit": violation_limit,
                },
            )
        elif dead.terminal_provider:
            # A retry cannot heal a revoked credential or a missing model, so
            # the whole ``failure_limit`` budget would be spent on identical
            # failures. ``force_trip`` blocks now, sticky: ``recompute_ready``
            # must not auto-resume it before the operator fixes the provider.
            tripped = _record_task_failure(
                conn, tid,
                error=error_text,
                outcome="crashed",
                failure_limit=failure_limit,
                force_trip=True,
                release_claim=False,
                end_run=False,
                event_payload_extra={"pid": pid, "claimer": claimer, "terminal_provider": True},
            )
        else:
            is_systemic = fp_counts.get(_error_fingerprint(error_text), 0) >= 3
            extra = {"pid": pid, "claimer": claimer}
            if is_systemic:
                # Trips at 1, below any ``failure_limit``: hold it for an operator.
                extra["sticky"] = True
            tripped = _record_task_failure(
                conn, tid,
                error=error_text,
                outcome="crashed",
                failure_limit=1 if is_systemic else failure_limit,
                release_claim=False,
                end_run=False,
                event_payload_extra=extra,
            )
        if tripped:
            auto_blocked.append(tid)
    return auto_blocked


def detect_crashed_workers(conn: sqlite3.Connection, board: Optional[str] = None, *,
                           failure_limit: int = DEFAULT_FAILURE_LIMIT) -> list[str]:
    """Reclaim ``running`` tasks whose worker PID is no longer alive.

    Restores the source phase immediately (no waiting for the claim TTL), for
    tasks claimed by *this host* only — other hosts' PIDs are meaningless.
    Clean exit while ``running`` is a protocol violation with a bounded
    violation-only retry budget; ``KANBAN_RATE_LIMIT_EXIT_CODE`` is a quota
    wall, released WITHOUT counting a failure and surfaced via the
    ``_last_rate_limited`` attribute (the return stays crashed-only).
    """
    sweep = _reclaim_dead_workers(conn, board=board)
    for tid in (*sweep.crashed, *sweep.rate_limited, *sweep.key_slot_wait):  # dead: no exit release
        _release_dead_card_key(tid)
    # Processes are best effort and separable from the card state committed above: reap each
    # dead worker's orphaned session (no 10 s grace inside the reclaim txn).
    for reap_pid, reap_start, reap_run, reap_task in sweep.reap_targets:
        with contextlib.suppress(Exception):
            _reap_orphan_session(reap_pid, reap_start, run_id=reap_run, task_id=reap_task)
    # Outside the main txn: account each crash and maybe trip the breaker.
    auto_blocked = (
        _account_crashes(conn, sweep.crash_details, failure_limit=failure_limit)
        if sweep.crash_details else []
    )
    # Side-channel attributes keep the public ``list[str]`` return stable;
    # ``dispatch_once`` reads them to populate ``DispatchResult``. Rate-limited
    # requeues did NOT count a failure and are NOT crashes.
    detect_crashed_workers._last_auto_blocked = auto_blocked  # type: ignore[attr-defined]
    detect_crashed_workers._last_rate_limited = sweep.rate_limited  # type: ignore[attr-defined]
    detect_crashed_workers._last_key_slot_wait = sweep.key_slot_wait  # type: ignore[attr-defined]
    # Fired only now, after the reclaim txn AND breaker accounting have
    # committed, so subscribers always observe fully durable board state.
    if sweep.exited_hook_payloads and _kb._kanban_observer_consumed("on_kanban_worker_exited"):
        _board = _kb.get_current_board()
        for hook_fields in sweep.exited_hook_payloads:
            hook_fields = dict(hook_fields)
            _kb._fire_kanban_lifecycle_hook(
                # Kanban worker-lifecycle, task-mutation, and dispatcher-tick observers (RFC #58548,
                # accepted as the design basis in the #64231 batch disposition; on_kanban_dispatch_tick is
                # the re-port of PR #56066). All five are observers only: return values are ignored, and
                # every fire site is fully best-effort, so a broken callback can never break dispatch or a
                # task mutation. Cost rule: every call site short-circuits on has_hook(), so when nothing
                # subscribes no payload is built and the hot paths (each dispatcher tick, each task write)
                # pay one dict probe. WHICH PROCESS: worker spawn/exit/stale-claim and the dispatch tick
                # fire in the DISPATCHER process (gateway-embedded dispatcher or ``hermes kanban
                # dispatch``); on_kanban_task_updated fires in whichever process committed the mutation
                # (CLI, worker, or the gateway-embedded dashboard API). Common kwargs (task-scoped hooks):
                # task_id: str, profile_name: str, board: str | None, assignee: str | None, run_id: int |
                # None. on_kanban_worker_spawned fires after ``spawn_fn`` returns AND the worker PID (when
                # one was reported) is durably persisted, per the RFC timing contract; like
                # kanban_task_claimed it runs inside the board's dispatch lock, so callbacks must stay fast.
                # Adds: worker_pid: int | None, workspace_path: str. Privacy: workspace_path is a filesystem
                # path and may reveal project layout or usernames.
                "on_kanban_worker_exited",
                hook_fields.pop("task_id"),
                board=_board,
                **hook_fields,
            )
    return sweep.crashed


# Measure 9.1 (t_57495f72): a failed or timed-out run must not be silent. These
# outcomes (the ``failed`` family: worker crash, spawn refusal, runtime wall)
# emit one ``failure_escalated`` event per card per hour; the notifier turns it
# into a single human-channel ping «выполнено X, сбой Y, следующий шаг Z».
# ``reclaimed`` is deliberately absent: a stale-claim reclaim is a reclaim of a
# possibly-live worker, not a verdict on the card.
_ESCALATION_OUTCOMES = frozenset({"timed_out", "crashed", "spawn_failed"})
_ESCALATION_DEDUP_SECONDS = 3600


def _escalate_run_failure(
    conn: sqlite3.Connection, task_id: str, *, outcome: str, error: str,
    failures: int, next_step: str, now: Optional[int] = None,
) -> None:
    """Write the deduplicated ``failure_escalated`` event inside the caller's txn.

    One event per card per ``_ESCALATION_DEDUP_SECONDS``: the dedup reads the
    event log itself (no new column, no new lock), so a burst of crashes inside
    one hour escalates exactly once. The payload stays machine-readable — the
    notifier renders the human sentence through i18n — carrying how many runs
    completed (X), what failed (Y) and what the dispatcher will do next (Z).
    """
    if outcome not in _ESCALATION_OUTCOMES:
        return
    now = int(time.time()) if now is None else int(now)
    if conn.execute(
        "SELECT 1 FROM task_events WHERE task_id = ? AND kind = 'failure_escalated' "
        "AND created_at > ? LIMIT 1",
        (task_id, now - _ESCALATION_DEDUP_SECONDS),
    ).fetchone():
        return
    done = conn.execute(
        "SELECT COUNT(*) FROM task_runs WHERE task_id = ? AND outcome = 'completed'",
        (task_id,),
    ).fetchone()[0]
    _kb._append_event(conn, task_id, "failure_escalated", {
        "done": int(done), "outcome": outcome, "failures": int(failures),
        "error": error, "next_step": next_step,
    })


def _record_task_failure(
    conn: sqlite3.Connection,
    task_id: str,
    error: str,
    *,
    outcome: str,
    failure_limit: int | None = None,
    force_trip: bool = False,
    release_claim: bool = False,
    end_run: bool = False,
    event_payload_extra: Optional[dict] = None,
    infrastructure: bool = False,
) -> bool:
    """Record a non-success outcome and maybe trip the circuit breaker; every
    non-success path funnels through here so ``consecutive_failures`` stays
    consistent. Returns True when the task was auto-blocked.

    ``release_claim=True, end_run=True``: spawn-failure path (task still
    running with an open run — restore source phase or ``blocked``, release
    claim, close run). Both False: timeout/crash path (caller already restored
    the phase and closed the run; only the counter moves, a trip flips to
    ``blocked`` + ``gave_up``). Threshold: per-task ``max_retries`` >
    ``failure_limit`` > ``DEFAULT_FAILURE_LIMIT``. ``force_trip`` trips
    unconditionally (caller applied its own bounded-retry policy).

    ``infrastructure=True``: the host refused the spawn (no restart-safe scope,
    #114720) — nothing about the card ran, so the run and event are recorded
    with ``infrastructure: true`` but ``consecutive_failures`` is left alone and
    the breaker never trips; the card stays retryable and
    :func:`check_respawn_guard` spaces the retries.
    """
    if failure_limit is None:
        failure_limit = DEFAULT_FAILURE_LIMIT
    error = error[:500]
    with _kb.write_txn(conn):
        row = conn.execute(
            "SELECT consecutive_failures, status, max_retries, current_run_id "
            "FROM tasks WHERE id = ?", (task_id,),
        ).fetchone()
        if row is None:
            return False
        # A card that already reached a terminal status is nobody's failure. The caller can
        # arrive late (a worker that kept burning iterations after its own `kanban_complete`,
        # a timeout sweep that raced the handoff): counting it would raise
        # `consecutive_failures` on a closed card and emit a `timed_out` event on top of the
        # real `completed`, which the notifier then pings to the owner's chat as an alarm.
        # Nothing about such a run is actionable, so touch neither the row nor the event log.
        if str(row["status"] or "") in ("done", "archived"):
            _kb._log.debug(
                "kanban dispatch: ignoring %s accounting for %s — card is already %s",
                outcome, task_id, row["status"],
            )
            return False
        retry_status = (
            _kb._retry_status_for_run(conn, task_id, row["current_run_id"])
            if release_claim
            else ("review" if row["status"] == "review" else "ready")
        )
        failures = int(row["consecutive_failures"]) + (0 if infrastructure else 1)

        # Per-task override wins over caller-supplied and default thresholds.
        task_override = _kb._row_get(row, "max_retries")
        if task_override is not None:
            effective_limit, limit_source = int(task_override), "task"
        else:
            effective_limit, limit_source = int(failure_limit), "dispatcher"

        if infrastructure or not (force_trip or failures >= effective_limit):
            if release_claim:
                # Spawn path: restore the claimed source phase + clear claim.
                conn.execute(
                    "UPDATE tasks SET status = ?, claim_lock = NULL, "
                    "claim_expires = NULL, worker_pid = NULL, worker_started_at = NULL, "
                    "consecutive_failures = ?, last_failure_error = ? "
                    "WHERE id = ? AND status = 'running'",
                    (retry_status, failures, error, task_id),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET consecutive_failures = ?, "
                    "last_failure_error = ? WHERE id = ?",
                    (failures, error, task_id),
                )
            # Timeout/crash path's caller already emitted its own event.
            if end_run:
                detail = {"failures": failures, "retry_status": retry_status}
                if infrastructure:
                    detail["infrastructure"] = True
                # The caller's own facts (a budget stop's counters and the "work is in
                # commit X, Y still open" note) belong on the event the board reads,
                # not only on the trip path — a card that stops once and retries never
                # reaches that branch, and its stop would read as a bare counter bump.
                if event_payload_extra:
                    detail.update(event_payload_extra)
                run_id = _kb._end_run(
                    conn, task_id, outcome=outcome, status=outcome, error=error, metadata=detail,
                )
                _kb._append_event(conn, task_id, outcome, {"error": error, **detail}, run_id=run_id)
            if not infrastructure:
                _escalate_run_failure(
                    conn, task_id, outcome=outcome, error=error,
                    failures=failures, next_step="retry",
                )
            return False

        # Spawn path (release_claim) is still running and also clears claim
        # state; the timeout/crash path already did. An exhausted counter is NOT
        # automatically a human's problem: a card-internal cause continues the
        # card, and a second burn splits it (kanban_auto_continue).
        plan = _kac.plan_for_trip(
            conn, task_id,
            outcome=outcome,
            extra=event_payload_extra,
            failures=failures,
            effective_limit=effective_limit,
            limit_source=limit_source,
            force_trip=force_trip,
            retry_status=retry_status,
        )
        tripped = _kac.apply_trip(
            conn, task_id, plan,
            outcome=outcome, error=error, failures=failures,
            effective_limit=effective_limit, limit_source=limit_source,
            retry_status=retry_status, release_claim=release_claim, end_run=end_run,
            extra=event_payload_extra, sticky=force_trip,
        )
        if not infrastructure:
            _escalate_run_failure(
                conn, task_id, outcome=outcome, error=error, failures=failures,
                next_step="blocked" if tripped else "continued",
            )
        return tripped


def _set_worker_pid(conn: sqlite3.Connection, task_id: str, pid: int, *, run_id=None, claim_lock=None) -> None:
    """Publish the launcher only while this claim has no executing worker yet, together with its
    restart-stable fingerprint (``_process_fingerprint``); the ``spawned`` event carries both. The
    fingerprint is what lets every later liveness/kill decision tell OUR worker from a process that
    recycled the PID after a reboot. A failed capture is persisted as ``UNVERIFIED_WORKER_FINGERPRINT``,
    never NULL: NULL is the legacy pre-fingerprint row whose bare-PID kill authority a new spawn must
    not inherit."""
    started_at = _process_fingerprint(int(pid)) or UNVERIFIED_WORKER_FINGERPRINT
    with _kb.write_txn(conn):
        if run_id is None:
            run_id = _kb._current_run_id(conn, task_id)
        cur = conn.execute(
            "UPDATE tasks SET worker_pid = ?, worker_started_at = ? WHERE id = ? AND status = 'running' "
            "AND current_run_id IS ? AND worker_pid IS NULL "
            "AND (? IS NULL OR claim_lock = ?)",
            (int(pid), started_at, task_id, run_id, claim_lock, claim_lock))
        if cur.rowcount:
            conn.execute("UPDATE task_runs SET worker_pid = ?, worker_started_at = ? WHERE id = ?",
                         (int(pid), started_at, run_id))
        _kb._append_event(conn, task_id, "spawned", {"pid": int(pid), "started_at": started_at}, run_id=run_id)
        # Мера 13 «родитель = данные»: the hand-off of the card's data_refs into the
        # worker context is recorded per run so the fact of delivery is auditable
        # (the context block itself is rendered by ``build_worker_context``). A card
        # without refs writes nothing — no event, no behaviour change.
        _refs_row = conn.execute("SELECT data_refs FROM tasks WHERE id = ?", (task_id,)).fetchone()
        _refs = _kb._json_or(_refs_row["data_refs"] if _refs_row else None)
        if isinstance(_refs, list) and _refs:
            _kb._append_event(
                conn, task_id, "data_refs_delivered",
                {"paths": [str(p) for p in _refs], "count": len(_refs)}, run_id=run_id,
            )


def adopt_worker_pid(conn: sqlite3.Connection, task_id: str, run_id: int, pid: int) -> bool:
    """Worker-side half of ``_set_worker_pid``, run by the worker before its first model call.

    A dispatcher killed between spawning the worker and ``_set_worker_pid`` leaves the run with no
    pid: no liveness check can see the worker, so a TTL expiry reclaims the card and spawns a second
    worker beside it. The worker fills the missing pid itself (``worker_registered``). False when
    ``run_id`` is no longer the card's live run: the card was reclaimed before this worker got here,
    and it must exit without working it."""
    started_at = _process_fingerprint(int(pid)) or UNVERIFIED_WORKER_FINGERPRINT
    with _kb.write_txn(conn):
        row = conn.execute("SELECT status, current_run_id, worker_pid, claim_lock FROM tasks WHERE id = ?",
                           (task_id,)).fetchone()
        if row is None or row["status"] != "running" or row["current_run_id"] != int(run_id):
            return False
        # Liveness checks are host-local: a pid from another host (or pid namespace) proves nothing here.
        if row["worker_pid"] is None and (row["claim_lock"] or "").startswith(_kb._host_prefix()):
            conn.execute("UPDATE tasks SET worker_pid = ?, worker_started_at = ? WHERE id = ?",
                         (int(pid), started_at, task_id))
            conn.execute("UPDATE task_runs SET worker_pid = ?, worker_started_at = ? WHERE id = ?",
                         (int(pid), started_at, int(run_id)))
            _kb._append_event(conn, task_id, "worker_registered", {"pid": int(pid), "started_at": started_at},
                              run_id=int(run_id))
    return True


# Same throttle as ``_kbcap.note_capacity_wait``: one ``worktree_ceiling_wait`` line per
# window, so a full ceiling does not bury the journal with a line per card per tick.
_WORKTREE_CEILING_WAIT_INTERVAL_SECONDS = 600


def _defer_for_worktree_capacity(
    conn: sqlite3.Connection, task_id: str, reason: str, run_id: Optional[int] = None,
) -> None:
    """Return a claimed card to its queue phase on a *capacity wait*.

    Worktree provisioning is deferred (ceiling reached or disk low) — a
    scheduler-level bound, not a card defect. The card's claim is released, its
    run is closed with a neutral outcome, ``consecutive_failures`` is left
    unchanged and ``last_failure_error`` untouched, and a ``worktree_ceiling_wait``
    event names the reason on the card so ``hermes kanban tail`` shows why it
    stayed ``ready``. The next tick re-claims and re-attempts it.
    """
    retry_status = _kb._retry_status_for_run(conn, task_id, run_id)
    park_until = _kbw.worktree_capacity_park_target(int(time.time()))
    with _kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status = ?, claim_lock = NULL, claim_expires = NULL, "
            "worker_pid = NULL, worker_started_at = NULL "
            "WHERE id = ? AND status = 'running'",
            (retry_status, task_id),
        )
        _kb._end_run(conn, task_id, outcome="worktree_wait", status=retry_status,
                     error=None, metadata={"reason": reason})
        last = conn.execute(
            "SELECT created_at FROM task_events WHERE task_id = ? "
            "AND kind = 'worktree_ceiling_wait' ORDER BY id DESC LIMIT 1", (task_id,),
        ).fetchone()
        if last is None or int(time.time()) - int(last["created_at"] or 0) >= _WORKTREE_CEILING_WAIT_INTERVAL_SECONDS:
            _kb._append_event(
                conn, task_id, "worktree_ceiling_wait",
                {"reason": reason, "retry_status": retry_status},
            )
        # Backpressure/parking floor: while it is set (future epoch) ``_lane_rows`` skips the card,
        # so a saturated ceiling does not re-claim the same cards on the next tick. 0 = parking off.
        if park_until:
            conn.execute(
                "UPDATE tasks SET worktree_wait_until = ? WHERE id = ?",
                (park_until, task_id),
            )


def _clear_failure_counter(conn: sqlite3.Connection, task_id: str) -> None:
    """Reset the unified consecutive-failures counter.

    Called from ``complete_task`` on success. NOT called on spawn success: a
    spawn proves the worker could start, not that the run will succeed, so
    timeouts and crashes must accumulate across spawn boundaries.
    """
    with _kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET consecutive_failures = 0, "
            "last_failure_error = NULL WHERE id = ?",
            (task_id,),
        )


def check_respawn_guard(
    conn: sqlite3.Connection, task_id: str, *, lane: str = "ready",
) -> Optional[str]:
    """Return a guard reason if ``task_id`` should NOT be re-spawned, else None.

    Called per ready/review row before any claim attempt. Priority order:
    ``"infrastructure_cooldown"`` (latest run is a ``spawn_failed`` the host
    refused — no restart-safe scope — within the cooldown; never counted),
    ``"rate_limit_cooldown"`` (latest run ``rate_limited`` within the cooldown;
    checked BEFORE ``blocker_auth`` because the requeue stamps a quota-flavored
    ``last_failure_error`` that would otherwise park the task forever — that
    path never increments ``consecutive_failures``), ``"blocker_auth"``
    (quota/auth pattern; the breaker still trips eventually), then for the
    ready lane only ``"recent_success"`` (completed run within the window, unless
    a re-queue event arrived after it — a deliberate re-run) and ``"active_pr"``
    (PR URL in a recent comment; re-spawning risks a duplicate PR — unless a
    handoff event followed the comment: the named profile must work on that
    PR). The review lane skips the last two: they are the *inputs* to a review
    handoff. Stale / dead claim locks are NOT a guard reason — the reclaim
    passes own those.
    """
    row = conn.execute(
        "SELECT last_failure_error FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    if row is None:
        return None

    now = int(time.time())

    # 1. Rate-limit cooldown — see docstring for why this precedes blocker_auth.
    #    LATEST run only: a newer crash/completion supersedes the rate-limit run.
    #    An infrastructure spawn refusal (#114720) shares the cooldown: the host
    #    condition is not the card's, so it retries forever, spaced, and never
    #    reaches the breaker.
    rl_cooldown = _kb._resolve_rate_limit_cooldown_seconds()
    latest_run = conn.execute(
        "SELECT outcome, ended_at, metadata FROM task_runs "
        "WHERE task_id = ? AND ended_at IS NOT NULL "
        + _LATEST_RUN_ORDER,
        (task_id,),
    ).fetchone()
    if latest_run is not None and latest_run["outcome"] == "spawn_failed":
        if rl_cooldown > 0 and _kb._json_dict(latest_run["metadata"]).get("infrastructure"):
            ended_at = _kb._to_epoch(latest_run["ended_at"])
            if ended_at is not None and (now - ended_at) < rl_cooldown:
                return "infrastructure_cooldown"
    if latest_run is not None and latest_run["outcome"] == "code_skew":
        # A refused start on split code: nothing ran, no budget spent, and only a gateway restart
        # changes the answer — so space the retry instead of spawning on every tick. Short on
        # purpose: the restart that heals it makes the very next attempt pass the gate.
        ended_at = _kb._to_epoch(latest_run["ended_at"])
        if ended_at is not None and (now - ended_at) < DEFAULT_CODE_SKEW_COOLDOWN_SECONDS:
            return "code_skew_cooldown"
    if latest_run is not None and latest_run["outcome"] == "key_slot_wait":
        # The card waited for a free per-card key; the pool is the blocker and a key frees the
        # moment a sibling run ends. No cooldown and no failure: the very next tick may hand it a
        # key. It must also skip the blocker_auth check below — that one reads free text, and the
        # word "key" in a capacity wait is not an auth failure.
        return None
    if latest_run is not None and latest_run["outcome"] == "rate_limited":
        if rl_cooldown <= 0:
            # Cooldown disabled — respawn immediately, skipping blocker_auth so
            # the stamped rate-limit text doesn't re-trap the task.
            return None
        ended_at = _kb._to_epoch(latest_run["ended_at"])
        if ended_at is not None and (now - ended_at) < rl_cooldown:
            return "rate_limit_cooldown"
        # Cooldown elapsed — return early so blocker_auth doesn't catch the
        # stamped rate-limit text; this path intentionally retries forever
        # (spaced by the cooldown) until quota returns or a real run supersedes it.
        return None

    # 2. Quota / auth blocker: retrying immediately will not help.  A plain
    # crash is different: its persisted error includes the worker's last
    # captured output, which is context rather than a diagnosis and may contain
    # benign commands such as ``claude auth status`` (#117097).
    #
    # The stamp is evidence only while no *normal* run supersedes it. A
    # rate-limit / gateway-restart / owner-lost requeue writes a stamp whose
    # text matches this pattern (``quota``, ``rate-limited``) without counting a
    # failure; once a later run reached a normal terminal outcome
    # (``review_requested`` / ``changes_requested`` / ``completed``) the card
    # demonstrably got past that wall, so leftover text must not park it in
    # ``blocker_auth`` forever — the breaker could never trip either, because
    # ``consecutive_failures`` stayed 0 (#119070).
    err = _kb._lossy_text(row["last_failure_error"])
    latest_outcome = latest_run["outcome"] if latest_run is not None else None
    if (
        err
        and latest_outcome not in _RESPAWN_BLOCKER_SUPERSEDED_OUTCOMES
        and _RESPAWN_BLOCKER_RE.search(err)
    ):
        return "blocker_auth"

    # Review-lane spawns stop here: a recent completed run and a fresh PR URL
    # are the canonical *inputs* to a review handoff, not duplicate-work signals.
    if lane == "review":
        return None

    # 3. Completed run within guard window. Exception: an explicit re-queue
    #    AFTER that success (done→ready drag, re-promotion, unblock, reclaim) is
    #    a deliberate "run it again" — otherwise a manual done→ready would sit
    #    silently held until the window elapses.
    success = max((t for t, _ in _rows_since(
        conn, "task_runs", task_id, now - _RESPAWN_GUARD_SUCCESS_WINDOW, "AND outcome = 'completed'")), default=None)
    if success is not None and not any(_rows_since(
            conn, "task_events", task_id, success, "AND kind IN ('status', 'promoted', 'unblocked', 'reclaimed')")):
        return "recent_success"

    # 4. GitHub PR URL in a recent comment — prior worker already opened a PR.
    #    Exception: a handoff AFTER the newest PR comment (operator reassign,
    #    reviewer changes_requested, review reopen) names the profile that must
    #    now work on THAT PR — a closer or the implementer finishing it, not a
    #    duplicate implementation (#111910). A crash/reclaim is not a handoff,
    #    so the worker that opened the PR is still not re-spawned against it.
    pr_times = [t for t, c in _rows_since(conn, "task_comments", task_id, now - _RESPAWN_GUARD_PR_WINDOW,
                                          cols=", body", unreadable=now)  # duplicate-PR risk: fail closed
                if _RESPAWN_GUARD_PR_URL_RE.search(_kb._lossy_text(c["body"]) or "")]
    if pr_times:
        # Strictly after: a same-second tie stays guarded (fail closed).
        if any(_is_handoff_event(e["kind"], e["payload"]) for _, e in _rows_since(
                conn, "task_events", task_id, max(pr_times),
                "AND kind IN ('assigned', 'changes_requested', 'review_reopened')", cols=", kind, payload", strict=True)):
            return None
        return "active_pr"

    return None


_SAME_CAUSE_REBLOCK_KINDS = {"capability", "needs_input"}
"""``block_kind``s whose re-dispatch with an unchanged body is a pure loop the
dispatcher should break immediately. ``transient`` and ``dependency`` already
self-resolve (re-queued on the transient clearing / parent completion); a
``None`` legacy block has no typed reason to compare, so it fails open."""

# Terminal rung outcomes whose re-dispatch with the SAME cause and an unchanged
# work fingerprint would just re-record the same result. ``rate_limited`` and
# ``worktree_wait`` are deliberately EXCLUDED: they are self-resolving and already
# gated by their own cooldown/wait paths, so a durable refusal would only stall a
# card that would have succeeded moments later.
_SAME_CAUSE_BLOCKING_OUTCOMES = {"blocked", "spawn_failed"}

# ---------------------------------------------------------------------------
# Crash-loop dead-letter (DLQ) guard
# ---------------------------------------------------------------------------
#
# The ``consecutive_failures`` breaker only counts *card-fault* outcomes: host
# drops (``host_interrupted``/``owner_lost``/``worker_lost``), code skew,
# rate-limit cooldowns and infrastructure spawn refusals are deliberately never
# counted, so a card that keeps soft-looping through one of those can accumulate
# an unbounded number of non-successful runs (audit platform-audit-2026-12: 1670
# non-successful runs duplicating work). That is not a card fault per attempt, but
# it is still wasted work the platform should eventually dead-letter instead of
# respawning forever. Every OUTCOME below means actual worker effort was spent
# without success; the DLQ cap counts them since the card's last ``completed``
# run and, at the limit, parks the card in ``blocked`` with an explicit
# ``crash_loop_dlq`` dead-letter event instead of respawning it again.
_CRASH_LOOP_DLQ_OUTCOMES = {"crashed", "timed_out", "spawn_failed", "blocked", "protocol_violation"}

# Hard cap on wasteful (non-successful) runs since the card's last completion.
# Overridable per-instance with ``kanban.crash_loop_run_limit``.
CRASH_LOOP_DLQ_RUN_LIMIT = 4

# Task-event kinds that prove the card's work inputs were touched AFTER the
# blocking run ended — an edit of body/title, a human comment (sanction), a
# handoff to a different assignee, or fresh reviewer feedback. Any of these
# lifts the same-cause refusal so the card may run again.
_SAME_CAUSE_CHANGE_EVENTS = {
    "edited", "commented", "assigned", "changes_requested",
    "review_reopened", "attached",
}


def _normalize_cause_token(outcome: Optional[str], error: Optional[str]) -> Optional[str]:
    """A compact, stable token identifying a blocking outcome's cause.

    ``blocked`` carries its cause in ``block_kind`` (typed router verdict); the
    deterministic ``spawn_failed`` causes are free text, normalised so the same
    defect text across attempts compares equal while incidental detail
    (workspace paths, timestamps) is dropped.
    """
    if not outcome:
        return None
    if outcome == "blocked":
        return "blocked"
    text = _kb._lossy_text(error or "")
    if not text:
        return outcome
    # Trim the task-id/workspace noise so two attempts at the same failure
    # normalise to one cause.
    text = re.sub(r"task [a-z0-9_]+", "task", text)
    text = re.sub(r"t_[a-z0-9]+", "task", text)
    text = re.sub(r"/[^\s:]*worktrees?[^\s:]*", "/worktree", text)
    text = re.sub(r"\s+", " ", text).strip()[:200]
    return f"{outcome}:{text}"


def _run_is_infrastructure(metadata) -> bool:
    """True when the run ended in a host-side refusal, not the card's own failure.

    Infrastructure spawn refusals (workspace dependency state not ready, no restart-safe scope)
    are recorded with ``infrastructure: true`` in the run metadata: nothing about the card ran, so
    it is not a card defect and must never be a "same cause" halt. The host condition clears on
    its own — a dependency environment appears, an install is repaired, a generation switch is
    absorbed — and the card then has to spawn on the next tick.
    """
    if not metadata:
        return False
    try:
        data = json.loads(metadata) if isinstance(metadata, (str, bytes)) else metadata
    except (TypeError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("infrastructure"))


def same_cause_guard(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    row: Optional[sqlite3.Row] = None,
    lane: str = "ready",
) -> Optional[str]:
    """Return a verdict when re-dispatching ``task_id`` would only reproduce its
    last blocking outcome under an unchanged body/environment.

    The owner's dispatch-waste rule: a card must not burn a fresh run to
    re-derive the SAME blocking cause (typed ``blocked`` reason or a
    deterministic ``spawn_failed`` defect) when nothing about its work inputs
    changed. Covers ``blocked`` and deterministic ``spawn_failed``; the
    self-resolving outcomes (``rate_limited``, ``worktree_wait``, ``timed_out``)
    stay on their existing cooldown/wait paths.

    Returns a short machine verdict (``"same_cause_unchanged"``) when the card
    should NOT be dispatched, else ``None`` (may proceed). The caller re-blocks
    the card with the surviving ``block_kind`` so it stops occupying the ready
    lane; a later body edit, comment, handoff, reviewer feedback or a changed
    reason lifts the guard. ``lane != 'ready'`` is never refused here.
    """
    if lane != "ready":
        return None
    latest = conn.execute(
        "SELECT outcome, error, ended_at, metadata FROM task_runs WHERE task_id = ? "
        "AND outcome IS NOT NULL AND ended_at IS NOT NULL "
        "ORDER BY ended_at DESC, id DESC LIMIT 1", (task_id,),
    ).fetchone()
    if latest is None or latest["outcome"] not in _SAME_CAUSE_BLOCKING_OUTCOMES:
        return None
    if _run_is_infrastructure(latest["metadata"]):
        # A host-side spawn refusal says nothing about the card: the card must spawn as soon as
        # the host condition clears (environment appears / link is re-pointed), not be re-blocked.
        return None
    bkind = None
    if row is not None and "block_kind" in row.keys():
        bkind = row["block_kind"]
    if bkind is None:
        bkind_row = conn.execute(
            "SELECT block_kind FROM tasks WHERE id = ?", (task_id,),
        ).fetchone()
        bkind = bkind_row["block_kind"] if bkind_row is not None else None
    if latest["outcome"] == "blocked" and bkind not in _SAME_CAUSE_REBLOCK_KINDS:
        # ``transient``/``dependency``/untyped blocks self-resolve or need no
        # typed comparison — never durably gate them here.
        return None
    cause = _normalize_cause_token(latest["outcome"], latest["error"])
    if cause is None:
        return None
    ended = _kb._to_epoch(latest["ended_at"])
    if ended is None:
        return None
    # Any content/handoff/review touch after the blocking run lifted the cause.
    placeholders = ",".join("?" for _ in _SAME_CAUSE_CHANGE_EVENTS)
    changed = conn.execute(
        "SELECT 1 FROM task_events WHERE task_id = ? AND kind IN ("
        f"{placeholders}) AND created_at >= ? LIMIT 1",
        (task_id, *_SAME_CAUSE_CHANGE_EVENTS, ended),
    ).fetchone()
    if changed:
        return None
    return f"same_cause_unchanged:{cause}"


def _apply_same_cause_refusal(
    conn: sqlite3.Connection, task_id: str, verdict: str, *, cause: str,
) -> None:
    """Return the card to ``blocked`` with an explicit ``dispatch_refused_same_cause``
    verdict after a same-cause re-dispatch was refused. Increments
    ``block_recurrences`` so the standard unblock-loop routing eventually
    escalates a card that keeps coming back unchanged."""
    block_kind = conn.execute(
        "SELECT block_kind FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()
    block_kind = block_kind["block_kind"] if block_kind is not None else None
    kind = block_kind if block_kind in _SAME_CAUSE_REBLOCK_KINDS else "capability"
    conn.execute(
        "UPDATE tasks SET status = 'blocked', block_kind = COALESCE(block_kind, ?), "
        "block_recurrences = COALESCE(block_recurrences, 0) + 1, "
        "claim_lock = NULL, claim_expires = NULL, current_run_id = NULL "
        "WHERE id = ? AND status = 'ready'", (kind, task_id),
    )
    _kb._append_event(conn, task_id, "dispatch_refused_same_cause", {
        "cause": cause, "reblock_kind": kind,
        "verdict": "reason_not_changed",
    })


def _crash_loop_run_limit_setting() -> int:
    """``kanban.crash_loop_run_limit`` from config, else ``CRASH_LOOP_DLQ_RUN_LIMIT``.

    Mirrors the ``kanban.failure_limit`` reading so the dead-letter cap is what the
    operator wrote, never a silent module default; values below 1 fall through to
    the default (a 0/negative cap would dead-letter every first failure).
    """
    try:
        from hermes_cli.kanban_ops import _kanban_config
        value = int((_kanban_config() or {}).get("crash_loop_run_limit", CRASH_LOOP_DLQ_RUN_LIMIT))
        return value if value >= 1 else CRASH_LOOP_DLQ_RUN_LIMIT
    except Exception:  # health: allow BLE001 -- a bad setting must never block dispatch
        return CRASH_LOOP_DLQ_RUN_LIMIT


def check_crash_loop_dlq(
    conn: sqlite3.Connection, task_id: str, *, lane: str = "ready",
) -> Optional[int]:
    """Return the wasteful-run count when ``task_id`` exceeds the crash-loop DLQ
    cap, else ``None``.

    Counts every run whose ``outcome`` is in ``_CRASH_LOOP_DLQ_OUTCOMES`` (work
    actually spent without success) since the card's most recent ``completed``
    run — or since the card's first run when it has never completed. A
    ``completed`` run resets the streak: prior waste is moot, the card demonstrably
    can succeed, and the count restarts from there. This catches the soft loops the
    ``consecutive_failures`` breaker misses on purpose (host drops, code skew,
    rate-limit cooldown, infrastructure refusals are never counted), so a card
    cannot respawn into an unbounded chain of doomed runs (1670 non-successful
    runs measured by platform-audit-2026-12). Caller parks the card in ``blocked``
    with an explicit ``crash_loop_dlq`` dead-letter event. ``lane != 'ready'`` is
    never dead-lettered here.
    """
    if lane != "ready":
        return None
    limit = _crash_loop_run_limit_setting()
    placeholders = ", ".join("?" for _ in _CRASH_LOOP_DLQ_OUTCOMES)
    rows = conn.execute(
        "SELECT metadata FROM task_runs "
        "WHERE task_id = ? AND outcome IS NOT NULL "
        f"AND outcome IN ({placeholders}) "
        "AND (ended_at IS NULL OR ended_at >= ("
        "   SELECT COALESCE(MAX(ended_at), 0) FROM task_runs "
        "   WHERE task_id = ? AND outcome = 'completed'))",
        (task_id, *_CRASH_LOOP_DLQ_OUTCOMES, task_id),
    ).fetchall()
    # A host-side spawn refusal (``infrastructure: true``) spent nothing on the
    # card itself — the same exemption ``same_cause_guard`` already applies — so
    # it must never burn the DLQ budget either (t_32a7df41: 7 infra refusals
    # dead-lettered a card that had never failed on its own).
    n = sum(1 for r in rows if not _run_is_infrastructure(r[0]))
    if n < limit:
        return None
    return n


def _apply_crash_loop_dlq(conn: sqlite3.Connection, task_id: str, count: int) -> None:
    """Dead-letter ``task_id`` in ``blocked`` with an explicit ``crash_loop_dlq``.

    The card has spent ``count`` non-successful runs since its last completion and
    must not be respawned again until a human or owner intervenes. The card is
    parked in ``blocked`` (a real status, no schema change) and the event names
    the dead-letter so ``hermes kanban tail`` shows why it stopped. ``block_kind``
    is ``capability`` — not a provider/auth failure but a persistent loop that
    needs eyes. A body edit, comment or unblock clears it like any block.

    The park also writes a ``blocked`` event: ``recompute_ready`` only skips a
    ``blocked`` card when ``_has_sticky_block`` sees a ``blocked``/``unblocked``
    event pair, and without one the card was promoted back to ``ready`` on the
    next tick and dead-lettered again — a promote→DLQ spin (t_32a7df41: 46 pairs
    in 48 minutes). The event makes the park hold until an explicit
    ``unblock_task`` writes the ``unblocked`` event.
    """
    parked = conn.execute(
        "UPDATE tasks SET status = 'blocked', block_kind = 'capability', "
        "current_run_id = NULL "
        "WHERE id = ? AND status = 'ready'",
        (task_id,),
    ).rowcount
    if parked:
        _kb._append_event(conn, task_id, "blocked", {
            "kind": "capability",
            "reason": "crash_loop_dlq",
            "source_status": "ready",
            "wasteful_runs": count,
        })
    _kb._append_event(conn, task_id, "crash_loop_dlq", {
        "wasteful_runs": count,
        "limit": CRASH_LOOP_DLQ_RUN_LIMIT,
        "outcomes": sorted(_CRASH_LOOP_DLQ_OUTCOMES),
        "verdict": "retry_exhausted_dlq",
    })


_GUARD_TIME_COLS = {"task_runs": "ended_at", "task_events": "created_at", "task_comments": "created_at"}


def _rows_since(conn: sqlite3.Connection, table: str, task_id: str, since: int, where: str = "", *,
                cols: str = "", strict: bool = False, unreadable: Optional[int] = None) -> Iterator[tuple[int, Any]]:
    """``(epoch, row)`` for ``task_id``'s ``table`` rows timed at/after ``since`` (after, if ``strict``).
    SQLite sorts TEXT above every INTEGER, so the indexed range also returns every text stamp (written
    outside the mutators, #97455); those are decided on their parsed epoch. An unreadable time is
    dropped (never guards or lifts) unless the caller substitutes ``unreadable``."""
    col = _GUARD_TIME_COLS[table]
    sql = f"SELECT {col}{cols} FROM {table} WHERE task_id = ? {where} AND {col} {'>' if strict else '>='} ?"
    for row in conn.execute(sql, (task_id, since)):
        t = _kb._to_epoch(row[0])
        t = unreadable if t is None else t
        if t is not None and (t > since if strict else t >= since):
            yield t, row


def _is_handoff_event(kind: str, payload: Optional[str]) -> bool:
    """Only an ``assigned`` event that moves the card to a DIFFERENT profile is
    a handoff. A no-op re-assign (dev→dev via CLI/dashboard/``reassign
    --reclaim``), an unassign, or the dispatcher's own
    ``kanban.default_assignee`` write would otherwise lift ``active_pr`` for
    the very implementer that opened the PR. Events without ``from`` (written
    before it was recorded) are not trusted as handoffs — fail closed."""
    if kind != "assigned":
        return True
    data = _kb._json_or(payload, {})
    if not isinstance(data, dict) or data.get("source") == "kanban.default_assignee":
        return False
    to = data.get("assignee")
    return bool(to) and "from" in data and data["from"] != to


def _profile_exists_fn() -> Optional[Callable[[str], bool]]:
    """``hermes_cli.profiles.profile_exists``, or ``None`` when it cannot be
    imported (local import avoids a cycle; callers fall back to trusting the
    assignee).

    When ``kanban.dispatch_profiles`` is set (#110995) the returned predicate
    additionally requires the assignee to be listed, fail-closed — so a card
    assigned to ``default`` is only claimable by homes that opted into it.
    Foreign assignees land in the existing ``skipped_nonspawnable`` bucket.
    """
    try:
        from hermes_cli.profiles import normalize_profile_name, profile_exists
    except Exception:
        return None
    allowlist = _dispatch_profile_allowlist(normalize_profile_name)
    if allowlist is None:
        return profile_exists

    def _gated(name: str) -> bool:
        try:
            canon = normalize_profile_name(name)
        except ValueError:
            return False
        return canon in allowlist and bool(profile_exists(name))

    return _gated


def _dispatch_profile_allowlist(normalize_profile_name) -> Optional[frozenset]:
    """Per-home claim allowlist ``kanban.dispatch_profiles`` (#110995).

    On a shared board (one ``kanban.db`` mounted across several Hermes homes),
    every home's ``profile_exists`` returns True for ``default`` — the root
    profile every home has — so a card assigned to ``default`` is claimable by
    every home's dispatcher. A home opts out of foreign claims by declaring
    which assignees it may claim::

        kanban:
          dispatch_profiles: ["sage", "researcher"]   # or "sage,researcher"

    Returns ``None`` only when the key is absent from the user config (upstream
    behavior: any existing profile is claimable). A present value is
    fail-closed: an empty list, ``null`` or a bare ``dispatch_profiles:`` claims
    nothing. The user layer is read without the ``DEFAULT_CONFIG`` merge (whose
    ``None`` placeholder would make the key look present in every home), and a
    config read that raises also claims nothing — a corrupt config on a shared
    board must never widen this home's claim scope silently (#113620).
    """
    try:
        from hermes_cli.config_effective import load_user_config_effective
        kanban = (load_user_config_effective(fail_closed=True) or {}).get("kanban", {})
    except Exception as exc:
        _kb._log.warning(
            "kanban: could not read kanban.dispatch_profiles (%s: %s) — "
            "this home claims no cards until the config is readable",
            type(exc).__name__, exc,
        )
        return frozenset()
    if not isinstance(kanban, Mapping) or "dispatch_profiles" not in kanban:
        return None
    raw = kanban["dispatch_profiles"]
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        _kb._log.warning(
            "kanban: kanban.dispatch_profiles is present but empty — this home "
            "claims no cards; omit the key to allow any existing profile"
        )
        return frozenset()
    names = [str(n) for n in raw] if isinstance(raw, (list, tuple)) else str(raw).split(",")
    allowed = set()
    for n in names:
        try:
            allowed.add(normalize_profile_name(n))
        except ValueError:
            continue
    return frozenset(allowed)


def dispatch_profile_allowlist_summary() -> str:
    """Human-readable resolution of ``kanban.dispatch_profiles`` for this home.

    Surfaced by ``hermes kanban diagnostics`` so an operator on a shared board
    can see what a home believes it may claim (#113620): ``any`` (key absent),
    the sorted allowed names, or ``none (fail-closed: ...)``.
    """
    try:
        from hermes_cli.profiles import normalize_profile_name
    except Exception as exc:
        return f"none (fail-closed: profiles unavailable: {exc})"
    allowlist = _dispatch_profile_allowlist(normalize_profile_name)
    if allowlist is None:
        return "any"
    if allowlist:
        return ", ".join(sorted(allowlist))
    return ("none (fail-closed: kanban.dispatch_profiles is present but names no valid "
            "profile, or the config could not be read — omit the key to allow any)")


def _has_spawnable(conn: sqlite3.Connection, status: str) -> bool:
    rows = conn.execute(
        "SELECT DISTINCT assignee FROM tasks "
        "WHERE status = ? AND assignee IS NOT NULL AND claim_lock IS NULL",
        (status,),
    ).fetchall()
    if not rows:
        return False
    profile_exists = _profile_exists_fn()
    if profile_exists is None:
        # Can't introspect — assume spawnable, preserve legacy behavior.
        return True
    return any(profile_exists(row["assignee"]) for row in rows)


def has_spawnable_ready(conn: sqlite3.Connection) -> bool:
    """True iff a ready+assigned+unclaimed task maps to a real Hermes profile.

    Lets health telemetry tell "stuck" (``0 spawned`` with spawnable work) from
    "correctly idle" (only control-plane lanes waiting on ``claim_task``). Falls
    back to "any assigned" when ``profile_exists`` is unimportable.
    """
    return _has_spawnable(conn, "ready")


def has_spawnable_review(conn: sqlite3.Connection) -> bool:
    """:func:`has_spawnable_ready` for the review column."""
    return _has_spawnable(conn, "review")


def _spawnable_count(conn: sqlite3.Connection, status: str) -> int:
    """Count of spawnable rows in one lane (ready+assigned+unclaimed by a real profile)."""
    rows = conn.execute(
        "SELECT DISTINCT assignee FROM tasks "
        "WHERE status = ? AND assignee IS NOT NULL AND claim_lock IS NULL",
        (status,),
    ).fetchall()
    if not rows:
        return 0
    profile_exists = _profile_exists_fn()
    if profile_exists is None:
        return len(rows)
    return sum(1 for row in rows if profile_exists(row["assignee"]))


def review_dispatch_enabled() -> bool:
    """Whether review tasks dispatch automatically. Default true (Hermes ships
    ``sdlc-review``); operators disable it for human-only review boards.
    """
    try:
        from hermes_cli.config import load_config
        return bool((load_config() or {}).get("kanban", {}).get("review_dispatch", True))
    except Exception:
        return True


# Memory-aware dispatch guard: an uncapped board once OOM'd a 1 GiB host. Two
# safeguards — a memory-DERIVED default cap when none is configured
# (``resolve_max_in_progress``) and a live memory-PRESSURE guard inside the
# tick (``_memory_pressure_level``) because a static cap can't see other
# tenants. Both fail open: non-Linux / read error → no cap / "unknown".

# Assumed per-worker footprint for the derived cap; deliberately conservative
# so the cap errs toward fewer workers on small VMs.
MEMORY_GUARD_MB_PER_WORKER = 512

# Derived default bounds: never below 2 (smallest VM must still progress),
# never above 8 (more fan-out must be explicit in config).
DERIVED_MAX_IN_PROGRESS_FLOOR = 2
DERIVED_MAX_IN_PROGRESS_CEILING = 8


def _system_memory_sample() -> dict:
    """Best-effort system memory snapshot (KiB values), ``{}`` when unknown.

    Local import keeps ``kanban_db`` importable without the gateway package.
    Module-level indirection is also the test seam — conftest patches this to
    ``{}`` so results don't depend on the CI runner's live memory.
    """
    try:
        from gateway.lifecycle_ledger import sample_memory
        return sample_memory() or {}
    except Exception:
        return {}


def derive_default_max_in_progress(sample: Optional[Mapping[str, Any]] = None) -> Optional[int]:
    """Memory-derived default for ``kanban.max_in_progress`` when unset:
    ``clamp(MemTotal / MEMORY_GUARD_MB_PER_WORKER, FLOOR, CEILING)``. Returns
    ``None`` (no cap) when total memory is unknown, so macOS/Windows dev
    machines are unaffected.
    """
    if sample is None:
        sample = _system_memory_sample()
    total_kib = sample.get("mem_total_kib")
    if isinstance(total_kib, bool) or not isinstance(total_kib, int) or total_kib <= 0:
        return None
    workers = (total_kib // 1024) // MEMORY_GUARD_MB_PER_WORKER
    return max(DERIVED_MAX_IN_PROGRESS_FLOOR, min(workers, DERIVED_MAX_IN_PROGRESS_CEILING))


def resolve_max_in_progress(configured: Optional[int]) -> Optional[int]:
    """Effective global concurrency cap: explicit config wins, else the
    memory-derived default. All config-parsing callers route through this so
    both paths agree.
    """
    if configured is not None:
        return configured
    return derive_default_max_in_progress()


def configured_max_in_progress() -> Optional[int]:
    """Read ``kanban.max_in_progress`` from config, or None when unset/invalid.

    Shared so every dispatch entry point agrees on "explicitly configured": a
    positive integer wins, anything else falls through to the derived default.
    """
    try:
        from hermes_cli.config import load_config_readonly
        raw = (load_config_readonly() or {}).get("kanban", {}).get("max_in_progress")
    except Exception:
        return None
    if raw is None:
        return None
    try:
        ival = int(raw)
    except (TypeError, ValueError):
        return None
    return ival if ival >= 1 else None


def count_running_tasks(conn: sqlite3.Connection) -> int:
    """``kanban_db_capacity.count_running_tasks`` — this board's running workers."""
    return _kbcap.count_running_tasks(conn)


def count_running_tasks_other_boards(board: Optional[str] = None) -> int:
    """``kanban_db_capacity.count_running_tasks_other_boards`` — every OTHER board's running workers."""
    return _kbcap.count_running_tasks_other_boards(board)


def _memory_pressure_level(sample: Optional[Mapping[str, Any]] = None) -> str:
    """Classify system memory pressure: ok/elevated/critical/unknown.

    Reuses :func:`gateway.memory_status.classify_pressure` so "critical" matches
    the dashboard banner and lifecycle-ledger OOM heuristics. ``unknown``
    (non-Linux, read failure) imposes no restriction — never brick dispatch
    where /proc is unavailable.
    """
    if sample is None:
        sample = _system_memory_sample()
    if not sample:
        return "unknown"
    try:
        from gateway.memory_status import classify_pressure
        return classify_pressure(sample.get("mem_available_kib"), sample.get("mem_total_kib"))
    except Exception:
        return "unknown"


def dispatch_once(
    conn: sqlite3.Connection,
    *,
    spawn_fn=None,
    ttl_seconds: Optional[int] = None,
    dry_run: bool = False,
    max_spawn: Optional[int] = None,
    max_in_progress: Optional[int] = None,
    failure_limit: int = DEFAULT_FAILURE_LIMIT,
    stale_timeout_seconds: int = 0,
    board: Optional[str] = None,
    default_assignee: Optional[str] = None,
    max_in_progress_per_profile: Optional[int] = None,
    reconcile_orphans: bool = True,
    keypool_exempt: bool = False,
    ignore_load: bool = False,
) -> DispatchResult:
    """Run one dispatcher tick under the board's single-writer lock.

    Wraps :func:`_dispatch_once_locked` in the non-blocking :func:`_dispatch_tick_lock`
    so two dispatchers on one ``kanban.db`` never race a write tick on WAL
    frames. The loser returns an empty ``DispatchResult`` with
    ``skipped_locked=True`` and writes nothing; the lock is keyed on the
    resolved DB path so unrelated boards tick in parallel.

    The auto-split phase runs BEFORE the lock, under its own ``.split.lock``: its
    decomposer is an aux LLM call (up to 180 s x 3) and holding the single-writer
    guard across it froze the whole board (measured 616.8 s live). It stays before
    the tick because a split moves the burned card to ``todo`` and its children to
    ``ready`` — exactly what this tick must then spawn. Once per tick.
    """
    result = _kbdsp.run_tick(
        conn, board,
        locked_tick=_dispatch_once_locked,
        skipped_result=DispatchResult,
        spawn_fn=spawn_fn, ttl_seconds=ttl_seconds, dry_run=dry_run, max_spawn=max_spawn,
        max_in_progress=max_in_progress, failure_limit=failure_limit,
        stale_timeout_seconds=stale_timeout_seconds, default_assignee=default_assignee,
        max_in_progress_per_profile=max_in_progress_per_profile,
        reconcile_orphans=reconcile_orphans, keypool_exempt=keypool_exempt,
        ignore_load=ignore_load,
    )
    _kb._fire_dispatch_tick_hook(result, board=board, dry_run=dry_run)
    return result


def _call_spawn_fn(spawn_fn, task: Task, workspace: str, board: Optional[str]) -> Optional[int]:
    """Back-compat: older spawn_fn signatures (and test stubs) accept only
    ``(task, workspace)``; pass ``board`` only when the callable supports it."""
    import inspect
    try:
        sig = inspect.signature(spawn_fn)
        if "board" in sig.parameters:
            return spawn_fn(task, workspace, board=board)
        return spawn_fn(task, workspace)
    except (TypeError, ValueError):
        return spawn_fn(task, workspace)


# Key-pool seams; the mechanism lives in ``hermes_cli/kanban_db_keypool.py``.
def _keypool_has_free_slot(reserve: int = 0) -> bool:
    return _kbkp.keypool_has_free_slot(reserve)


def _release_dead_card_key(task_id: str) -> None:
    _kbkp.release_dead_card_key(task_id)


def _record_nonspawnable_assignee(
    conn: sqlite3.Connection, task_id: str, assignee: str, result: DispatchResult, *, dry_run: bool,
) -> None:
    """Bucket a card whose assignee names no profile, and say so on the card once.

    Per-task diagnostic so ``show``/``tail`` name the missing profile instead of leaving the card in
    ``ready`` with zero board evidence (#122422). Unlike a respawn guard the condition never expires
    on its own, so write it once: a repeat only when something else happened on the card since
    (reassign, comment) — not one row per tick forever, and not one row per foreign home per tick on
    a shared board (#101015).
    """
    result.skipped_nonspawnable.append(task_id)
    if dry_run:
        return
    with _kb.write_txn(conn):
        last = conn.execute(
            "SELECT kind, payload FROM task_events WHERE task_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (task_id,)).fetchone()
        if (last is None or last["kind"] != "skipped_nonspawnable"
                or last["payload"] != _kb._json_or_null({"assignee": assignee})):
            _kb._append_event(conn, task_id, "skipped_nonspawnable", {"assignee": assignee})


def _hold_if_workspace_unready(
    conn: sqlite3.Connection, claimed: Task, workspace: Path, result: DispatchResult, *,
    failure_limit: int,
) -> bool:
    """True when the worker may start; False when its workspace cannot boot one yet.

    The worker boots with ``cwd=workspace`` and, under ``-m``, the cwd is ``sys.path[0]``: a Hermes
    tree there supplies its own ``hermes_bootstrap`` and therefore its own PM install key. A fresh
    worktree's key holds nothing until the install link exists, so a worker started now dies on
    bootstrap with ``no dependency environment is committed`` (measured: 60-72 s) and spends the
    card's failure budget on a HOST condition. Bridge the key here — the workspace path is final, the
    worker has not started — and refuse the spawn outright when the bridge cannot be made; the timer
    in ``card-worktree-provision`` stays a backstop for trees this dispatcher never spawns into.
    """
    ready, reason = _kbenv.ensure_tree_install_state(workspace)
    if ready:
        return True
    _kb._log.warning("kanban dispatcher: %s held back, its workspace cannot start a worker: %s",
                     claimed.id, reason)
    if _record_task_failure(
        conn, claimed.id, reason,
        outcome="spawn_failed", failure_limit=failure_limit, release_claim=True, end_run=True,
        infrastructure=True,
    ):
        result.auto_blocked.append(claimed.id)
    result.skipped_env_unready.append((claimed.id, reason))
    return False


# health: allow CC -- one added branch: the per-provider gate; the rules live in kanban_db_provider_slots
def _note_pool_handout(assignment: Any, slot_cfg: Any,
                       pool_tally: Optional[dict[str, int]]) -> None:
    """Count a pool hand-out so later cards in this tick do not reuse its key.

    Only the pool provider is counted: the pool's ceiling is the number of free
    keys, and a card given KTS this tick frees no key of its own (D6).
    """
    if assignment is None or slot_cfg is None or pool_tally is None:
        return
    # A provider mapped onto the pool's endpoint (``kanban.provider_by_model``,
    # e.g. letovo-qwen4) spends a pool key just like the pool provider itself.
    if slot_cfg.is_pool_endpoint(getattr(assignment, "provider", None)):
        pool_tally["n"] = pool_tally.get("n", 0) + 1


def _refuse_same_cause(
    conn: sqlite3.Connection, task_id: str, row, lane: str, result: DispatchResult,
    *, dry_run: bool,
) -> bool:
    """True when this spawn must be refused as a same-cause burn-loop.

    A card whose latest blocking outcome (``blocked``/deterministic ``spawn_failed``)
    carries the SAME cause and no work-input change is a pure burn-loop — a
    re-dispatch would only re-record the same outcome. Refuse and return the card to
    ``blocked`` with an explicit ``dispatch_refused_same_cause`` verdict instead of
    starting a new run. Sits AFTER the respawn guard so a card skipped for a reason
    of its own is reported as such.
    """
    verdict = same_cause_guard(conn, task_id, row=row, lane=lane)
    if verdict is None:
        return False
    result.skipped_same_cause.append(task_id)
    if not dry_run:
        with _kb.write_txn(conn):
            _apply_same_cause_refusal(conn, task_id, verdict, cause=verdict)
    return True


def _dispatch_lane_task(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    assignee: str,
    result: DispatchResult,
    *,
    lane: str,
    dry_run: bool,
    ttl_seconds: Optional[int],
    board: Optional[str],
    failure_limit: int,
    spawn_fn,
    per_profile_cap: Optional[int],
    per_profile_running: dict[str, int],
    spawned_this_tick: int = 0,
    keypool_exempt: bool = False,
    slot_cfg: Any = None,
    slot_counts: Optional[dict[str, int]] = None,
    pool_tally: Optional[dict[str, int]] = None,
) -> bool:
    """Guard, claim, resolve the workspace and spawn one ready/review row.
    Returns True when a spawn slot was consumed (real or ``dry_run``); every
    skip is recorded on ``result``.
    """
    task_id = row["id"]
    # Open-inputs gate: a body still carrying a non-empty «ОТКРЫТЫЕ ВХОДЫ» /
    # «ОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ» section means the card waits for the owner's
    # answer — spawning now only burns a run guessing at the missing input. The
    # card stays in its queue lane; one ``open_inputs_wait`` event names the wait.
    if _kboi.hold_for_open_inputs(conn, task_id, result, dry_run=dry_run):
        return False
    if not dry_run:
        # Lifetime gate: the per-run caps bound one attempt; nothing bounded the card.
        # A card over three runs (or two budget stops, two review returns, or its machine
        # hour ceiling) since its last rebuild is NOT spawned again. The gate routes it to
        # a разбор card (default profile ``01-orchestrator``) which becomes its parent, so
        # the card comes back to life when the analysis closes — no human in the loop while
        # a machine decision is possible. Only when the analysis budget itself is spent
        # does the card land in ``triage``.
        escalation = _kblife.escalate_if_stuck(conn, task_id, assignee=assignee)
        if escalation is not None:
            if escalation.kind == "analysis":
                result.routed_to_analysis.append((task_id, escalation.analysis_card or ""))
            else:
                result.sent_to_triage.append((task_id, escalation.reason))
            return False
    if _refuse_anonymous_card(conn, row, result, dry_run=dry_run):
        return False
    # Non-profile assignees (control-plane lanes that pull via ``claim_task``)
    # would fail ``hermes -p <assignee>`` at startup and loop ready→crash→ready
    # forever. Bucketed apart from skipped_unassigned: the operator cannot fix
    # it by assigning a profile, and health telemetry suppresses "stuck" for it.
    profile_exists = _profile_exists_fn()
    if profile_exists is not None and not profile_exists(assignee):
        _record_nonspawnable_assignee(conn, task_id, assignee, result, dry_run=dry_run)
        return False
    # Per-profile cap: one profile's local model / API quota / browser pool
    # must not be overwhelmed by a fan-out even with global headroom.
    if per_profile_cap is not None:
        current = per_profile_running.get(assignee, 0)
        if current >= per_profile_cap:
            result.skipped_per_profile_capped.append((task_id, assignee, current))
            return False
    guard_reason = check_respawn_guard(conn, task_id, lane=lane)
    if guard_reason is not None:
        result.respawn_guarded.append((task_id, guard_reason))
        # Event so ``hermes kanban tail`` shows why the task looks stuck.
        # Honour kanban.default_assignee: when the dispatcher hits an unassigned ready task and an
        # operator-configured fallback exists, persist the assignment and proceed. This removes the
        # dashboard footgun where a task created without an assignee parks in 'ready' forever even though
        # the operator's intent ("default") was perfectly clear (#27145). Mutating the row (not just the
        # in-memory view) keeps diagnostics and the board state consistent: the task is now legitimately
        # owned by ``kanban.default_assignee``, not "unassigned but secretly routed".
        if not dry_run:
            with _kb.write_txn(conn):
                _kb._append_event(conn, task_id, "respawn_guarded", {"reason": guard_reason})
        return False

    # Same-cause re-dispatch guard: a card whose latest blocking outcome carries
    # the SAME cause is a pure burn-loop; see ``_refuse_same_cause``.
    if _refuse_same_cause(conn, task_id, row, lane, result, dry_run=dry_run):
        return False

    # Crash-loop dead-letter guard: the card already spent enough non-successful
    # runs since its last completion (incl. the soft loops the failure breaker
    # never counts). Respawn now would only burn another run; park it in
    # ``blocked`` with an explicit ``crash_loop_dlq`` dead-letter event. Sits
    # AFTER the same-cause guard so a card refused for its own cause is reported
    # as such.
    dlq_count = check_crash_loop_dlq(conn, task_id, lane=lane)
    if dlq_count is not None:
        result.crash_loop_dlq.append((task_id, dlq_count, CRASH_LOOP_DLQ_RUN_LIMIT))
        if not dry_run:
            with _kb.write_txn(conn):
                _apply_crash_loop_dlq(conn, task_id, dlq_count)
        return False

    # Key-pool slot gate: a card reserves ONE API key for its whole run and may
    # never fall back to the shared env key. When every card key is occupied,
    # spawning now only produces a worker that dies at key resolution
    # (KeyPoolError), burns the retry budget and auto-blocks the card on a
    # transient condition. Defer instead: the card stays in 'ready' and waits for
    # a later tick. Sits AFTER the guards so a card that is skipped for a reason
    # of its own (respawn guard) is reported as such, not as key-pool pressure.
    # ``spawn_fn`` used to bypass the gate wholesale ("tests / custom spawners own
    # their own workers"). That is wrong for the one thing the gate exists to
    # protect: a custom spawner still starts a real worker that resolves its key
    # through ``resolve_runtime_provider`` — the same chokepoint — so an
    # over-subscribed pool produces exactly the worker the gate is meant to keep
    # off the board (KeyPoolError at startup, burned retry budget, auto-block on a
    # transient condition). The exemption is now OPT-IN and named: a spawner that
    # truly keys its workers another way passes ``keypool_exempt=True``.
    #
    # With ``kanban.provider_order`` configured the gate is per provider instead,
    # so a card queued for another endpoint stops eating a Letovo key slot.
    assignment, denied = _kbslots.lane_gate(
        row, slot_cfg=slot_cfg, slot_counts=slot_counts,
        spawned_this_tick=spawned_this_tick, keypool_exempt=keypool_exempt,
        keypool_free=_keypool_has_free_slot,
        pool_reserved=(pool_tally or {}).get("n", 0),
        keypool_free_slots=_kbkp.keypool_free_slots,
    )
    if denied is not None:
        getattr(result, denied).append(task_id)
        # Name the wait in the card's own journal, not only in the tick summary: a card that
        # stays ``ready`` for hours must say WHY on ``hermes kanban tail``. The pool bucket is
        # the one the card body calls "нет свободного ключа"; the provider bucket is a slot
        # limit. Neither is a quota wall.
        if not dry_run and denied in ("skipped_keypool_capped", "skipped_no_capacity"):
            _kbcap.note_capacity_wait(conn, task_id, denied)
        return False

    def _count_spawn(name: str) -> None:
        # Later rows in this tick respect the per-profile cap; subsequent
        # ticks re-query from the DB.
        if per_profile_cap is not None and name:
            per_profile_running[name] = per_profile_running.get(name, 0) + 1

    if dry_run:
        # A dry pass must reserve the slot exactly like a real one, otherwise it
        # reports the whole backlog as spawnable and the operator cannot read the
        # real ceiling (or the skip reason) from it.
        if assignment is not None and slot_counts is not None:
            _kbslots.claim_slot(slot_counts, assignment)
        _note_pool_handout(assignment, slot_cfg, pool_tally)
        result.spawned.append((task_id, assignee, ""))
        _count_spawn(assignee)
        return True
    claim = _kb.claim_review_task if lane == "review" else _kb.claim_task
    claimed = claim(conn, task_id, ttl_seconds=ttl_seconds)
    if claimed is None:
        return False
    if assignment is not None:
        _kbslots.apply_assignment(conn, claimed, assignment, slot_counts)
    _note_pool_handout(assignment, slot_cfg, pool_tally)
    try:
        resolved_branch_name = None
        if claimed.workspace_kind == "worktree":
            workspace, resolved_branch_name = _kbw._resolve_worktree_workspace(claimed, board=board, conn=conn)
        else:
            workspace = _kbw.resolve_workspace(claimed, board=board, conn=conn)
    except _kbw.WorktreeCeilingWait as exc:
        # A scheduler-level bound (live-worktree ceiling reached, or free disk below
        # the floor) — NOT a card defect. Return the card to its queue phase without
        # consuming an attempt or recording a last_failure_error, and name the wait
        # in its journal. The next tick re-claims and re-attempts it.
        reason = getattr(exc, "reason", "ceiling")
        _kb._log.warning(
            "kanban dispatch: deferring %s: %s", task_id, exc,
        )
        run_id = _kb._current_run_id(conn, claimed.id)
        _defer_for_worktree_capacity(conn, claimed.id, reason, run_id)
        result.skipped_worktree_capacity.append(claimed.id)
        return False
    except Exception as exc:
        if _record_task_failure(
            conn, claimed.id, f"workspace: {exc}",
            outcome="spawn_failed", failure_limit=failure_limit, release_claim=True, end_run=True,
        ):
            result.auto_blocked.append(claimed.id)
        return False
    _kbw.set_workspace_path(conn, claimed.id, str(workspace))
    # The slot was actually granted — clear any worktree-capacity parking floor so the
    # spawn proceeds and a later run isn't wrongly held by a stale ``worktree_wait_until``.
    if claimed.workspace_kind == "worktree":
        with _kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET worktree_wait_until = NULL WHERE id = ? AND claim_lock IS ?",
                (claimed.id, claimed.claim_lock),
            )
    if claimed.workspace_kind == "worktree":
        _kbw.set_branch_name(conn, claimed.id, resolved_branch_name or (claimed.branch_name or "").strip() or f"wt/{claimed.id}")
    _kbw._maybe_emit_scratch_tip(conn, claimed.id, claimed.workspace_kind)
    if not _hold_if_workspace_unready(conn, claimed, workspace, result, failure_limit=failure_limit):
        return False
    if lane == "review":
        # Force-load sdlc-review; the kanban lifecycle is already in every
        # worker's system prompt via KANBAN_GUIDANCE.
        claimed.skills = list(dict.fromkeys([*(claimed.skills or []), "sdlc-review"]))
    try:
        pid = _call_spawn_fn(spawn_fn if spawn_fn is not None else _default_spawn, claimed, str(workspace), board)
        if pid:
            _set_worker_pid(conn, claimed.id, int(pid), run_id=claimed.current_run_id, claim_lock=claimed.claim_lock)
        # Fires AFTER the PID (when reported) is durably persisted. Best-effort.
        _kb._fire_worker_spawned_hook(conn, claimed, str(workspace), pid, board=board)
        # consecutive_failures is deliberately NOT reset here: resetting on
        # spawn would let a task that keeps timing out loop forever. Cleared
        # only on successful completion (complete_task).
        result.spawned.append((claimed.id, claimed.assignee or "", str(workspace)))
        _count_spawn(claimed.assignee)
        return True
    except Exception as exc:
        from tools.process_registry import RestartSafeScopeUnavailable

        # The host refused the spawn (no restart-safe scope): nothing about the
        # card ran, so it must not spend the card's retry budget (#114720).
        infrastructure = isinstance(exc, RestartSafeScopeUnavailable)
        if infrastructure:
            _kb._log.warning("kanban dispatcher: spawn of %s deferred, host cannot place the worker: %s", claimed.id, exc)
        if _record_task_failure(
            conn, claimed.id, str(exc),
            outcome="spawn_failed", failure_limit=failure_limit, release_claim=True, end_run=True,
            infrastructure=infrastructure,
        ):
            result.auto_blocked.append(claimed.id)
        return False


def _apply_default_assignee(
    conn: sqlite3.Connection, task_id: str, assignee: str, *, dry_run: bool,
) -> bool:
    """Persist ``kanban.default_assignee`` on an unassigned ready row.

    Mutating the row keeps board state honest: the task is legitimately owned
    by the default, not "unassigned but secretly routed". ``dry_run`` reports
    without writing. Returns False when the write failed.
    """
    if dry_run:
        return True
    try:
        with _kb.write_txn(conn):
            conn.execute(
                "UPDATE tasks SET assignee = ? WHERE id = ? "
                "AND (assignee IS NULL OR assignee = '')",
                (assignee, task_id),
            )
            _kb._append_event(
                conn, task_id, "assigned",
                {"assignee": assignee, "source": "kanban.default_assignee"},
            )
    except Exception:
        _kb._log.debug(
            "kanban dispatch: failed to apply default_assignee=%r to task %s",
            assignee, task_id, exc_info=True,
        )
        return False
    return True


def _new_dispatch_hold_reason() -> Optional[str]:
    """Why NEW dispatch must be held back this tick, or ``None`` when it may proceed.

    ONE reader for the ONE pause state, and the reason the gate needs no second flag:
    the gateway publishes its restart pause to disk (``gateway/restart.py``) and this
    asks the same question the embedded watcher's predicate asks. Both pause sources are
    reported distinctly so a test (and an operator reading ``DispatchResult.paused``) can
    tell "the gateway is stopping" from "the user ran ``hermes pause``".

    Fails OPEN: an unimportable or broken probe must never wedge the board — a stuck
    dispatcher is strictly worse than a tick that starts one card too many.
    """
    try:
        from gateway.restart import restart_gate_paused

        if restart_gate_paused():
            return "restart_gate"
    except Exception:  # health: allow BLE001 -- dispatch must not depend on the probe
        pass
    try:
        from agent.estop import check_paused
        import logging as _logging

        if check_paused("kanban", _logging.getLogger(__name__)):
            return "estop"
    except Exception:  # health: allow BLE001 -- dispatch must not depend on the probe
        pass
    return None


def _run_reclaim_phase(
    conn: sqlite3.Connection,
    result: DispatchResult,
    *,
    stale_timeout_seconds: int,
    failure_limit: int,
    reconcile_orphans: bool,
    board: Optional[str] = None,
    promote: bool = True,
) -> None:
    """Reclaim stale/orphaned/crashed/timed-out running tasks, then promote.

    ``promote=False`` skips the final ``recompute_ready`` so a paused tick can still
    reap dead workers (which only ever REMOVES running work) without pulling new cards
    into ``ready`` for a gateway that is about to stop.
    """
    reap_worker_zombies()
    result.reaped_terminal_workers = reap_terminal_workers(conn)
    result.reclaimed = _kb.release_stale_claims(conn, failure_limit=failure_limit)
    if reconcile_orphans:
        result.reconciled_orphans = reconcile_orphaned_running(conn)
    result.stale = detect_stale_running(conn, stale_timeout_seconds=stale_timeout_seconds)
    result.crashed = detect_crashed_workers(conn, board=board, failure_limit=failure_limit)
    # Side-channel attributes (see detect_crashed_workers); rate-limited tasks
    # went back to ``ready`` and the respawn guard defers them until quota clears.
    result.auto_blocked.extend(getattr(detect_crashed_workers, "_last_auto_blocked", []))
    result.rate_limited.extend(getattr(detect_crashed_workers, "_last_rate_limited", []))
    result.key_slot_wait.extend(getattr(detect_crashed_workers, "_last_key_slot_wait", []))
    result.timed_out = enforce_max_runtime(conn, failure_limit=failure_limit)
    # Before the wall: an attempt that took no step, or keeps dying on the model
    # transport, is cheaper to park now than to wait out (10.12.2026: four 90-minute
    # walls on one card, zero tool calls). The wall stays for a run that works slowly.
    result.useless_reclaimed = _kbir.reclaim_useless_runs(conn, board=board)
    # Last: every other sweep above only looks at tasks in ``running``. A run left
    # open on a card that already left ``running`` is invisible to all of them and
    # holds a capacity slot forever (dozens of "owner refused" crashes traced to it).
    result.closed_orphaned_runs = close_orphaned_runs_of_terminal_tasks(conn)
    result.keypool_reaped = _kbkp.keypool_sweep()  # backstop: host-restart orphans
    # Wake parked cards whose deadline passed BEFORE promotion, so a woken card is
    # promoted and spawned in the SAME tick it comes due. Catch-up is free: the
    # predicate is ``scheduled_until <= now`` and the wake clears the column, so a
    # tick that arrives hours late wakes each card once instead of replaying.
    try:
        result.woken_by_timer = _kbschedule.wake_due_tasks(conn)
    except Exception:
        _kb._log.exception("dispatcher: timed wake phase failed")
    if promote:
        result.promoted = _kb.recompute_ready(conn, failure_limit=failure_limit)


def _tick_spawn_budget(
    conn: sqlite3.Connection,
    result: DispatchResult,
    *,
    max_spawn: Optional[int],
    max_in_progress: Optional[int],
    board: Optional[str],
    ignore_load: bool = False,
) -> tuple[bool, Optional[int]]:
    """``(may_spawn, spawn_budget)`` for this tick; ``budget None`` = uncapped.

    ``max_spawn`` is a live per-board concurrency cap (running + this tick's
    spawns), not a per-tick budget — a per-tick reading would grow concurrency
    by N every tick. ``max_in_progress`` is a HOST-level cap: running workers on
    every other board count against the same budget, else N boards multiply the
    cap by N — exactly the fan-out the memory-derived default exists to prevent.

    ``max_in_progress`` is additionally passed through the daytime window on
    every tick (:func:`hermes_cli.kanban_db_day_window.resolve_day_window_cap`),
    so 08:00 and 18:00 move the cap without a restart. With no ``kanban.day_*``
    config that is a no-op.

    ``max_in_progress`` and the per-provider slots are two constraints that act
    independently, never alternatives. The slots (:func:`hermes_cli.kanban_db_provider_slots.load_slot_config`)
    decide WHICH provider may take a card next; ``max_in_progress`` caps how many
    workers may be live on the host at once. Both are applied every tick — slots
    choose within the ceiling, they do not replace it. A pool of 9 night slots
    still stops at ``max_in_progress`` 8, and the leftover slot stays free.
    """
    # Per-provider slots are a WITHIN-ceiling routing decision (which provider),
    # not a ceiling themselves: the slots select which provider may take a card,
    # while the host-wide cap still bounds how many workers may run at once.
    # Both constraints act simultaneously, so the day-window and base
    # ``max_in_progress`` always apply.
    max_in_progress = _kbday.resolve_day_window_cap(max_in_progress)
    # Count already-running tasks so max_spawn enforces concurrency, not a
    # per-tick budget: "running" tasks stay running until the worker makes a terminal
    # board call (kanban_complete/kanban_block/kanban_request_review) or the TTL reclaims them.
    running_count = 0
    spawn_budget: Optional[int] = None
    if max_spawn is not None or max_in_progress is not None:
        running_count = count_running_tasks(conn)

    # Both ready and review loops consume from the same budget.
    if max_spawn is not None:
        if running_count >= max_spawn:
            result.budget_hold = "max_spawn"
            return False, None
        spawn_budget = max_spawn - running_count

    if max_in_progress is not None:
        total_running = running_count + count_running_tasks_other_boards(board)
        if total_running >= max_in_progress:
            result.budget_hold = "max_in_progress"
            return False, None
        remaining = max_in_progress - total_running
        if spawn_budget is None or spawn_budget > remaining:
            spawn_budget = remaining

    # Memory-pressure guard: a static cap can't see the host's actual state.
    # critical -> spawn nothing this tick; elevated -> at most one new worker.
    # Reclaim/promotion already ran, so bookkeeping stays live; deferred tasks
    # wait for a later tick. "unknown" imposes no restriction.
    pressure = _memory_pressure_level()
    if pressure == "critical":
        result.memory_pressure = pressure
        _kb._log.warning(
            "kanban dispatch: system memory pressure is critical; "
            "spawning no new workers this tick (deferred, not dropped)"
        )
        return False, None
    if pressure == "elevated":
        result.memory_pressure = pressure
        if spawn_budget is None or spawn_budget > 1:
            _kb._log.warning(
                "kanban dispatch: system memory pressure is elevated; "
                "limiting to at most 1 new worker this tick"
            )
            spawn_budget = 1

    # Host-load gate: the concurrency caps bound HOW MANY workers exist, which says
    # nothing about whether the host can run them. On 28.11 six workers plus their
    # heavy children drove load to 14.4 on 8 cores and the gateway (77 % CPU) could no
    # longer answer its own workers' internal requests — a turn died "при живом шлюзе"
    # with ``NRestarts=0``. Deferring the spawn here keeps the owner responsive; the
    # card stays ``ready`` and the reason is logged so the tick explains itself.
    # ``ignore_load`` is the ONLY way around the fuse: an explicit operator opt-in
    # (``hermes kanban dispatch --ignore-load``) that trades host headroom for the
    # spawn. It is recorded on the result so the CLI prints that the fuse was bypassed
    # rather than letting the spawn look like a normal one.
    if ignore_load:
        result.load_ignored = True
    else:
        reading = _kbgate.read_gate_reading()
        result.spawn_gateway_cpu = reading.gateway_cpu
        result.spawn_live_runs = reading.live_runs
        # Memory PSI is read here (not inside the gate) so the tick records the measured
        # pressure even when the gate allows the spawn — a decision line that only names it
        # on refusal hides a host already close to the ceiling.
        result.spawn_memory_pressure = _kbgate.read_memory_pressure()
        # Reference-load safeguard: load never defers, but the decision line records it so
        # the operator's morning report can see when load crossed spawn_load_ceiling.
        if reading.load1 is not None:
            ceil = _kbgate.configured_load_ceiling()
            if ceil is not None and reading.load1 > ceil:
                result.load_warning = (
                    f"load {reading.load1:.2f} > spawn_load_ceiling {ceil:.2f} (reference, non-blocking)"
                )
        _kb._log.info(
            "kanban dispatch: spawn decision: gateway cpu %s cores, live runs %s, "
            "memory pressure %s",
            f"{reading.gateway_cpu:.2f}" if reading.gateway_cpu is not None else "n/a",
            reading.live_runs if reading.live_runs is not None else "n/a",
            f"{result.spawn_memory_pressure:.1f} %" if result.spawn_memory_pressure is not None else "n/a",
        )
        allowed, gate_reason = _kbgate.spawn_gate(reading=reading)
        if not allowed:
            result.load_deferred = gate_reason
            _kb._log.warning("kanban dispatch: spawn deferred: %s", gate_reason)
            return False, None

    return True, spawn_budget


# Dependency-ahead boost (owner directive 26.12.2026, v2 26.12.2026): a card that opens a
# chain of waiting dependents is handed out before independent cards of the same priority
# class, so a chain starts in the first ticks instead of after every independent card. The
# boost grows with L — the length of the longest open descendant chain — so a wide fan-out
# or a shared child no longer inflates the parents' priority the way the raw descendant
# count did. The boost is computed per tick from the live ``task_links`` graph and never
# written to the DB — ``tasks.priority`` stays the class value and the boost fades as
# descendants complete.
# Config keys (``kanban:`` in config_defaults.py): dependency_boost_enabled /
# _step / _max / _boundaries; a broken or missing config falls back to the defaults below
# (the rule must not switch itself off silently).
_DEPENDENCY_BOOST_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "step": 50,
    "max": 300,
    "boundaries": [100, 300, 600, 900],
}


def _dependency_boost_config() -> dict[str, Any]:
    """Read the ``kanban.dependency_boost_*`` knobs, defaults on any config failure."""
    cfg = dict(_DEPENDENCY_BOOST_DEFAULTS)
    try:
        from hermes_cli.config import load_config_readonly
        raw = (load_config_readonly() or {}).get("kanban") or {}
    except (Exception, SystemExit):
        # ConfigBackendUnavailable is a SystemExit; a tick must never die on config.
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if raw.get("dependency_boost_enabled") is not None:
        cfg["enabled"] = bool(raw["dependency_boost_enabled"])
    for key, name in (("dependency_boost_step", "step"), ("dependency_boost_max", "max")):
        val = raw.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            cfg[name] = val
    bounds = raw.get("dependency_boost_boundaries")
    if (isinstance(bounds, (list, tuple)) and bounds
            and all(isinstance(b, int) and not isinstance(b, bool) for b in bounds)):
        cfg["boundaries"] = sorted(bounds)
    return cfg


def _dependency_boost_value(priority: int, chain_depth: int, cfg: Mapping[str, Any]) -> int:
    """Boost for one card: ``min(step*L, max, ceiling-priority)``, 0 for parked/leaf cards.

    ``L`` (``chain_depth``) is the length of the longest open descendant chain under the
    card (see :func:`_open_chain_depths`). ``ceiling`` is the boundary band above
    ``priority`` minus 1 (so a boost never crosses a priority class); above the top
    boundary it is ``priority + max``. Negative priorities (parked / deferred cards) are
    never raised.
    """
    if priority < 0 or chain_depth <= 0:
        return 0
    step = int(cfg["step"])
    cap = int(cfg["max"])
    next_boundary = next((b for b in sorted(cfg["boundaries"]) if b > priority), None)
    ceiling = (next_boundary - 1) if next_boundary is not None else priority + cap
    return max(0, min(step * chain_depth, cap, ceiling - priority))


def _open_chain_depths(conn: sqlite3.Connection, task_ids: list[str]) -> dict[str, int]:
    """Length of the longest open ``task_links`` chain below each card.

    ``height(x) = 1 + max(height(e))`` over the open children ``e`` of ``x`` that are not
    already on the current path; the depth of a card is ``height(card) - 1``, so a card
    with no open children has depth 0 and a closed child cuts its branch (a closed card
    never extends the chain). A vertex already on the current path is skipped, so a cycle
    in ``task_links`` cannot loop the walk and a card never counts itself. Heights of
    acyclic subtrees are memoized per call (one lane tick computes each id once); nodes
    whose walk touched a back edge are recomputed per path instead of cached.

    The walk is an explicit-stack post-order DFS, not Python recursion: an open chain of
    any length (1000+ cards) cannot raise ``RecursionError`` inside a dispatcher tick.
    """
    children: dict[str, set[str]] = {}
    for link in conn.execute("SELECT parent_id, child_id FROM task_links"):
        children.setdefault(link["parent_id"], set()).add(link["child_id"])
    open_ids = {
        row["id"] for row in conn.execute(
            "SELECT id FROM tasks WHERE status NOT IN ('done','archived')")
    }
    memo: dict[str, int] = {}

    def height(root: str) -> int:
        """Iterative post-order DFS with exactly the semantics of the recursive walk.

        A frame is ``[node, pending children iterator, best child height, tainted]``;
        ``tainted`` marks a walk that hit a vertex already on the current path (a back
        edge), which blocks memoizing that node's height. ``path`` counts mirror the
        recursive ``path`` argument exactly: the root plus every ancestor whose descent
        is still open — a node enters the path when the walk descends out of it and
        leaves again when that child frame pops, so (as with the per-call frozensets of
        the recursive walk) a node is not on its own children's path.
        """
        if root in memo:
            return memo[root]
        path: dict[str, int] = {root: 1}
        stack: list[list] = [[root, iter(children.get(root, ())), 0, False]]
        root_height = 0
        while stack:
            frame = stack[-1]
            descended = False
            for child in frame[1]:
                if child not in open_ids:
                    continue
                if path.get(child, 0):
                    frame[3] = True
                    continue
                if child in memo:
                    if memo[child] > frame[2]:
                        frame[2] = memo[child]
                    continue
                path[frame[0]] = path.get(frame[0], 0) + 1
                stack.append([child, iter(children.get(child, ())), 0, False])
                descended = True
                break
            if descended:
                continue
            stack.pop()
            node_height = 1 + frame[2]
            if not frame[3]:
                memo[frame[0]] = node_height
            if stack:
                parent = stack[-1]
                path[parent[0]] -= 1
                if node_height > parent[2]:
                    parent[2] = node_height
                parent[3] = parent[3] or frame[3]
            else:
                root_height = node_height
        return root_height

    return {tid: height(tid) - 1 for tid in task_ids}


def _apply_dependency_boost(
    conn: sqlite3.Connection, rows: list[sqlite3.Row],
) -> list[sqlite3.Row]:
    """Re-order lane rows by ``priority + boost`` descending; ties keep SQL order.

    The SQL order (``priority DESC, created_at ASC``) is the tie-break: the sort is stable,
    so equal effective priorities keep their original relative order. ``tasks.priority``
    is never written — this only changes the hand-out order of the current tick.
    """
    if not rows:
        return rows
    cfg = _dependency_boost_config()
    if not cfg["enabled"]:
        return rows
    depths = _open_chain_depths(conn, [row["id"] for row in rows])

    def _sort_key(indexed_row: tuple[int, sqlite3.Row]) -> tuple[int, int]:
        idx, row = indexed_row
        priority = row["priority"] if row["priority"] is not None else 0
        effective = priority + _dependency_boost_value(
            priority, depths.get(row["id"], 0), cfg)
        return (-effective, idx)

    return [row for _, row in sorted(enumerate(rows), key=_sort_key)]


def _lane_rows(conn: sqlite3.Connection, status: str, *, now: Optional[int] = None) -> list[sqlite3.Row]:
    """Unclaimed rows of one lane in dispatch order.

    A card parked for worktree capacity (``worktree_wait_until`` in the future,
    set by :func:`_defer_for_worktree_capacity`) is skipped: a saturated
    ``max_live_worktrees`` ceiling must not re-claim the same cards on every tick
    (anti-flood backpressure). ``now`` is injectable for tests.

    Base order is ``priority DESC, created_at ASC``; the dependency-ahead boost
    (:func:`_apply_dependency_boost`) then floats cards that open long open chains up
    within their priority band without touching ``tasks.priority``.
    """
    if now is None:
        now = int(time.time())
    rows = conn.execute(
        "SELECT id, assignee, created_by, provider_override, model_override, worktree_wait_until, "
        f"priority FROM tasks "
        f"WHERE status = '{status}' AND claim_lock IS NULL "
        "AND (worktree_wait_until IS NULL OR worktree_wait_until <= ?) "
        "ORDER BY priority DESC, created_at ASC",
        (now,),
    ).fetchall()
    return _apply_dependency_boost(conn, rows)


def _refuse_anonymous_card(
    conn: sqlite3.Connection, row: sqlite3.Row, result: DispatchResult, *, dry_run: bool,
) -> bool:
    """True when the row is an authorless placeholder card on the LIVE board.

    The creation fuse in ``_kb.create_task`` stops new ones; this covers rows
    that predate it (probe leftovers). Such a card must never consume a worker
    slot: it would crash-loop and page a human. Records one ``skipped_anonymous``
    event per distinct card state, like ``_record_nonspawnable_assignee``, so
    ``show``/``tail`` explain the idle card instead of leaving it silent.
    """
    if not _kb.is_anonymous_placeholder_card(row["assignee"], row["created_by"]):
        return False
    if not _kb.path_is_live_board(_kb._conn_db_path(conn)):
        return False
    result.skipped_anonymous.append(row["id"])
    if dry_run:
        return True
    with _kb.write_txn(conn):
        last = conn.execute(
            "SELECT kind, payload FROM task_events WHERE task_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (row["id"],)).fetchone()
        payload = {"assignee": row["assignee"], "reason": "anonymous_placeholder"}
        if (last is None or last["kind"] != "skipped_anonymous"
                or last["payload"] != _kb._json_or_null(payload)):
            _kb._append_event(conn, row["id"], "skipped_anonymous", payload)
    return True


def _any_spawnable_review(
    conn: sqlite3.Connection,
    review_rows: list[sqlite3.Row],
    *,
    per_profile_cap: Optional[int] = None,
    per_profile_running: Optional[dict[str, int]] = None,
) -> bool:
    """Mirror review dispatch gates before reserving ready-lane capacity.

    Unavailable profile metadata retains the historic fail-open behavior. A
    review row that :func:`_dispatch_lane_task` would refuse this tick — its
    assignee already at the per-profile cap, or respawn-guarded — cannot
    consume the reservation, so it must not withhold capacity from an
    otherwise ready task (one such row would pin ``ready_budget`` to 0).
    """
    if not review_rows:
        return False
    profile_exists = _profile_exists_fn()
    running = per_profile_running or {}
    live_board = _kb.path_is_live_board(_kb._conn_db_path(conn))
    for row in review_rows:
        assignee = row["assignee"]
        if not assignee:
            continue
        # An authorless placeholder card will be refused by
        # ``_refuse_anonymous_card``; it must not hold a slot back from real work.
        if live_board and _kb.is_anonymous_placeholder_card(assignee, row["created_by"]):
            continue
        if profile_exists is not None and not profile_exists(assignee):
            continue
        if per_profile_cap is not None and running.get(assignee, 0) >= per_profile_cap:
            continue
        if check_respawn_guard(conn, row["id"], lane="review") is None:
            return True
    return False


def _resolve_default_assignee(default_assignee: Optional[str]) -> Optional[str]:
    """``kanban.default_assignee`` when it names a real profile this home may
    claim (``kanban.dispatch_profiles`` gated, same predicate as the spawn
    gate). Otherwise ``None`` so an unassigned shared-board card is never
    written to. When the profiles module isn't importable trust the
    operator's config: the downstream check still buckets a missing profile
    as nonspawnable."""
    name = (default_assignee or "").strip() or None
    if name:
        profile_exists = _profile_exists_fn()
        if profile_exists is not None and not profile_exists(name):
            return None
    return name


# The dispatch lock has been released here. Fire the tick observer strictly OUTSIDE the single-writer
# critical section (#56066 sweeper finding / #64231 disposition): a slow subscriber must never extend the
# lock hold and stall a sibling dispatcher's tick.
def _dispatch_once_locked(
    conn: sqlite3.Connection,
    *,
    spawn_fn=None,
    ttl_seconds: Optional[int] = None,
    dry_run: bool = False,
    max_spawn: Optional[int] = None,
    max_in_progress: Optional[int] = None,
    failure_limit: int = DEFAULT_FAILURE_LIMIT,
    stale_timeout_seconds: int = 0,
    board: Optional[str] = None,
    default_assignee: Optional[str] = None,
    max_in_progress_per_profile: Optional[int] = None,
    reconcile_orphans: bool = True,
    keypool_exempt: bool = False,
    ignore_load: bool = False,
) -> DispatchResult:
    """One dispatcher tick: reclaim stale/crashed running tasks, promote
    todo -> ready, then atomically claim each spawnable ready/review row and
    call ``spawn_fn(task, workspace_path, board) -> Optional[int]``, recording
    the PID so later ticks catch crashes before the TTL. Cap semantics:
    :func:`_tick_spawn_budget`."""
    result = DispatchResult()
    # ONE pause predicate for every dispatch entry (embedded watcher, standalone daemon,
    # CLI `hermes kanban dispatch`) — asked HERE so no caller can spawn around it. The
    # reclaim sweeps still run: they only ever remove running work, which is exactly what
    # a restart gate is waiting for. Promotion and claims are what get held back.
    pause_reason = _new_dispatch_hold_reason()
    _run_reclaim_phase(
        conn, result, stale_timeout_seconds=stale_timeout_seconds,
        failure_limit=failure_limit, reconcile_orphans=reconcile_orphans, board=board,
        promote=pause_reason is None,
    )
    if pause_reason is not None:
        result.paused = pause_reason
        return result
    # The auto-split phase is deliberately NOT here: its decomposer is an aux
    # LLM call (up to 180 s x 3 attempts) and this whole function runs under the
    # board's single-writer lock. ``dispatch_once`` runs it BEFORE taking that
    # lock, under its own non-blocking ``.split.lock``.
    may_spawn, spawn_budget = _tick_spawn_budget(
        conn, result, max_spawn=max_spawn, max_in_progress=max_in_progress, board=board,
        ignore_load=ignore_load,
    )
    if not may_spawn:
        return result

    ready_rows = _lane_rows(conn, "ready")
    # Review rows are enumerated up front so the budget split can see whether
    # review work exists at all.
    review_rows = _lane_rows(conn, "review") if review_dispatch_enabled() else []
    # Per-profile cap. Deferred tasks go to skipped_per_profile_capped, not
    # skipped_unassigned — "busy, retry later" differs from "needs routing".
    # Resolved BEFORE the review reservation so the reservation can see which
    # review rows the lane loop would refuse this tick.
    per_profile_cap = max_in_progress_per_profile if (
        # Per-profile concurrency cap (#21582): when set, track how many workers each assignee already has
        # in flight, and refuse to spawn when this would push that assignee past the cap. Prevents fan-out
        # workloads from melting a single profile's local model / API quota / browser pool while leaving
        # other profiles idle.
        isinstance(max_in_progress_per_profile, int)
        and max_in_progress_per_profile > 0
    ) else None
    # One assignment table per tick: ready and review lanes share the capacity.
    slot_cfg, slot_counts = _kbslots.tick_state(conn, board)
    per_profile_running: dict[str, int] = {}
    if per_profile_cap is not None:
        for prow in conn.execute(
            "SELECT assignee, COUNT(*) AS n FROM tasks "
            "WHERE status = 'running' AND assignee IS NOT NULL "
            "GROUP BY assignee"
        ):
            per_profile_running[prow["assignee"]] = int(prow["n"])
    # Review-lane reservation: the ready loop runs first and would otherwise
    # consume the ENTIRE shared budget, starving reviews under a sustained ready
    # backlog. When spawnable review work exists and there is any budget, hold
    # one slot back.
    ready_budget = spawn_budget
    if spawn_budget is not None and spawn_budget > 0 and _any_spawnable_review(
        conn, review_rows,
        per_profile_cap=per_profile_cap, per_profile_running=per_profile_running,
    ):
        ready_budget = max(spawn_budget - 1, 0)
    # Cards handed the POOL provider in this tick. The pool's own ceiling is a
    # key count, so a KTS hand-out must not eat a pooled key: the reserve passed
    # to the slot table is this tally, not the tick-wide spawn count (D6).
    pool_tally: dict[str, int] = {"n": 0}
    lane_kwargs: dict[str, Any] = dict(
        dry_run=dry_run, ttl_seconds=ttl_seconds, board=board,
        failure_limit=failure_limit, spawn_fn=spawn_fn,
        per_profile_cap=per_profile_cap, per_profile_running=per_profile_running,
        keypool_exempt=keypool_exempt, slot_cfg=slot_cfg, slot_counts=slot_counts,
        pool_tally=pool_tally,
    )
    default_assignee = _resolve_default_assignee(default_assignee)
    spawned = 0
    for row in ready_rows:
        if ready_budget is not None and spawned >= ready_budget:
            break
        row_assignee = row["assignee"]
        if not row_assignee:
            # Honour kanban.default_assignee so an unassigned task doesn't
            # park in 'ready' forever.
            if not default_assignee or not _apply_default_assignee(
                conn, row["id"], default_assignee, dry_run=dry_run,
            ):
                result.skipped_unassigned.append(row["id"])
                continue
            row_assignee = default_assignee
            result.auto_assigned_default.append(row["id"])
        if _dispatch_lane_task(conn, row, row_assignee, result, lane="ready",
                               spawned_this_tick=spawned, **lane_kwargs):
            spawned += 1

    # A review agent (sdlc-review) approves (→ done) or requests changes
    # (→ ready/todo). Review spawns share max_spawn with ready tasks. The loop
    # checks the FULL shared ``spawn_budget`` — the reservation above caps the
    # ready lane, it grants no extra capacity here.
    for row in review_rows:
        if spawn_budget is not None and spawned >= spawn_budget:
            break
        if not row["assignee"]:
            result.skipped_unassigned.append(row["id"])
            continue
        if _dispatch_lane_task(conn, row, row["assignee"], result, lane="review",
                               spawned_this_tick=spawned, **lane_kwargs):
            spawned += 1
    return result


def _positive_int(value: Any, default: int, *, minimum: int = 1) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def _module_hermes_argv() -> list[str]:
    """Interpreter-bound Hermes CLI invocation (``hermes_cli.main`` is the
    console-script target — there is no top-level ``hermes`` package)."""
    return [sys.executable, "-P", "-m", "hermes_cli.main"]


def _absolute_hermes_path(path: str) -> str:
    """Return an absolute filesystem path for a resolved Hermes shim."""
    expanded = os.path.expanduser(path)
    return expanded if os.path.isabs(expanded) else os.path.abspath(expanded)


def _looks_like_path(value: str) -> bool:
    """Return true when a command override is an explicit path, not a name."""
    expanded = os.path.expanduser(value)
    return (
        expanded.startswith("~")
        or os.path.isabs(expanded)
        or bool(os.path.dirname(expanded))
        or "\\" in expanded
        or bool(re.match(r"^[A-Za-z]:", expanded))
    )


def _is_windows_batch_shim(path: str) -> bool:
    """Return true for Windows shell/batch shims that should not be argv[0]."""
    return path.lower().endswith((".cmd", ".bat"))


def _path_search_names(command: str) -> list[str]:
    """Return executable names to try for an unqualified command."""
    if not _kb._IS_WINDOWS or os.path.splitext(command)[1]:
        return [command]
    raw = os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
    return [command + ext for ext in raw.split(";") if ext]


def _safe_which_no_cwd(command: str) -> Optional[str]:
    """Resolve a bare command from PATH without implicit current-dir search.

    On Windows ``shutil.which`` may search the current directory before PATH
    for bare names — unsafe for a dispatcher. Only explicit PATH entries are
    considered; empty / ``.`` entries are skipped.
    """
    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_dir or raw_dir == ".":
            continue
        directory = os.path.expanduser(raw_dir)
        for name in _path_search_names(command):
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate) and (_kb._IS_WINDOWS or os.access(candidate, os.X_OK)):
                return candidate
    return None


def _hermes_path_argv(path: str) -> list[str]:
    """argv for a resolved Hermes executable path. Windows batch shims
    (``.cmd``/``.bat``) are unsafe as argv[0] because the argument vector
    includes task-derived values; prefer the module form."""
    if _kb._IS_WINDOWS and _is_windows_batch_shim(path):
        return _module_hermes_argv()
    return [_absolute_hermes_path(path)]


def _resolve_hermes_argv() -> list[str]:
    """Resolve the ``hermes`` invocation as argv for ``Popen``: ``$HERMES_BIN``
    (path-like -> absolute; bare names keep PATH semantics, never a
    same-directory file), then the running interpreter's ``sys.executable -m
    hermes_cli.main`` (exactly this install; also covers shim-less cron,
    systemd ``User=``, launchd), then ``which("hermes")`` (Windows: safe PATH
    search, batch shims fall back to the module form) only when ``hermes_cli``
    is not importable. The module argv must win over PATH: a PATH-first lookup
    lets an attacker-planted ``hermes`` shadow the running install (#111569).
    Mirrors ``gateway.run._resolve_hermes_bin``; local because ``hermes_cli``
    sits below ``gateway`` in the dependency order.
    """
    import importlib.util
    import shutil

    env_bin = os.environ.get("HERMES_BIN", "").strip()
    if env_bin:
        if _looks_like_path(env_bin):
            return _hermes_path_argv(env_bin)
        resolved_env_bin = _safe_which_no_cwd(env_bin)
        if resolved_env_bin:
            return _hermes_path_argv(resolved_env_bin)
        return _module_hermes_argv()

    try:
        if importlib.util.find_spec("hermes_cli") is not None:
            return _module_hermes_argv()
    except Exception:
        pass

    hermes_bin = _safe_which_no_cwd("hermes") if _kb._IS_WINDOWS else shutil.which("hermes")
    if hermes_bin:
        return _hermes_path_argv(hermes_bin)
    return _module_hermes_argv()


def _worker_terminal_timeout_env(
    max_runtime_seconds: Optional[int],
    current_timeout: Optional[str],
) -> Optional[str]:
    """``kanban_db_worker_env.worker_terminal_timeout_env`` (kept as the module's public name:
    ``gateway.session_kanban`` and ``kanban_db_context`` import it from here)."""
    return _kbenv.worker_terminal_timeout_env(max_runtime_seconds, current_timeout)


@contextlib.contextmanager
def _worker_profile_scope(hermes_home: str, *, bind_home: bool = True):
    """Bind an assigned profile's runtime scope (secrets + terminal policy, optionally home) for
    one dispatch-side read or spawn-env build.

    The dispatcher runs detached from any turn, so nothing binds a profile for it: ``load_config``,
    the toolset probes' ``get_secret`` reads and ``build_subprocess_env``'s passthrough resolution
    all fall back to the LAUNCH profile's ambient ``os.environ`` / ``TERMINAL_*``. Binding was
    previously conditional on ``is_multiplex_active()``, so on a single-profile host a worker for
    profile B was built entirely from the dispatcher's own environment.

    ``bind_home=False`` for the spawn-env build: which variables may cross into a child is the
    DISPATCHER's ``terminal.env_passthrough`` policy (#109494, read through the home override) —
    only their VALUES come from the assignee's scope, so that branch binds the secret scope alone.
    Toolset resolution binds the home and the terminal policy, as it always has.

    The secret mapping is never widened: a profile that is not this process's own home gets its own
    ``.env`` + external sources ONLY, while the launch home keeps its established
    env-over-``.env`` precedence (``launch_secret_scope``) so systemd / ``op run`` injection still
    resolves for a standalone dispatcher.
    """
    from agent.secret_scope import build_profile_secret_scope, reset_secret_scope, set_secret_scope
    from hermes_constants import get_process_hermes_home, reset_hermes_home_override, set_hermes_home_override
    from tools.terminal_scope import install_profile_terminal_scope, reset_terminal_scope
    from tui_gateway.launch_profile_policy import launch_secret_scope, launch_terminal_env

    home = Path(hermes_home)
    is_launch_home = str(home.resolve()) == str(Path(get_process_hermes_home()).resolve())
    home_token = secret_token = terminal_token = None
    try:
        home_token = set_hermes_home_override(str(home)) if bind_home else None
        secret_token = set_secret_scope(
            launch_secret_scope(home) if is_launch_home else build_profile_secret_scope(home),
            profile_home=None if is_launch_home else str(home))
        terminal_token = install_profile_terminal_scope(
            home, env_overlay=launch_terminal_env() if is_launch_home else None) if bind_home else None
        yield
    finally:
        if terminal_token is not None:
            reset_terminal_scope(terminal_token)
        if secret_token is not None:
            reset_secret_scope(secret_token)
        if home_token is not None:
            reset_hermes_home_override(home_token)


def _resolve_worker_cli_toolsets(hermes_home: Optional[str]) -> Optional[list[str]]:
    """Return the assigned profile's effective CLI toolsets for a worker.

    Resolved at dispatch time and passed as an explicit ``--toolsets`` pin so
    worker startup cannot fall back to a stale root/active-profile config or a
    profile whose top-level ``toolsets`` is only the kanban orchestrator
    surface. ``model_tools`` still appends the task-scoped kanban lifecycle
    tools when ``HERMES_KANBAN_TASK`` is set.
    """
    if not hermes_home:
        return None
    try:
        from hermes_cli.config import load_config
        from hermes_cli.tools_config import _get_platform_tools

        with _worker_profile_scope(hermes_home):
            cfg = load_config()
            toolsets = sorted(_get_platform_tools(cfg, "cli"))
        return toolsets or None
    except Exception as exc:
        _kb._log.debug(
            "kanban worker: could not resolve CLI toolsets for HERMES_HOME=%r (%s)",
            hermes_home,
            exc,
        )
        return None


_retagged_workspace_roots: set[str] = set()

def _retag_legacy_worker_sessions(workspaces_root_path: str) -> None:
    """Reclaim pre-tag worker rows in state.db so they leave the session lists.

    Best-effort: the durable gate is ``state_meta`` in
    ``retag_kanban_worker_sessions``; the in-process set avoids reopening
    state.db on every spawn. A tick must never fail because a session DB was
    busy or missing.
    """
    if workspaces_root_path in _retagged_workspace_roots:
        return
    try:
        from hermes_state_registry import acquire, release_or_close

        # Inside the gateway the dispatcher shares the process's registry handle; a bare
        # SessionDB() here was one more writer connection on the same state.db (#100896).
        db = acquire()
        try:
            db.retag_kanban_worker_sessions(workspaces_root_path)
        finally:
            release_or_close(db)
        _retagged_workspace_roots.add(workspaces_root_path)
    except Exception as exc:
        _kb._log.debug("kanban worker: legacy session retag skipped (%s)", exc)


def _worker_argv(task: Task, profile_arg: str, hermes_home: Optional[str]) -> list[str]:
    """The profile owner executes; this subprocess only waits for its receipt."""
    import sys
    return [sys.executable, "-P", "-m", "hermes_cli.kanban_worker_client"]


def _open_worker_log(task: Task, board: Optional[str]):
    """Append-mode per-task log (a re-run on unblock appends, never overwrites),
    rotated first. Anchored at the board root (not the shared kanban root) so
    `hermes kanban log` reads its own file and boards sharing task ids don't
    collide."""
    log_dir = _kb.worker_logs_dir(board=board)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{task.id}.log"
    from hermes_cli.kanban_worker_log import rotate_worker_log, worker_log_rotation_config
    rotate_worker_log(log_path, *worker_log_rotation_config())
    return open(log_path, "ab")


def _restart_safe_worker_argv(task: Task, command: list[str]) -> list[str]:
    """Wrap a systemd-hosted dispatcher's worker in the shared restart-safe scope.

    Kanban workers are long-lived agentic runs that outlive the dispatcher
    tick, so they never take cron's degraded mode under the managed gateway:
    ``require_restart_safe_scope=True`` makes the helper raise
    ``RestartSafeScopeUnavailable`` there (an infrastructure spawn failure the
    dispatcher does not charge to the card). Under any other systemd unit
    (``Type=oneshot`` dispatch timers, #113612) ``outlives_parent=True`` gets the
    worker its own scope so the unit's cgroup teardown cannot kill it.
    """
    from tools.process_registry import restart_safe_gateway_child_argv

    if task.current_run_id is None:
        # Outside managed systemd this is harmless, but a managed dispatch must
        # never mint an untraceable worker.  Check topology through the shared
        # helper first, using a placeholder suffix that cannot be launched.
        dispatch = restart_safe_gateway_child_argv(
            command,
            unit_suffix=f"kanban-{task.id}-run-missing",
            require_restart_safe_scope=True,
            outlives_parent=True,
        )
        if dispatch.mode != "in_process":
            raise RuntimeError(
                "cannot create restart-safe systemd scope for Kanban worker: "
                "the claimed task has no current run id"
            )
        return command

    return restart_safe_gateway_child_argv(
        command,
        unit_suffix=f"kanban-{task.id}-run-{task.current_run_id}",
        require_restart_safe_scope=True,
        outlives_parent=True,
    ).argv


def _default_spawn(task: Task, workspace: str, *, board: Optional[str] = None) -> Optional[int]:
    """Fire-and-forget ``hermes -p <profile> chat -q ...`` subprocess.

    Returns the child's PID so the dispatcher can detect crashes before the
    claim TTL expires; completion is still observed via the worker's own
    ``complete`` / ``block`` transitions. ``board`` pins the child's
    ``HERMES_KANBAN_DB`` / ``HERMES_KANBAN_BOARD`` / workspaces_root to the
    board the task was claimed from, so workers cannot see other boards.
    """
    if not task.assignee:
        raise ValueError(f"task {task.id} has no assignee")

    from hermes_cli.profiles import normalize_profile_name, resolve_profile_env

    profile_arg = normalize_profile_name(task.assignee)

    from agent.secret_scope import is_multiplex_active
    from tools.environments.local import _is_routed_home, build_subprocess_env, strip_launch_profile_env

    try:
        profile_home = resolve_profile_env(profile_arg)
    except FileNotFoundError:
        # No profile dir (isolated test fixtures) — the CLI resolves it from
        # HERMES_PROFILE (set below) instead.
        profile_home = None

    # Scrub for a ROUTED home, not only under multiplex: the authority test is "does this worker act
    # for another profile", exactly as served_profile_child_env decides it (tools/environments/local.py).
    # Gating on the gateway-wide flag left B's worker inheriting the dispatcher's own OPENAI_API_KEY and
    # systemd-injected tokens on every single-profile host.
    routed = bool(profile_home) and _is_routed_home(profile_home)
    # build_subprocess_env's secret scrub resolves terminal.env_passthrough vars through get_secret(),
    # which without a bound scope reads the LAUNCH profile's ambient environment for a worker spawned
    # on B's behalf (and raises under multiplex) — so bind B's secret scope around the build.
    with (_worker_profile_scope(profile_home, bind_home=False) if profile_home
          else contextlib.nullcontext()):
        env = build_subprocess_env(
            scrub_secrets=is_multiplex_active() or routed,
            inherit_profile_home=True,
        )
    # The dispatcher is detached from every conversation; its worker must never
    # inherit routing mirrored by a previous gateway turn.
    from gateway.session_context import _VAR_MAP
    for key in _VAR_MAP:
        env.pop(key, None)
    # Do not propagate an attestation as a confirmed worker identity.

    # Inject HERMES_HOME so the worker reads the profile-scoped config.yaml:
    # without it the child's get_hermes_home() falls back to the DEFAULT
    # profile root because `hermes -p` applies its override before
    # hermes_constants is imported.
    if profile_home:
        env["HERMES_HOME"] = profile_home
        # A multiplexer dispatching for another profile must not hand it the launch
        # profile's .env settings / TERMINAL_* policy — a standalone dispatcher never would.
        strip_launch_profile_env(env, profile_home)
    if task.tenant:
        env["HERMES_TENANT"] = task.tenant
    env["HERMES_KANBAN_TASK"] = task.id
    env["HERMES_KANBAN_WORKSPACE"] = workspace
    # Tag the session `kanban` so session-browsing surfaces filter it out by
    # source instead of rendering one sidebar row per attempt.
    env["HERMES_SESSION_SOURCE"] = "kanban"
    # TERMINAL_CWD takes precedence over process cwd in file_tools and
    # build_context_files_prompt; without it relative writes land in the gateway
    # user's home and workers load the gateway's AGENTS.md. file_tools rejects
    # relative / sentinel values, so only set a real absolute directory.
    # Pin TERMINAL_CWD to the task's workspace so the worker's file tools and context-file loader anchor on
    # the workspace, not whatever cwd the dispatching gateway happened to export. The worker subprocess is
    # already launched with cwd=workspace, but TERMINAL_CWD takes precedence over the process cwd in both
    # file_tools._resolve_base_dir (#41312 — relative write_file paths were landing in the gateway user's
    # home) and build_context_files_prompt (#34619 — workers loaded the dispatching gateway's AGENTS.md
    # instead of the task's). Setting it to the workspace fixes both: the workspace is where the task's work
    # actually happens.
    if workspace and os.path.isabs(workspace) and os.path.isdir(workspace):
        env["TERMINAL_CWD"] = workspace
    if task.branch_name:
        env["HERMES_KANBAN_BRANCH"] = task.branch_name
    if task.current_run_id is not None:
        env["HERMES_KANBAN_RUN_ID"] = str(task.current_run_id)
    if task.claim_lock:
        env["HERMES_KANBAN_CLAIM_LOCK"] = task.claim_lock
    # Goal-loop mode (Ralph-style /goal judge loop in cli.py quiet-mode path).
    # Only set when enabled so non-goal tasks keep a clean env.
    if task.goal_mode:
        env["HERMES_KANBAN_GOAL_MODE"] = "1"
        if task.goal_max_turns is not None:
            env["HERMES_KANBAN_GOAL_MAX_TURNS"] = str(int(task.goal_max_turns))
    for var in ("TERMINAL_TIMEOUT", "TERMINAL_MAX_FOREGROUND_TIMEOUT"):
        override = _worker_terminal_timeout_env(task.max_runtime_seconds, env.get(var))
        if override is not None:
            env[var] = override
    # Pin the board DB + workspaces root so the worker's kanban paths still
    # match after `hermes -p` rewrites HERMES_HOME (symlink / Docker layouts).
    env["HERMES_KANBAN_DB"] = str(_kb.kanban_db_path(board=board))
    env["HERMES_KANBAN_WORKSPACES_ROOT"] = str(_kb.workspaces_root(board=board))
    # Board slug — defense-in-depth pin if a path is resolved without the
    # DB / workspaces env vars.
    env["HERMES_KANBAN_BOARD"] = _kb._normalize_board_slug(board) or _kb.get_current_board()
    # kanban_comment reads HERMES_PROFILE for its default author; `-p` alone
    # doesn't set the env var.
    env["HERMES_PROFILE"] = profile_arg
    # This is the grant boundary: the dispatcher assigned this new worker's task.
    from agent.delegation_context import DELEGATED_CHILD_ENV_MARKER
    env.pop(DELEGATED_CHILD_ENV_MARKER, None)
    # `--cli` is the highest-precedence TUI override; dropping HERMES_TUI covers
    # older hermes builds on PATH that predate the flag's precedence.
    env.pop("HERMES_TUI", None)

    cmd = _worker_argv(task, profile_arg, env.get("HERMES_HOME"))
    # The worker is `-m hermes_cli.kanban_worker_client`: Hermes itself, with no console-script
    # bootstrap. The routed-profile scrub above strips Hermes-owned PYTHONPATH entries (user
    # children must not see our tree), so a PYTHONPATH-launched dispatcher spawned a child that
    # died on `No module named 'hermes_cli'` before it ever reached the owner. Same pin as cron's
    # external worker (#112729): applied to the sanitized env, after every other decision stands.
    from cron.scheduler_worker_env import pin_hermes_tree_on_pythonpath
    env = pin_hermes_tree_on_pythonpath(env, Path(__file__).resolve().parent.parent)
    # A worker spawned by a managed systemd gateway must leave the gateway's
    # cgroup before startup; otherwise restarting the service kills the worker
    # that is performing the handoff.
    cmd = _restart_safe_worker_argv(task, cmd)
    from tools.process_registry import systemd_user_bus_env
    env = systemd_user_bus_env(env)
    log_f = _open_worker_log(task, board)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=workspace if os.path.isdir(workspace) else None,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,  # detached-spawn: ok — restart-safe kanban worker, must survive the dispatcher
            creationflags=subprocess.CREATE_NO_WINDOW if _kb._IS_WINDOWS else 0,
        )
    except FileNotFoundError:
        log_f.close()
        raise RuntimeError(
            "`hermes` executable not found on PATH. "
            "Install Hermes Agent or activate its venv before running the kanban dispatcher."
        )
    # Intentionally NOT closing log_f: the child keeps writing after return;
    # the OS-level FD stays open in the child until it exits.
    if _kb._IS_WINDOWS:
        _live_worker_procs[proc.pid] = proc
    return proc.pid


# ---------------------------------------------------------------------------
# Long-lived dispatcher daemon
# ---------------------------------------------------------------------------

def run_daemon(
    *,
    interval: float = 60.0,
    max_spawn: Optional[int] = None,
    failure_limit: int = DEFAULT_FAILURE_LIMIT,
    stop_event=None,
    on_tick=None,
    should_hold=None,
) -> None:
    """Run the dispatcher in a loop until interrupted.

    Calls :func:`dispatch_once` every ``interval`` seconds; exits cleanly on
    SIGINT / SIGTERM so it is systemd-friendly. ``stop_event`` and ``on_tick``
    are test hooks. Each tick resolves ``kanban.max_in_progress`` exactly like
    the gateway dispatcher and ``hermes kanban dispatch`` — the standalone
    daemon must not be the one uncapped entry point.

    ``should_hold`` is the same hold predicate the CLI pass and the gateway ask
    (maintenance window / update fence / drain request / pause). Without it this
    loop was a fourth door into the board during a planned restart: it kept
    claiming cards, so the drain it was supposed to be excluded from could never
    empty. A held tick claims nothing and does not advance ``on_tick``.
    """
    import threading

    if stop_event is None:
        stop_event = threading.Event()

    def _handle(_signum, _frame):
        stop_event.set()

    # Install handlers only on the main thread — tests call this inline from
    # worker threads and signal() would raise there.
    if threading.current_thread() is threading.main_thread():
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, _handle)

    while not stop_event.is_set():
        try:
            held = False
            if should_hold is not None:
                with contextlib.suppress(Exception):
                    held = bool(should_hold())
            if held:
                stop_event.wait(timeout=interval)
                continue
            # Re-resolved every tick (config load is mtime-cached) so operator
            # edits apply without a restart.
            max_in_progress = resolve_max_in_progress(configured_max_in_progress())
            with contextlib.closing(_kbc.connect()) as conn:
                res = dispatch_once(
                    conn,
                    max_spawn=max_spawn,
                    max_in_progress=max_in_progress,
                    failure_limit=failure_limit,
                )
            if on_tick is not None:
                with contextlib.suppress(Exception):
                    on_tick(res)
        except Exception:
            # Don't let any single tick kill the daemon.
            import traceback
            traceback.print_exc()
        stop_event.wait(timeout=interval)


# Late-bound origin namespace (see module docstring); imported LAST so this
# module is fully populated before ``kanban_db`` imports from it.
from hermes_cli import kanban_db as _kb
from hermes_cli import kanban_db_connect as _kbc
from hermes_cli import kanban_db_dispatch_split as _kbdsp
from hermes_cli import kanban_db_keypool as _kbkp
from hermes_cli import kanban_db_workspace as _kbw
