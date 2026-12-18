"""Evidence about whether a RUNNING attempt is doing work at all.

The dispatcher's only bounded reaction used to be the wall (``max_runtime_seconds``):
a worker that never got past its first model call still burned the full 90 minutes,
and did it four times in a row on one card (10.12.2026, ``t_86b934f6`` — four runs of
5415/5445/5451/5444 s against a 5400 s wall, ``PROGRESS.md`` saying
"ещё не было вызовов инструментов" throughout, a ``request_dump`` with
``max_retries_exhausted`` / ``APIConnectionError: Connection error.`` per run).

Waiting for the wall is the most expensive possible answer to that shape. This
module answers the two questions the sweeps need, from evidence the worker process
already leaves behind — no new writes on the hot path:

* **Did this run ever make a tool call?** ``agent.kanban_progress`` writes
  ``<workspace>/.hermes/progress-state.json`` once per iteration with the attempt's
  ``run_id`` and the newest tool round (``last_tool``). A worker blocked in its very
  first model call has ``run_id`` matching, ``step`` at 1 and ``last_tool`` NULL —
  positive evidence of "no step was ever taken". A file from an EARLIER run says
  nothing about this one and returns ``None`` (unknown), never a false "idle".
* **Is the model connection failing repeatedly?** The worker logs
  ``API call failed (attempt k/m) error_type=APIConnectionError ...`` per attempt;
  a trailing stretch of those means the transport, not the card, is the wall.

Everything here is read-only and best-effort: an unreadable workspace, an absent
log or a corrupt state file degrades to ``None``/``0`` ("no evidence"), never to
"the run is idle" — an absence used as proof would kill healthy work.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Optional

#: Defaults. A run that made no tool call ten minutes in cannot be doing the card's
#: work; five identical connection failures in a row is the measured outage shape of
#: 10.12.2026 (three request dumps per profile, all ``max_retries_exhausted``).
DEFAULT_IDLE_NO_TOOL_SECONDS = 600
DEFAULT_IDLE_CONNECTION_ERRORS = 5

#: Machine copy of the step anchor, written by ``agent.kanban_progress``.
STATE_REL = Path(".hermes") / "progress-state.json"

#: One failed model attempt as the worker log renders it (``agent.turn_recovery``).
_ATTEMPT_FAILED = re.compile(
    r"API call failed \(attempt \d+/\d+\)\s+error_type=(?P<type>\w+)", re.IGNORECASE,
)
_ATTEMPT_FAILED_HUMAN = re.compile(r"Attempt \d+/\d+ failed:", re.IGNORECASE)

#: The owner-prefixed line the gateway writes to ``<home>/logs/managed-worker.log``
#: (``gateway.session_managed_worker_log`` writes ``[pid N] <line>`` for every line),
#: so a reclaim read can narrow to THIS attempt's worker and not another's.
_PID_PREFIX = re.compile(r"^\[pid (\d+)\]")

#: Exception classes that mean "the transport dropped", not "the provider refused us".
#: Deliberately a closed set: a 401/402/403 is a credential/quota wall with its own
#: path (``terminal_provider``), and flattening the two would hide the fixable one.
TRANSPORT_ERROR_TYPES = frozenset({
    "APIConnectionError", "ConnectError", "ConnectionError", "ConnectionResetError",
    "RemoteProtocolError", "ReadTimeout", "ConnectTimeout", "APITimeoutError",
    "ReadError", "WriteError", "ProtocolError", "SSLError",
})

#: Substrings of an already-textual error (board ``last_failure_error``, event payload)
#: that name the same class of failure.
_TRANSPORT_TEXT = re.compile(
    r"APIConnectionError|Connection error|ConnectError|ConnectionResetError"
    r"|RemoteProtocolError|ReadTimeout|ConnectTimeout|APITimeoutError|ReadError",
    re.IGNORECASE,
)

#: Quota / platform causes that are equally "not the card's work".
QUOTA_TEXT = re.compile(r"\brate[_ ]?limit(ed)?\b|\b429\b|quota", re.IGNORECASE)

#: How much of the worker log the transport reading covers.
LOG_TAIL_BYTES = 16 * 1024


def _cfg_int(name: str, default: int) -> int:
    """``kanban.<name>`` from the live config, else ``default``.

    A broken or absent config must never make the sweep crash: the caller is a tick
    that would otherwise stop reclaiming every other card too.
    """
    try:
        from hermes_cli.config import load_config_readonly

        kanban_cfg = (load_config_readonly() or {}).get("kanban", {})
        value = kanban_cfg.get(name) if isinstance(kanban_cfg, dict) else None
        if value is None:
            return default
        parsed = int(value)
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return default
    return parsed if parsed > 0 else default


def idle_no_tool_seconds() -> int:
    """``kanban.idle_no_tool_seconds`` — the "no step at all" grace, in seconds."""
    return _cfg_int("idle_no_tool_seconds", DEFAULT_IDLE_NO_TOOL_SECONDS)


def idle_connection_errors() -> int:
    """``kanban.idle_connection_errors`` — consecutive transport failures that end a run."""
    return _cfg_int("idle_connection_errors", DEFAULT_IDLE_CONNECTION_ERRORS)


def read_progress_state(workspace: Optional[str | Path]) -> dict:
    """The attempt's machine anchor (``{}`` when absent/unreadable/garbage)."""
    if not workspace:
        return {}
    try:
        raw = (Path(workspace).expanduser() / STATE_REL).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


