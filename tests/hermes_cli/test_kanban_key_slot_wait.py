"""A full card-key pool is capacity, not a provider quota wall.

04.12.2026: 44 runs in three hours were booked ``rate_limited (quota wall)`` while the provider
answered HTTP 200 — every one of them had died at key resolution with
``KeyPoolSlotBusy: no free card key slot``. ``KeyPoolSlotBusy`` shared exit 75 with a real quota
``AuthError``, so the run history, the board and the alerts named the wrong wall and the resolvers
kept re-proving that the quota was intact.

The card asks for two things, and this file proves both by machine:

* the worker side — exhaustion exits ``KANBAN_KEY_SLOT_WAIT_EXIT_CODE``, its own number, distinct
  from the quota sentinel (the quota contract itself is pinned in
  ``tests/gateway/test_kanban_result_exit.py``);
* the dispatcher side — that exit books ``outcome='key_slot_wait'``, returns the card to ``ready``
  WITHOUT charging ``consecutive_failures``, and never writes a quota-flavoured
  ``last_failure_error`` that would park the card in ``blocker_auth``;
* the gate side — a card held for a free key leaves a named ``capacity_wait`` event and spawns no
  worker.
"""
from __future__ import annotations

import json
import time

import psutil
import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli.turn_exit import credential_failure_flags, turn_exit_code

NOW = int(time.time())
HOST = kb._claimer_id().split(":", 1)[0]


def _absent_pid(base: int = 3_960_000) -> int:
    pid = base
    while psutil.pid_exists(pid):
        pid += 1
    return pid


# --- the worker side: its own exit code --------------------------------------------------------

def test_a_full_pool_is_not_the_quota_sentinel():
    from agent.kanban_key_pool import KeyPoolSlotBusy

    flags = credential_failure_flags(
        KeyPoolSlotBusy("no free card key slot: every card key is full at 1 card(s) per key"))
    assert flags == {"credentials_key_slot_wait": True, "credentials_terminal": False}
    assert "credentials_rate_limited" not in flags, "a full pool must not look like a quota wall"
    assert turn_exit_code(None, kanban_worker=True, **flags) == kb.KANBAN_KEY_SLOT_WAIT_EXIT_CODE


def test_a_real_quota_still_takes_the_quota_sentinel():
    """The regression the card names: a genuine quota wall keeps exit 75."""
    from hermes_cli.auth import AuthError
    from hermes_cli.auth_constants import CODEX_RATE_LIMITED_CODE

    flags = credential_failure_flags(
        AuthError("quota", provider="openai-codex", code=CODEX_RATE_LIMITED_CODE))
    assert flags.get("credentials_rate_limited") is True
    assert not flags.get("credentials_key_slot_wait")
    assert turn_exit_code(None, kanban_worker=True, **flags) == kb.KANBAN_RATE_LIMIT_EXIT_CODE


def test_the_two_exit_codes_are_different_numbers():
    assert kb.KANBAN_KEY_SLOT_WAIT_EXIT_CODE != kb.KANBAN_RATE_LIMIT_EXIT_CODE
    assert kbd._exit_code_kind(kb.KANBAN_KEY_SLOT_WAIT_EXIT_CODE) == (
        "key_slot_wait", kb.KANBAN_KEY_SLOT_WAIT_EXIT_CODE)


# --- the dispatcher side: a wait, booked under its own name -------------------------------------

@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "0")
    path = tmp_path / "kanban.db"
    kbc.init_db(path)
    conn = kbc.connect(path)
    yield conn, path
    conn.close()


def _state(conn, tid):
    return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())


def _dead_run(conn, tid: str, exit_code: int) -> int:
    pid = _absent_pid()
    lock = f"{HOST}:{_absent_pid(base=4_200_000)}"
    started = NOW - 600
    run = int(conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, started_at) "
        "VALUES (?, 'default', 'running', ?, ?, ?, ?)",
        (tid, lock, NOW + 3600, pid, started),
    ).lastrowid)
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, created_at, claim_lock, claim_expires, "
        "worker_pid, worker_started_at, current_run_id, started_at, priority, consecutive_failures) "
        "VALUES (?, ?, 'default', 'running', ?, ?, ?, ?, ?, ?, ?, 5, 2)",
        (tid, tid, NOW - 86400, lock, NOW + 3600, pid, f"{lock}:1|1", run, started),
    )
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES (?,?,'claimed',?,?)", (tid, run, json.dumps({"source_status": "ready"}), started))
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES (?,?,'worker_bound',?,?)",
                 (tid, run, json.dumps({"pid": pid, "claim_lock": lock,
                                        "started_at": f"{lock}:1|1"}), started + 10))
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES (?,?,'worker_result',?,?)",
                 (tid, run, json.dumps({"pid": pid, "claim_lock": lock,
                                        "exit_code": exit_code, "last_output": ""}), NOW - 5))
    conn.commit()
    return run


