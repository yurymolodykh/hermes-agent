"""Per-call speed journal: one JSONL line per model response, numbers only.

Why: ``state.db`` keeps no worker-session rows and ``agent.log`` lacks per-call
spend, so "does a run slow down after the first hour" was unverifiable. This
module writes one line per completed model call:

    {ts, session_id, iteration, out_tokens, latency_s, ctx_tokens, ...}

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
``HERMES_CALL_SPEED_MAX_BYTES``, ``HERMES_CALL_SPEED_KEEP``.
"""

from __future__ import annotations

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
_CHECK_EVERY = 64

_lock = threading.Lock()
_fd: Optional[int] = None
_fd_path: Optional[str] = None
_writes_since_check = 0
_run_ages: dict[str, tuple[float, Optional[float]]] = {}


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


def log_call(
    *, session_id: str, iteration: int, out_tokens: int, latency_s: float,
    ctx_tokens: int, model: str = "", provider: str = "", task_id: str = "",
    cache_read_tokens: int = 0, ts: Optional[float] = None,
) -> None:
    """Append one call line. Never raises. Extra keys are numbers/ids only."""
    global _fd, _fd_path, _writes_since_check
    try:
        now = time.time() if ts is None else float(ts)
        task = task_id or os.environ.get("HERMES_KANBAN_TASK", "")
        started = _task_started_at(task) if task else None
        row = {
            "ts": round(now, 3),
            "session_id": session_id or "",
            "iteration": int(iteration),
            "out_tokens": int(out_tokens),
            "latency_s": round(float(latency_s), 3),
            "ctx_tokens": int(ctx_tokens),
            "cache_read": int(cache_read_tokens),
            "model": model or "",
            "provider": provider or "",
            "task_id": task,
            "run_age_s": round(now - started, 1) if started else None,
        }
        line = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        path = _journal_path()
        with _lock:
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
    except Exception:
        # Fail-open is the contract: a journal fault must never break a model call.
        pass
