"""Per-call speed journal: aggregated JSONL rows, numbers only.

Why: ``state.db`` keeps no worker-session rows and ``agent.log`` lacks per-call
spend, so "does a run slow down after the first hour" was unverifiable. A row
per completed model call (t_e4effed2):

    {ts, session_id, iteration, out_tokens, latency_s, ctx_tokens, ...}

However the per-call row is ~290 B and one worker makes hundreds of calls an
hour — the journal was ~360 MiB/h, 14 % of gateway writes. So calls are folded
into ONE summary row per ``DEFAULT_SAMPLE`` calls (20): the row keeps
the call shape (ts, session_id, iteration, out_tokens=sum, latency_s=sum,
ctx_tokens=max, cache_read=sum, task_id, run_age_s) plus ``calls``,
``iter_from``, ``iter_to``. Per-call granularity is restored by setting
``DEFAULT_SAMPLE = 1`` (tests reload the module). The remainder of an unfinished
block is flushed when the session/task changes, on ``flush_pending()`` and at exit.

so a report can plot out_tokens/latency against run age (``run_age_s`` is joined
from ``kanban.db:task_runs.started_at``; the join result is cached per process).

Contract:
  * FAIL-OPEN — any error here is swallowed; the model call never breaks.
  * CHEAP — one ``os.write`` on an already-open fd; rotation is checked every
    ``_CHECK_EVERY`` writes, so the hot path is ~µs, not ms.
  * NO CONTENT — numbers and opaque ids only, never message text or secrets.
  * ROTATION — born with a size limit (П5 in durable/disk-hygiene/RULES.md):
    at ``max_bytes`` the current file becomes ``<name>.<stamp>.gz`` and a fresh
    one starts; ``keep`` newest generations are retained, the rest unlinked.

Overrides (tests / live demonstration): ``HERMES_CALL_SPEED_LOG`` (path),
``HERMES_CALL_SPEED_MAX_BYTES``, ``HERMES_CALL_SPEED_KEEP``; per-call rows:
``DEFAULT_SAMPLE = 1``.
"""

from __future__ import annotations

import atexit
import gzip
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

DEFAULT_PATH = Path("/home/hermes/.hermes/logs/worker-call-speed.jsonl")
DEFAULT_MAX_BYTES = 20 * 1024 * 1024  # same limit as the jsonl-log rotation class
DEFAULT_KEEP = 2
DEFAULT_SAMPLE = 20  # calls folded into one summary row
_CHECK_EVERY = 64

_lock = threading.Lock()
_fd: Optional[int] = None
_fd_path: Optional[str] = None
_writes_since_check = 0
_run_ages: dict[str, tuple[float, Optional[float]]] = {}
_pending: Optional[dict] = None  # current block of folded calls


def _journal_path() -> Path:
    raw = os.environ.get("HERMES_CALL_SPEED_LOG")
    return Path(raw) if raw else DEFAULT_PATH