def test_a_full_pool_books_key_slot_wait_and_charges_nothing(board):
    conn, _ = board
    _dead_run(conn, "t_wait", kb.KANBAN_KEY_SLOT_WAIT_EXIT_CODE)

    kbd.detect_crashed_workers(conn)

    run = conn.execute(
        "SELECT outcome, error FROM task_runs WHERE task_id = 't_wait' ORDER BY id DESC LIMIT 1").fetchone()
    assert run["outcome"] == "key_slot_wait", "capacity must not be recorded as rate_limited"
    assert "quota" not in (run["error"] or "").lower(), (
        "the word 'quota' would re-mask the reason and trip the blocker_auth pattern")
    state = _state(conn, "t_wait")
    assert state["status"] == "ready"
    assert int(state["consecutive_failures"]) == 2, "a wait must not spend the retry budget"
    assert getattr(kbd.detect_crashed_workers, "_last_key_slot_wait", None) == ["t_wait"]
    assert getattr(kbd.detect_crashed_workers, "_last_rate_limited", None) == []


def test_a_real_quota_wall_still_books_rate_limited(board):
    """The same sweep, one code away: 75 must keep its own meaning."""
    conn, _ = board
    _dead_run(conn, "t_quota", kb.KANBAN_RATE_LIMIT_EXIT_CODE)

    kbd.detect_crashed_workers(conn)

    run = conn.execute(
        "SELECT outcome FROM task_runs WHERE task_id = 't_quota' ORDER BY id DESC LIMIT 1").fetchone()
    assert run["outcome"] == "rate_limited"
    assert getattr(kbd.detect_crashed_workers, "_last_key_slot_wait", None) == []


def test_a_key_wait_does_not_park_the_card_behind_its_own_stamp(board):
    """No cooldown and no blocker_auth: a key frees the moment a sibling run ends."""
    conn, _ = board
    _dead_run(conn, "t_next", kb.KANBAN_KEY_SLOT_WAIT_EXIT_CODE)
    kbd.detect_crashed_workers(conn)

    assert kbd.check_respawn_guard(conn, "t_next") is None


def test_a_key_wait_is_capacity_not_a_stall_warning():
    res = kbd.DispatchResult(key_slot_wait=["t_a"])
    assert kbd.capacity_bound([res]) is True
    assert kbd.capacity_bound([kbd.DispatchResult(rate_limited=["t_a"])]) is False


# --- the gate side: no process, and a visible reason on the card --------------------------------

def test_a_card_held_for_a_key_gets_a_named_capacity_event(
    tmp_path, monkeypatch, all_assignees_spawnable,
):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    (tmp_path / ".hermes").mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / ".hermes"))
    monkeypatch.setattr(kbd, "_system_memory_sample", dict)
    # No provider table: the card takes the single global key-pool gate the card body names.
    monkeypatch.setattr(kbd._kbslots, "load_slot_config", lambda: None)
    monkeypatch.setattr(kbd, "_keypool_has_free_slot", lambda reserve=0: False)
    kb._INITIALIZED_PATHS.discard(str(kb.kanban_db_path(board="default").resolve()))
    kb.init_db()
    with kbc.connect_closing() as conn:
        tid = kb.create_task(conn, title="waits", assignee="worker")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
        spawned = []
        res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: spawned.append(a) or 4242)
        assert tid in res.skipped_keypool_capped
        assert spawned == [], "no worker process may be created without a key"
        assert _state(conn, tid)["status"] == "ready"
        ev = conn.execute(
            "SELECT payload FROM task_events WHERE task_id=? AND kind='capacity_wait' "
            "ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
        assert ev is not None, "the card's own journal must say why it is waiting"
        payload = json.loads(ev["payload"])
        assert "no free card key slot" in payload["reason"]
        assert "quota" not in payload["reason"].lower()


def test_a_provider_slot_hold_is_named_as_the_provider(
    tmp_path, monkeypatch, all_assignees_spawnable,
):
    """The other axis stays itself: a full KTS table is not reported as a key wait."""
    from hermes_cli import kanban_db_provider_slots as kbslots

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    (tmp_path / ".hermes").mkdir()
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / ".hermes"))
    monkeypatch.setattr(kbd, "_system_memory_sample", dict)
    cfg = kbslots.SlotConfig(
        order=("deepseek-kb", "letovo"),
        slots={"deepseek-kb": 1, "letovo": 1},
        models={}, day_window=(kbslots.dt_time(8, 0), kbslots.dt_time(20, 0)),
        tz=kbslots._FALLBACK_TZ, pool_provider="letovo")
    monkeypatch.setattr(kbd._kbslots, "load_slot_config", lambda: cfg)
    monkeypatch.setattr("hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 4)
    kb._INITIALIZED_PATHS.discard(str(kb.kanban_db_path(board="default").resolve()))
    kb.init_db()
    with kbc.connect_closing() as conn:
        tid = kb.create_task(conn, title="pinned", assignee="worker")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready', provider_override='deepseek-kb' WHERE id=?",
                         (tid,))
            # The pinned provider is already at its single slot.
            conn.execute("UPDATE tasks SET status='running', assigned_provider='deepseek-kb' "
                         "WHERE id=(SELECT id FROM tasks WHERE id=? LIMIT 1)", (tid,))
        other = kb.create_task(conn, title="waits-for-kts", assignee="worker")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready', provider_override='deepseek-kb' "
                         "WHERE id=?", (other,))
        spawned = []
        res = kbd.dispatch_once(
            conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 4242)
        assert other in res.skipped_no_capacity
        assert other not in res.skipped_keypool_capped
        assert other not in spawned, "a deferred card must not get a worker process"