#: Relative location of the per-profile sink for managed-worker stderr
#: (``gateway.session_managed_worker_log.LOG_NAME``).
MANAGED_WORKER_LOG_REL = Path("logs") / "managed-worker.log"


def read_managed_worker_log_tail(
    profile_home: Optional[str | Path], tail_bytes: Optional[int] = None
) -> Optional[str]:
    """Tail of ``<profile_home>/logs/managed-worker.log``; ``None`` when absent/unreadable.

    Best-effort like ``read_progress_state``: a missing/private log degrades to ``None``
    (\"no evidence\"), never to \"the run is idle\". Every line carries a ``[pid N]``
    prefix owned by the gateway, so the caller narrows with ``count_trailing_transport_errors``'s
    ``pid`` filter rather than trusting whole-file text.
    """
    if not profile_home:
        return None
    path = Path(profile_home).expanduser() / MANAGED_WORKER_LOG_REL
    try:
        if not path.exists():
            return None
        if tail_bytes is None:
            return path.read_text(encoding="utf-8", errors="replace")
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > tail_bytes:
                f.seek(size - tail_bytes)
                # Skip the partial first line unless the window has no newline at all.
                probe = f.tell()
                if not f.readline().endswith(b"\n") and f.tell() >= size:
                    f.seek(probe)
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return None


def had_tool_progress(workspace: Optional[str | Path], run_id: Optional[int]) -> Optional[bool]:
    """Whether THIS run has made a tool call yet.

    ``True`` — a tool round is recorded; ``False`` — the anchor belongs to this run
    and names no tool round; ``None`` — no evidence either way (no anchor, an anchor
    from an earlier attempt, an unreadable file). Only a positive ``False`` may end a
    run: unknown must never be read as idle.
    """
    state = read_progress_state(workspace)
    if not state or run_id is None:
        return None
    try:
        recorded_run = state.get("run_id")
        recorded_run = int(recorded_run) if recorded_run is not None else None
    except (TypeError, ValueError):
        return None
    if recorded_run is None or recorded_run != int(run_id):
        return None
    return bool(state.get("last_tool"))


