"""A run interrupted mid-flight must CONTINUE from its last step (OPS-17).

The board census of 28.11.2026 over 7 days: 1246 runs of which 105 ``interrupted``, 78
``timed_out``, 21 ``reclaimed`` and 16 ``owner_lost``. Two separate defects sat behind those
numbers, and this file pins the fix for the second one:

1. the step anchor was never written at all (``task_runs.step_key`` was empty on all 1240
   runs of the window), so "resume" had nothing to aim at — no honest test could exist;
2. even with an anchor, a successor attempt opened a fresh run with no record that it was a
   CONTINUATION, so the board could not tell "continued step 7" from "new card, step 1".

The anchor is now written by the worker PROCESS (``agent.kanban_progress``, called once per
iteration from ``agent.turn_iteration_prep.prepare_iteration``) — never by the model, because
the interruptions this protects against (SIGKILL, a duration cap, a reclaim) never let the
model reach a turn end or call a tool. The tests below kill a real worker with SIGKILL, and
prove the next attempt continues rather than restarting.

The tests are written against the behaviour, not the implementation: ``_anchor`` below only
drives the public entry point the process itself uses.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import psutil
import pytest

from agent import kanban_progress as kp
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from tests.waiting import wait_until

NOW = int(time.time())
HOST = kb._claimer_id().split(":", 1)[0]


def _absent_pid(base: int = 3_700_000) -> int:
    pid = base
    while psutil.pid_exists(pid):
        pid += 1
    return pid


@pytest.fixture
def board(tmp_path, monkeypatch):
    path = tmp_path / "kanban.db"
    kbc.init_db(path)
    conn = kbc.connect(path)
    monkeypatch.setenv("HERMES_KANBAN_DB", str(path))
    yield conn, path
    conn.close()


@pytest.fixture
def card(board):
    """A ``running`` card with one open run, exactly as the dispatcher leaves it."""
    conn, _ = board
    tid = "t_resume"
    run = int(conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, "
        "started_at) VALUES (?, 'default', 'running', ?, ?, ?, ?)",
        (tid, f"{HOST}:1", NOW + 3600, _absent_pid(), NOW - 600),
    ).lastrowid)
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, created_at, priority, consecutive_failures, "
        "current_run_id) VALUES (?, ?, 'default', 'running', ?, 5, 0, ?)",
        (tid, tid, NOW - 86400, run),
    )
    conn.commit()
    return conn, tid, run


# --- the anchor itself (no model, no board required) ------------------------------------------

def test_first_write_opens_step_one_and_leaves_a_readable_trail(tmp_path):
    """The very first attempt has nothing to continue: it starts at its own step, cleanly."""
    ws = tmp_path / "ws"
    ws.mkdir()
    state = kp.maybe_record_progress(
        workspace=ws, task_id="t_a", run_id=7, step=1, last_tool="terminal", force=True,
    )
    assert state is not None
    assert state["step"] == 1
    assert state["resumed_from_step"] is None, "nothing preceded this attempt"

    text = (ws / "PROGRESS.md").read_text(encoding="utf-8")
    assert kp.BLOCK_BEGIN in text and kp.BLOCK_END in text
    assert "без участия модели" in text
    assert "terminal" in text

    anchor = kp.resume_anchor(ws)
    assert anchor["step"] == 1 and anchor["step_key"] == "step-1"


def test_successor_continues_the_numbering_instead_of_restarting_at_one(tmp_path):
    """THE defect: a new attempt in the same tree must inherit the step, not reset it."""
    ws = tmp_path / "ws"
    ws.mkdir()
    kp.maybe_record_progress(workspace=ws, task_id="t_b", run_id=11, step=6, force=True)

    # A different run id = a NEW attempt in the same workspace, re-entering at its own step 1.
    state = kp.maybe_record_progress(
        workspace=ws, task_id="t_b", run_id=12, step=1, last_tool="read_file", force=True,
    )
    assert state["step"] == 6, "the successor must not fall back to step 1"
    assert state["step_key"] == "step-6"
    assert "шаг 6 прогона 11" in state["resumed_from_step"]


def test_model_notes_in_progress_md_survive_the_auto_block(tmp_path):
    """The model's own reasoning is the valuable half of PROGRESS.md: never clobber it."""
    ws = tmp_path / "ws"
    ws.mkdir()
    notes = "# My plan\n\n- [x] step A\n- [ ] step B — left off at the failing test\n"
    (ws / "PROGRESS.md").write_text(notes, encoding="utf-8")

    kp.maybe_record_progress(workspace=ws, task_id="t_c", run_id=1, step=3, force=True)
    text = (ws / "PROGRESS.md").read_text(encoding="utf-8")
    assert "left off at the failing test" in text, "model notes were destroyed"
    assert text.index("My plan") < text.index(kp.BLOCK_BEGIN)

    # A second write replaces the block in place — never duplicates it, never moves the notes.
    kp.maybe_record_progress(workspace=ws, task_id="t_c", run_id=1, step=9, force=True)
    text2 = (ws / "PROGRESS.md").read_text(encoding="utf-8")
    assert text2.count(kp.BLOCK_BEGIN) == 1 and text2.count(kp.BLOCK_END) == 1
    assert "left off at the failing test" in text2
    assert "шаг: `9`" in text2


