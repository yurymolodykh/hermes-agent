"""A model-free progress trail for a Kanban card's working tree.

Why this exists
---------------
``PROGRESS.md`` is the card's agreed hand-off file, but until now only the MODEL
wrote it — and a slow model writes it late, if at all. The 7-day board census
(28.11.2026) tells what that costs: of 1246 runs, 105 ended ``interrupted``, 78
``timed_out``, 21 ``reclaimed`` and 16 ``owner_lost``; where the workspace still
existed, most had no machine-readable trace of the step they died on, so the
successor attempt started from the card body alone.

This module adds the missing half: the WORKER PROCESS (never the model, never a
tool call it has to remember) keeps a bounded, atomic record of how far the run
got, and parks it where both a human and the next attempt look:

* ``PROGRESS.md`` — a delimited auto block, so a SIGKILLed run still leaves a
  readable trail beside the model's own notes (which are preserved verbatim);
* ``.hermes/progress-state.json`` — the machine copy: run id, step ordinal,
  last tool round, tree summary. It survives even when the model never wrote
  anything, and it is what a successor reads to CONTINUE the numbering instead
  of restarting at step 1;
* ``tasks.current_step_key`` / ``task_runs.step_key`` — the same anchor on the
  board, so a continuation is visible in ``task_runs`` (the successor run
  inherits the key instead of opening a fresh ``step-1``).

Everything here is best-effort and bounded: a read-only workspace, an absent
board, or a corrupt state file degrades to "no trail this tick" and never fails
the turn. Writes are atomic (tmp + ``os.replace``) so a kill mid-write cannot
truncate PROGRESS.md into a file the next attempt would trust.

Cost: the caller (``agent.turn_iteration_prep.prepare_iteration``, once per
iteration) pays one in-process timestamp compare. File I/O happens at most once
per ``PROGRESS_INTERVAL_S`` seconds or ``PROGRESS_STEP_DELTA`` steps.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

#: Delimiters of the machine-owned block inside ``PROGRESS.md``. Everything
#: between them is rewritten on each save; everything OUTSIDE them (the model's
#: own notes) is preserved byte for byte.
BLOCK_BEGIN = "<!-- hermes:auto-progress:begin -->"
BLOCK_END = "<!-- hermes:auto-progress:end -->"

#: Machine copy of the anchor, relative to the card's workspace.
STATE_REL = Path(".hermes") / "progress-state.json"

#: Default cadence: whichever comes first.
PROGRESS_INTERVAL_S = 600.0
PROGRESS_STEP_DELTA = 5

#: Cap on the PROGRESS.md we read before splicing the block back in. A card is
#: not expected to exceed this; a bigger file is truncated from the HEAD (the
#: newest notes normally live at the top of what the worker appends) and the
#: truncation is stated in the block rather than hidden.
_MAX_READ_BYTES = 128 * 1024

#: Per-process throttle memory: ``task_id -> (monotonic_at_last_write, raw step at
#: last write)``. The raw step (not the effective, resume-adjusted number) is what
#: the cadence compares: a resumed card inherits a large ``prev_step``, so comparing
#: against the effective number would make "5 more steps" unreachable forever.
_LAST: dict[str, tuple[float, int]] = {}

#: Whether the last write of that task carried a tool round. The idle guard reads
#: ``last_tool`` from the anchor and ends a run when it is empty, so the FIRST tool
#: round of an attempt must reach the file immediately — waiting for the shared
#: cadence means the anchor keeps saying "no tool yet" until the guard's own limit
#: expires, and a healthy run dies as ``no_progress``.
_LAST_HAD_TOOL: dict[str, bool] = {}


def _env_float(name: str, default: float) -> float:
    try:
        raw = (os.environ.get(name) or "").strip()
        return float(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        raw = (os.environ.get(name) or "").strip()
        return int(raw) if raw else default
    except (TypeError, ValueError):
        return default


def progress_interval_s() -> float:
    return max(_env_float("HERMES_PROGRESS_INTERVAL_S", PROGRESS_INTERVAL_S), 1.0)


def progress_step_delta() -> int:
    return max(_env_int("HERMES_PROGRESS_STEP_DELTA", PROGRESS_STEP_DELTA), 1)


def state_path(workspace: Path) -> Path:
    return Path(workspace) / STATE_REL


def progress_path(workspace: Path) -> Path:
    return Path(workspace) / "PROGRESS.md"


def _atomic_write(path: Path, text: str) -> bool:
    """Write ``text`` to ``path`` through a sibling tmp file + ``os.replace``.

    A SIGKILL between the tmp write and the replace leaves the previous version
    intact — never a half file the next attempt would treat as the truth.
    """
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def read_state(workspace: Path) -> dict:
    """The machine anchor of the last run in this workspace; ``{}`` when absent/unreadable."""
    try:
        raw = state_path(workspace).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _previous_step(workspace: Path) -> tuple[int, Optional[int]]:
    """``(step, run_id)`` the last run in this workspace reached; ``(0, None)`` when new.

    This is what makes a continuation a CONTINUATION: the successor starts
    numbering where the killed attempt stopped instead of at 1.
    """
    state = read_state(workspace)
    try:
        step = int(state.get("step") or 0)
    except (TypeError, ValueError):
        step = 0
    run_id = state.get("run_id")
    try:
        run_id = int(run_id) if run_id is not None else None
    except (TypeError, ValueError):
        run_id = None
    return max(step, 0), run_id


def _tree_summary(workspace: Path) -> Optional[str]:
    """One line about the working tree, so the trail says whether work is at risk.

    Skip for a workspace of a hundred thousand files (a mounted repo root): the
    point is a readable hint, not a census, and the caller is on a turn path.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(workspace), "status", "--porcelain", "--untracked-files=normal"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=8, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return "дерево чистое (незакоммиченных изменений нет)"
    return f"{len(lines)} изменённых/новых путей (незакоммичено)"