def count_trailing_transport_errors(log_text: Optional[str], *, pid: Optional[int] = None) -> int:
    """How many model attempts inside ``log_text`` failed on the transport.

    The log is append-only across re-runs, so only the newest attempt reading is
    meaningful: the count restarts at the newest successful tool/stream marker that
    follows a failure, which keeps one old outage from condemning a healthy run.

    When ``pid`` is given, only lines the gateway tagged ``[pid <pid>]`` are judged
    (``<home>/logs/managed-worker.log`` tags every line with the worker's pid), so
    this attempt reads only its own worker's failures and not a sibling's. The human
    form (``Attempt k/m failed: Connection error.``) carries no ``error_type=`` tag,
    so it is counted when the failure text itself names a transport error.
    """
    if not log_text:
        return 0
    seen = 0
    for line in log_text.splitlines():
        if pid is not None:
            match = _PID_PREFIX.match(line)
            if match is None or int(match.group(1)) != pid:
                continue  # another worker's line is irrelevant to THIS worker
        match = _ATTEMPT_FAILED.search(line)
        if match is not None:
            if match.group("type") in TRANSPORT_ERROR_TYPES:
                seen += 1
            # Any new failure line starts a fresh judgement window, healthy or not:
            # a 401 between two connection errors means the class changed.
            continue
        if _ATTEMPT_FAILED_HUMAN.search(line):
            # Human form carries no ``error_type=`` tag; count it only when the
            # rendered failure text names a transport (the live managed-worker.log
            # shape: ``Attempt k/m failed: Connection error.``), otherwise reset.
            seen = seen + 1 if is_transport_error(line) else 0
            continue
        if "Tool " in line or "tool completed" in line or "receiving stream response" in line:
            # Real work after the failures: the stretch is over.
            seen = 0
    return seen


def is_transport_error(text: Optional[str]) -> bool:
    """True when a stored error string names a model-transport failure."""
    return bool(text) and bool(_TRANSPORT_TEXT.search(str(text)))


def is_quota_error(text: Optional[str]) -> bool:
    """True when a stored error string names a quota/rate wall."""
    return bool(text) and bool(QUOTA_TEXT.search(str(text)))


def classify_useless_run(
    *,
    run_id: Optional[int],
    started_at: Optional[float],
    tool_progress: Optional[bool],
    transport_errors: int = 0,
    now: Optional[float] = None,
    no_tool_seconds: Optional[int] = None,
    min_connection_errors: Optional[int] = None,
) -> Optional[dict]:
    """Why this running attempt is doing nothing at all, or ``None``.

    ``tool_progress`` is ``kanban_run_progress.had_tool_progress`` — ``False`` only when
    this run's own anchor positively says no tool round happened; ``None`` (unknown) is
    never treated as idle. Returns ``{"reason": <slug>, "error": <one line>}``.
    Both triggers are the measured 10.12.2026 shapes; the wall stays the backstop for a
    run that really is working slowly.
    """
    now = time.time() if now is None else float(now)
    if started_at is None:
        return None
    elapsed = now - float(started_at)
    limit_s = no_tool_seconds or idle_no_tool_seconds_configured()
    if elapsed < limit_s:
        return None

    threshold = min_connection_errors or idle_connection_errors_configured()
    if transport_errors >= threshold:
        return {
            "reason": "transport_errors",
            "error": (
                f"model connection failed {transport_errors} times in a row "
                f"(APIConnectionError) within {int(elapsed)} s of run {run_id} — "
                f"the transport, not the card, is the wall; no more wall is spent on it"
            ),
            "transport_errors": transport_errors,
        }

    if tool_progress is False:
        return {
            "reason": "no_progress",
            "error": (
                f"no tool call registered in {int(elapsed)} s of run {run_id} — "
                f"the worker never began the card's work"
            ),
        }
    return None


def idle_no_tool_seconds_configured() -> int:
    """Alias kept explicit for callers that resolve the setting themselves."""
    return idle_no_tool_seconds()


def idle_connection_errors_configured() -> int:
    """Alias kept explicit for callers that resolve the setting themselves."""
    return idle_connection_errors()


def run_evidence(workspace: Optional[str | Path], run_id: Optional[int]) -> dict[str, Any]:
    """A compact evidence dict for events/metadata (no secrets, no paths)."""
    return {
        "tool_progress": had_tool_progress(workspace, run_id),
        "step": read_progress_state(workspace).get("step"),
    }


__all__ = [
    "DEFAULT_IDLE_CONNECTION_ERRORS",
    "DEFAULT_IDLE_NO_TOOL_SECONDS",
    "LOG_TAIL_BYTES",
    "TRANSPORT_ERROR_TYPES",
    "classify_useless_run",
    "count_trailing_transport_errors",
    "had_tool_progress",
    "idle_connection_errors",
    "idle_no_tool_seconds",
    "is_quota_error",
    "is_transport_error",
    "read_managed_worker_log_tail",
    "read_progress_state",
    "run_evidence",
]