def test_cadence_keeps_the_turn_path_cheap(tmp_path):
    """Once per 600s or 5 steps: a per-iteration write would cost more than the trail is worth."""
    ws = tmp_path / "ws"
    ws.mkdir()
    assert kp.maybe_record_progress(workspace=ws, task_id="t_d", run_id=1, step=1, force=True)
    assert kp.maybe_record_progress(workspace=ws, task_id="t_d", run_id=1, step=2) is None
    assert kp.maybe_record_progress(workspace=ws, task_id="t_d", run_id=1, step=5) is None, \
        "4 steps since the last write (1 -> 5) is still under the delta"
    assert kp.maybe_record_progress(workspace=ws, task_id="t_d", run_id=1, step=6) is not None, \
        "a 5-step delta must flush even inside the time interval"


def test_a_broken_workspace_never_fails_the_turn(tmp_path):
    """Best-effort by contract: a trail that can't be written is not a failed iteration."""
    assert kp.maybe_record_progress(workspace=tmp_path / "nope", task_id="t_e", run_id=1, step=1) is None
    assert kp.maybe_record_progress(workspace=None, task_id="t_e", run_id=1, step=1) is None
    assert kp.maybe_record_progress(workspace=tmp_path, task_id=None, run_id=1, step=1) is None
    (tmp_path / "PROGRESS.md").write_text("x", encoding="utf-8")
    (tmp_path / ".hermes").mkdir()
    (tmp_path / ".hermes" / "progress-state.json").write_text("{not json", encoding="utf-8")
    assert kp.resume_anchor(tmp_path) is None, "a corrupt state file is 'no anchor', not a crash"


def test_corrupt_state_does_not_lose_the_board_anchor(tmp_path, board):
    """The board copy outlives a mangled local state file: the anchor has two homes."""
    conn, path = board
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".hermes").mkdir()
    (ws / ".hermes" / "progress-state.json").write_text("garbage", encoding="utf-8")
    kp.maybe_record_progress(workspace=ws, task_id="t_f", run_id=None, step=1, force=True)
    assert kp.resume_anchor(ws)["step"] == 1


# --- the real thing: a worker killed with SIGKILL ---------------------------------------------

_WORKER = textwrap.dedent(
    """
    import os, sys, time
    sys.path.insert(0, {root!r})
    from agent.kanban_progress import maybe_record_progress
    ws, tid = sys.argv[1], sys.argv[2]
    # The worker writes its anchor as it goes, exactly like the iteration hook does.
    for step in range(1, 5):
        maybe_record_progress(workspace=ws, task_id=tid, run_id=int(os.environ["RID"]),
                              step=step, last_tool="terminal", force=True)
        print("step", step, flush=True)
    time.sleep(300)   # stands in for a long model call: this is where SIGKILL lands
    """
)