def _render_block(state: dict, *, truncation_note: Optional[str] = None) -> str:
    """The delimited markdown block a human (and the next attempt) reads."""
    started = state.get("started_at")
    updated = state.get("updated_at")
    tool = state.get("last_tool") or "(ещё не было вызовов инструментов)"
    step = state.get("step")
    run_id = state.get("run_id")
    pid = state.get("pid")
    resumed_from = state.get("resumed_from_step")
    lines = [
        BLOCK_BEGIN,
        "## Авто-след прогона (пишется процессом воркера, без участия модели)",
        "",
        f"- прогон: `{run_id}` (pid {pid}), шаг: `{step}`, начат: {_fmt_ts(started)}",
        f"- последний завершённый шаг: {_fmt_ts(state.get('last_step_at'))} — `{tool}`",
        f"- продолжение с: `{resumed_from}`" if resumed_from else "- продолжение с: (это первый прогон в этом дереве)",
        f"- дерево: {state.get('tree') or 'нет сведений'}",
        f"- обновлено: {_fmt_ts(updated)} (каждые "
        f"{int(progress_interval_s())} с или {progress_step_delta()} шагов)",
    ]
    if truncation_note:
        lines.append(f"- внимание: {truncation_note}")
    lines.append(BLOCK_END)
    return "\n".join(lines) + "\n"


def _fmt_ts(ts: Any) -> str:
    try:
        value = float(ts)
    except (TypeError, ValueError):
        return "(нет)"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value))


def _splice_block(existing: str, block: str) -> str:
    """Replace the previous auto block in ``existing``, preserving every other byte."""
    begin = existing.find(BLOCK_BEGIN)
    end = existing.find(BLOCK_END)
    if begin != -1 and end != -1 and end > begin:
        head = existing[:begin].rstrip("\n")
        tail = existing[end + len(BLOCK_END):].lstrip("\n")
        return (head + "\n\n" if head else "") + block + ("\n" + tail if tail else "")
    if not existing.strip():
        return block
    # Keep the model's own notes first: they are the reasoning a successor reads.
    return existing.rstrip("\n") + "\n\n" + block


def _write_progress_md(workspace: Path, block: str) -> bool:
    path = progress_path(workspace)
    existing = ""
    note = None
    try:
        if path.is_file():
            size = path.stat().st_size
            raw = path.read_bytes()
            if size > _MAX_READ_BYTES:
                raw = raw[:_MAX_READ_BYTES]
                note = (
                    f"PROGRESS.md был больше {_MAX_READ_BYTES} байт и прочитан частично; "
                    "хвост файла не показан"
                )
            existing = raw.decode("utf-8", errors="replace")
    except OSError:
        existing = ""
    if note:
        # State it inside the machine block: text outside the markers is the model's
        # own notes and would accumulate one copy of this line per save.
        block = block.replace(BLOCK_END, f"\n{note}\n{BLOCK_END}", 1)
    return _atomic_write(path, _splice_block(existing, block))