def _max_bytes() -> int:
    try:
        return max(1024, int(os.environ.get("HERMES_CALL_SPEED_MAX_BYTES", DEFAULT_MAX_BYTES)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_BYTES


def _keep() -> int:
    try:
        return max(1, int(os.environ.get("HERMES_CALL_SPEED_KEEP", DEFAULT_KEEP)))
    except (TypeError, ValueError):
        return DEFAULT_KEEP


def _sample_every() -> int:
    """Calls folded into one summary row; 1 restores the per-call line.

    Module constant (not an env var): behaviour settings live in config, and the
    test seam is ``csl.DEFAULT_SAMPLE`` after reload.
    """
    return max(1, int(DEFAULT_SAMPLE))


def _task_started_at(task_id: str) -> Optional[float]:
    """``task_runs.started_at`` of the current (running) run, cached per task id.

    Read-only, cached, and failure-tolerant: no board, no task id, or a locked
    DB all yield ``None`` and the line simply carries no ``run_age_s``.
    """
    now = time.time()
    hit = _run_ages.get(task_id)
    if hit and now - hit[0] < 60:
        return hit[1]
    started: Optional[float] = None
    db = os.environ.get("HERMES_KANBAN_DB") or "/home/hermes/.hermes/kanban.db"
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0.05)
        try:
            row = con.execute(
                "SELECT started_at FROM task_runs WHERE task_id=? AND ended_at IS NULL "
                "ORDER BY started_at DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        finally:
            con.close()
        if row and row[0] is not None:
            started = float(row[0])
    except Exception:
        started = None
    _run_ages[task_id] = (now, started)
    return started


def rotate_if_needed(path: Path, *, limit: Optional[int] = None, keep: Optional[int] = None) -> Optional[Path]:
    """Roll ``path`` into ``<name>.<stamp>.gz`` when it exceeds ``limit`` bytes.

    Returns the generation path when a rotation happened, else ``None``.
    """
    limit = limit if limit is not None else _max_bytes()
    keep = keep if keep is not None else _keep()
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size < limit:
        return None
    data = path.read_bytes()
    stamp = time.strftime("%Y%m%dT%H%M%S")
    gen = path.with_name(f"{path.name}.{stamp}.gz")
    suffix = 1
    while gen.exists():
        gen = path.with_name(f"{path.name}.{stamp}-{suffix}.gz")
        suffix += 1
    with gzip.open(gen, "wb", compresslevel=6) as fh:
        fh.write(data)
    # Truncate in place: the writer fd keeps the same inode (copytruncate), so a
    # concurrent append from another process is not lost silently.
    with path.open("r+b") as fh:
        fh.seek(0)
        fh.truncate()
    for old in sorted(path.parent.glob(f"{path.name}.*.gz"))[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass
    return gen


def _open_fd(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)


def _close_fd() -> None:
    global _fd, _fd_path, _writes_since_check
    if _fd is not None:
        try:
            os.close(_fd)
        except OSError:
            pass
    _fd = None
    _fd_path = None
    _writes_since_check = 0


def _write_line(row: dict) -> None:
    """Append one JSONL row on the open fd; caller holds ``_lock``."""
    global _fd, _fd_path, _writes_since_check
    line = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    path = _journal_path()
    if _fd is None or _fd_path != str(path):
        _close_fd()
        _fd = _open_fd(path)
        _fd_path = str(path)
    os.write(_fd, line)
    _writes_since_check += 1
    if _writes_since_check >= _CHECK_EVERY:
        _writes_since_check = 0
        try:
            if rotate_if_needed(path) is not None:
                _close_fd()  # reopen the truncated inode on next write
        except OSError:
            pass


def _row_from_pending(pend: dict) -> dict:
    row = {
        "ts": round(pend["start"], 3),
        "session_id": pend["session_id"],
        "iteration": pend["iter_from"],
        "out_tokens": pend["out_tokens"],
        "latency_s": round(pend["latency_s"], 3),
        "ctx_tokens": pend["ctx_tokens"],
        "cache_read": pend["cache_read"],
        "model": pend["model"],
        "provider": pend["provider"],
        "task_id": pend["task_id"],
        "run_age_s": pend["max_run_age_s"],
        "calls": pend["calls"],
    }
    if pend["calls"] > 1 or pend["iter_to"] != pend["iter_from"]:
        row["iter_from"] = pend["iter_from"]
        row["iter_to"] = pend["iter_to"]
    return row


def _flush_pending_locked() -> None:
    """Emit the folded block as one summary row (caller holds ``_lock``)."""
    global _pending
    if not _pending:
        return
    row = _row_from_pending(_pending)
    _pending = None
    _write_line(row)


def flush_pending() -> None:
    """Write the accumulated block now (fail-open); called at exit and on task switch."""
    try:
        with _lock:
            _flush_pending_locked()
    except OSError:
        return  # fail-open: an unwritable journal must not break exit or a model call


atexit.register(flush_pending)


def log_call(
    *, session_id: str, iteration: int, out_tokens: int, latency_s: float,
    ctx_tokens: int, model: str = "", provider: str = "", task_id: str = "",
    cache_read_tokens: int = 0, ts: Optional[float] = None,
) -> None:
    """Fold one call into the pending block; emit a row every ``_sample_every()`` calls.

    Never raises. Setting the module constant ``DEFAULT_SAMPLE = 1`` makes every
    call its own row (it is a constant, not an env var; tests reload the module).
    """
    global _pending
    try:
        now = time.time() if ts is None else float(ts)
        task = task_id or os.environ.get("HERMES_KANBAN_TASK", "")
        started = _task_started_at(task) if task else None
        step = _sample_every()
        with _lock:
            pend = _pending
            if pend and (pend["session_id"] != (session_id or "") or pend["task_id"] != task):
                _flush_pending_locked()  # session/task switched: close the old block
                pend = None
            if pend is None:
                pend = {
                    "start": now, "iter_from": int(iteration), "iter_to": int(iteration),
                    "calls": 0, "out_tokens": 0, "latency_s": 0.0,
                    "ctx_tokens": 0, "cache_read": 0, "max_run_age_s": None,
                    "session_id": session_id or "", "model": model or "",
                    "provider": provider or "", "task_id": task,
                }
                _pending = pend
            pend["calls"] += 1
            pend["iter_to"] = max(pend["iter_to"], int(iteration))
            pend["out_tokens"] += int(out_tokens)
            pend["latency_s"] += float(latency_s)
            pend["ctx_tokens"] = max(pend["ctx_tokens"], int(ctx_tokens))
            pend["cache_read"] += int(cache_read_tokens)
            if started:
                age = round(now - started, 1)
                prev = pend["max_run_age_s"]
                pend["max_run_age_s"] = age if prev is None else max(prev, age)
            if pend["calls"] >= step:
                row = _row_from_pending(pend)
                _pending = None
                _write_line(row)
    except Exception:
        # Fail-open is the contract: a journal fault must never break a model call.
        pass