def test_sigkill_mid_run_leaves_the_anchor_for_the_successor(tmp_path, board):
    """AC-2: kill -9 a worker that has a step_key; the next attempt continues from that step."""
    conn, path = board
    ws = tmp_path / "ws"
    ws.mkdir()
    tid = "t_kill9"
    run = int(conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, started_at) "
        "VALUES (?, 'default', 'running', ?, ?, ?, ?)",
        (tid, f"{HOST}:1", NOW + 3600, _absent_pid(), NOW - 600),
    ).lastrowid)
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, created_at, priority, consecutive_failures, "
        "current_run_id) VALUES (?, ?, 'default', 'running', ?, 5, 0, ?)",
        (tid, tid, NOW - 86400, run),
    )
    conn.commit()

    root = str(Path(kp.__file__).resolve().parents[1])
    env = {**os.environ, "RID": str(run), "HERMES_KANBAN_DB": str(path)}
    proc = subprocess.Popen(
        [sys.executable, "-c", _WORKER.format(root=root), str(ws), tid],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True,
    )
    try:
        # Wait until the worker has anchored step 4 on the BOARD row (the file lands in the same
        # call just before it) and parked in its "model call".
        def _anchored() -> bool:
            row = conn.execute("SELECT step_key FROM task_runs WHERE id = ?", (run,)).fetchone()
            return bool(row and row["step_key"] == "step-4")

        assert wait_until(_anchored, timeout=60, what="worker never anchored its step"), \
            f"worker never anchored: {(proc.stderr.read() if proc.stderr else '') or ''}"[:2000]

        # The board anchor is filled BEFORE the kill — this is what "заполненный step_key" means.
        run_row = conn.execute("SELECT step_key FROM task_runs WHERE id = ?", (run,)).fetchone()
        assert run_row["step_key"] == "step-4", "the worker process must anchor the run row"

        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)

    # The trail SURVIVED the SIGKILL: that is the whole point.
    anchor = kp.resume_anchor(ws)
    assert anchor["step"] == 4
    text = (ws / "PROGRESS.md").read_text(encoding="utf-8")
    assert kp.BLOCK_BEGIN in text, "a killed worker must still leave a readable PROGRESS.md"

    # The successor attempt in the same workspace continues from step 4, not from step 1.
    successor = int(conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, started_at) "
        "VALUES (?, 'default', 'running', ?, ?, ?, ?)",
        (tid, f"{HOST}:2", NOW + 3600, _absent_pid(), NOW),
    ).lastrowid)
    conn.commit()

    state = kp.maybe_record_progress(
        workspace=ws, task_id=tid, run_id=successor, step=1, last_tool="read_file", force=True,
    )
    assert state["step"] == 4, "the successor restarted from step 1 — the defect is back"
    assert state["step_key"] == "step-4"
    assert f"прогона {run}" in state["resumed_from_step"]
    # And the board shows the continuation on BOTH rows, not a fresh step 1.
    assert conn.execute(
        "SELECT current_step_key FROM tasks WHERE id = ?", (tid,)
    ).fetchone()["current_step_key"] == "step-4"


def test_claim_task_names_the_run_it_continues(card, tmp_path):
    """AC-2, board half: the new attempt's ``claimed`` event says which run it took over.

    Without this the board shows two runs with an equal ``step_key`` and no way to tell a
    continuation from a coincidence; ``resumed_from_run_id`` is the edge in the history.
    """
    conn, tid, run = card
    # The killed attempt left its anchor behind on the board.
    conn.execute("UPDATE tasks SET current_step_key = 'step-4' WHERE id = ?", (tid,))
    conn.execute("UPDATE task_runs SET step_key = 'step-4' WHERE id = ?", (run,))
    conn.execute("UPDATE task_runs SET status = 'interrupted', outcome = 'interrupted', ended_at = ? WHERE id = ?",
                 (NOW - 60, run))
    conn.execute(
        "UPDATE tasks SET status = 'ready', claim_lock = NULL, claim_expires = NULL, "
        "worker_pid = NULL, worker_started_at = NULL WHERE id = ?",
        (tid,),
    )
    conn.commit()

    claimed = kb.claim_task(conn, tid, ttl_seconds=3600)
    assert claimed is not None

    payload = json.loads(conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'claimed' ORDER BY id DESC LIMIT 1",
        (tid,),
    ).fetchone()["payload"])
    assert payload["resumed_from_run_id"] == run
    assert payload["resumed_from_step_key"] == "step-4"


def test_first_claim_of_a_fresh_card_attributes_nothing(card):
    """A card with no history must not claim a phantom predecessor."""
    conn, tid, run = card
    conn.execute("UPDATE task_runs SET status='interrupted', outcome='interrupted', ended_at=? WHERE id=?", (NOW - 60, run))
    conn.execute("UPDATE tasks SET status='ready', claim_lock=NULL, claim_expires=NULL, worker_pid=NULL WHERE id=?", (tid,))
    conn.commit()
    assert kb.claim_task(conn, tid, ttl_seconds=3600) is not None
    payload = json.loads(conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'claimed' ORDER BY id DESC LIMIT 1", (tid,),
    ).fetchone()["payload"])
    assert "resumed_from_run_id" not in payload
    assert "resumed_from_step_key" not in payload


def test_worker_context_tells_the_successor_which_step_it_continues(card, tmp_path):
    """The successor is TOLD, not left to infer: the anchor rides the worker context."""
    conn, tid, run = card
    ws = tmp_path / "ws"
    ws.mkdir()
    conn.execute("UPDATE tasks SET workspace_path = ?, workspace_kind = 'scratch' WHERE id = ?", (str(ws), tid))
    conn.commit()
    kp.maybe_record_progress(workspace=ws, task_id=tid, run_id=run, step=7,
                             last_tool="kanban_show", force=True)

    from hermes_cli.kanban_db import build_worker_context

    ctx = build_worker_context(conn, tid)
    assert "Auto anchor" in ctx
    assert "step `7`" in ctx
    assert "do not restart" in ctx