def _board_anchor(task_id: str, run_id: Optional[int], step_key: Optional[str]) -> bool:
    """Publish the anchor on the board so ``task_runs`` shows a continuation.

    Opens its own short-lived connection: the worker process owns no board
    handle on this path, and the update must never join a bigger transaction.
    A read-only/missing board degrades to False — the file trail still stands.
    """
    db_path = (os.environ.get("HERMES_KANBAN_DB") or "").strip()
    if not db_path or not task_id:
        return False
    try:
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=5.0)
    except Exception:
        return False
    try:
        with conn:
            conn.execute(
                "UPDATE tasks SET current_step_key = ? WHERE id = ?",
                (step_key, task_id),
            )
            if run_id is not None:
                conn.execute(
                    "UPDATE task_runs SET step_key = ? "
                    "WHERE id = ? AND task_id = ? AND ended_at IS NULL",
                    (step_key, int(run_id), task_id),
                )
        return True
    except Exception:
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def maybe_record_progress(
    *,
    workspace: Optional[Path | str],
    task_id: Optional[str],
    run_id: Optional[int],
    step: int,
    last_tool: Optional[str] = None,
    force: bool = False,
) -> Optional[dict]:
    """Write the trail when the cadence says so; returns the state written, else None.

    Args:
        workspace: the card's working tree (``HERMES_KANBAN_WORKSPACE``).
        task_id/run_id: the board identity of THIS attempt.
        step: iterations completed so far in this attempt.
        last_tool: the newest tool round's names, for a human-readable "where was it".
        force: bypass the cadence (used by an explicit checkpoint path).

    Never raises: a broken path is simply "no trail this tick".
    """
    if not workspace or not task_id:
        return None
    workspace = Path(workspace)
    try:
        if not workspace.is_dir():
            return None
    except OSError:
        return None

    key = str(task_id)
    now_mono = time.monotonic()
    raw_step = int(step)
    last = _LAST.get(key)
    if not force and last is not None:
        wrote_mono, wrote_step = last
        # An anchor written without a tool round is evidence of nothing: the guard
        # downstream ends a run on it. The first real tool round therefore bypasses
        # the cadence and lands on disk at once.
        first_tool_round = bool(last_tool) and not _LAST_HAD_TOOL.get(key, False)
        if not first_tool_round and (now_mono - wrote_mono) < progress_interval_s() and (raw_step - wrote_step) < progress_step_delta():
            return None

    prev_step, prev_run = _previous_step(workspace)
    prev_state = read_state(workspace)
    # A different run id in the state file = a NEW attempt in the same tree: it
    # continues the numbering, it does not restart it.
    resumed_from = f"шаг {prev_step} прогона {prev_run}" if prev_step else None
    same_run = prev_run is not None and run_id is not None and int(prev_run) == int(run_id)
    effective_step = max(int(step), prev_step)
    started_at = prev_state.get("started_at") if same_run else None
    try:
        started_at = float(started_at) if started_at is not None else time.time()
    except (TypeError, ValueError):
        started_at = time.time()

    state = {
        "task_id": key,
        "run_id": int(run_id) if run_id is not None else None,
        "pid": os.getpid(),
        "step": effective_step,
        "started_at": started_at,
        "last_step_at": time.time(),
        "updated_at": time.time(),
        "last_tool": last_tool,
        "tree": _tree_summary(workspace),
        "resumed_from_step": resumed_from,
        "interval_s": progress_interval_s(),
        "step_delta": progress_step_delta(),
    }
    step_key = f"step-{effective_step}"

    saved_json = _atomic_write(
        state_path(workspace),
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    block = _render_block(state)
    saved_md = _write_progress_md(workspace, block)
    if os.environ.get("HERMES_KANBAN_DB"):
        _board_anchor(key, run_id, step_key)
    if saved_json or saved_md:
        _LAST[key] = (now_mono, raw_step)
        _LAST_HAD_TOOL[key] = bool(last_tool)
        state["step_key"] = step_key
        state["saved_progress_md"] = saved_md
        state["saved_state_json"] = saved_json
        return state
    return None


def resume_anchor(workspace: Optional[Path | str]) -> Optional[dict]:
    """The previous attempt's anchor as a successor should read it, or None.

    Read-only and side-effect free: the worker-context builder calls it before
    the first model call to say "you are continuing step N" out loud.
    """
    if not workspace:
        return None
    workspace = Path(workspace)
    try:
        if not workspace.is_dir():
            return None
    except OSError:
        return None
    step, run_id = _previous_step(workspace)
    if not step:
        return None
    state = read_state(workspace)
    return {
        "step": step,
        "step_key": f"step-{step}",
        "run_id": run_id,
        "last_tool": state.get("last_tool"),
        "updated_at": state.get("updated_at"),
        "tree": state.get("tree"),
    }
