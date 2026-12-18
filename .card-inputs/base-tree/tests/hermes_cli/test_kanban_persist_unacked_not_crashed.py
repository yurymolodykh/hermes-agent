"""A turn whose result is saved but whose ack to the owner was lost is NOT a `crashed` run.

Волны потерь 04.12.2026 (10:45 / 16:35 / 17:45): при спайке нагрузки цикл событий шлюза голодает,
и у ВСЕХ завершающих ход воркеров RPC ``worker.persist`` не доходит до владельца
(``owner_unavailable``). Результат уже сохранён (durable outbox journal переиграет его при
следующем принятии) — теряется только ack. Букварь: такой прогон не имеет права стать
``crashed``; он должен рекьюиться БЕЗ счёта неудачи с исходом ``persisted_without_ack``.
Реальные сбои записи (``locked``/``disk``/``corrupt``/...) остаются обычным крашем.
"""
from hermes_cli import kanban_worker_client
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as _kbc
from hermes_cli.turn_exit import (
    failure_kind,
    PERSIST_UNACKED_EXIT_CODE,
    turn_exit_code,
)

# A failed (partial/completed=False) turn whose persist cause is the owner's absence.
def _result(cause: str) -> dict:
    return {
        "failed": True,
        "completed": False,
        "failure_reason": f"session_persistence_failed:{cause}",
    }


def test_turn_exit_code_owner_unavailable_is_persist_unacked():
    """Транспортный обрыв (owner_unavailable) → код persisted_without_ack, НЕ 1."""
    assert failure_kind(_result("owner_unavailable")) == "session_persist"
    assert turn_exit_code(_result("owner_unavailable"), kanban_worker=True) == PERSIST_UNACKED_EXIT_CODE


def test_owner_handshake_and_self_rpc_are_also_persist_unacked():
    """Прочие транспортные причины владельца тоже не краш."""
    for cause in ("owner_handshake_unavailable", "synchronous_self_rpc"):
        assert turn_exit_code(_result(cause), kanban_worker=True) == PERSIST_UNACKED_EXIT_CODE


def test_real_write_failure_stays_a_crash():
    """Реальный сбой ЗАПИСИ владельцем не маскируется: это краш, а не потеря ack."""
    for cause in ("locked", "disk", "corrupt", "session_row_missing", "permission_denied",
                  "outbox_full", "fts_index", "deleted_wal", "unknown"):
        assert turn_exit_code(_result(cause), kanban_worker=True) == 1, cause


def test_clean_turn_is_untouched():
    """Чистый ход не становится persist_unacked."""
    assert turn_exit_code({"completed": True}, kanban_worker=True) == 0


def _classify(exit_code):
    from hermes_cli import kanban_db_dispatch as d
    return d._classify_dead_worker_exit(12345, "owner", exit_code)


def test_classify_persist_unacked_books_persisted_without_ack_not_crashed():
    """Crash sweep квалифицирует код 77 как persisted_without_ack, НЕ crashed."""
    dead = _classify(PERSIST_UNACKED_EXIT_CODE)
    assert dead.persist_unacked is True
    assert dead.run_outcome == "persisted_without_ack"
    assert dead.kind == "persist_unacked"


def _worker_client_exit_code(payload):
    def fake_worker_result(_db, params):
        return dict(payload) if payload.get("claim_lock") == params.get("claim_lock") else {}
    from gateway import session_kanban
    original = session_kanban.worker_result
    session_kanban.worker_result = fake_worker_result
    try:
        return kanban_worker_client._exit_code(
            {"status": "ok"}, {"task_id": "t", "run_id": 1, "claim_lock": "cl"}, "/nonexistent.db")
    finally:
        session_kanban.worker_result = original


def test_worker_client_maps_saved_result_owner_unavailable_to_persist_unacked():
    """Клиент воркера не превращает сохранённый результат + owner_unavailable в краш (exit 1)."""
    payload = {"claim_lock": "cl", "pid": 5, "exit_code": 1, "failure_kind": "session_persist",
               "failure_reason": "session_persistence_failed:owner_unavailable",
               "last_output": "[session-persist-failed] Hermes не смог сохранить этот разговор"}
    assert _worker_client_exit_code(payload) == PERSIST_UNACKED_EXIT_CODE


def test_worker_client_keeps_real_write_failure_as_crash():
    """Реальный сбой записи (disk) остаётся крашем даже через клиент воркера."""
    payload = {"claim_lock": "cl", "pid": 5, "exit_code": 1, "failure_kind": "session_persist",
               "failure_reason": "session_persistence_failed:disk",
               "last_output": "[session-persist-failed] Hermes не смог сохранить этот разговор"}
    assert _worker_client_exit_code(payload) == 1


# --- integration: the crash sweep books persist_unacked as `persisted_without_ack`, NOT `crashed` --

import psutil
import pytest

from hermes_cli import kanban_db_connect as _kbc


@pytest.fixture
def board(tmp_path):
    path = tmp_path / "kanban.db"
    _kbc.init_db(path)
    conn = _kbc.connect(path)
    yield conn, path
    conn.close()


def _absent_pid(base: int = 3_900_000) -> int:
    """A PID with nothing alive on this host."""
    while psutil.pid_exists(base):
        base += 1
    return base


def _state(conn, tid):
    return conn.execute("SELECT status, consecutive_failures FROM tasks WHERE id = ?", (tid,)).fetchone()


def test_persist_unacked_requeues_without_book_crashed_or_charging(board):
    """Критерий 3: прогон с обрывом ack (owner_unavailable) при сохранённом результате не становится
    `crashed` и не тратит бюджет неудач — доска читает `persisted_without_ack`."""
    from hermes_cli import kanban_db_dispatch as kbd
    import json
    import time
    import psutil

    NOW = int(time.time())
    HOST = kb._claimer_id().split(":", 1)[0]
    pid = _absent_pid()
    conn, path = board
    tid = "t_unacked"
    lock = f"{HOST}:{pid}"
    run = conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, started_at) "
        "VALUES (?, 'default', 'running', ?, ?, ?, ?)",
        (tid, lock, NOW + 3600, pid, NOW - 600)).lastrowid
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, created_at, claim_lock, claim_expires, "
        "worker_pid, worker_started_at, current_run_id, started_at, priority, consecutive_failures) "
        "VALUES (?, ?, 'default', 'running', ?, ?, ?, ?, ?, ?, ?, 5, 0)",
        (tid, tid, NOW - 86400, lock, NOW + 3600, pid, f"{lock}:1|1", run, NOW - 600))
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES (?,?,'claimed',?,?)", (tid, run, json.dumps({"source_status": "ready"}), NOW - 600))
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES (?,?,'worker_bound',?,?)",
                 (tid, run, json.dumps({"pid": pid, "claim_lock": lock, "started_at": f"{lock}:1|1"}), NOW - 590))
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES (?,?,'worker_result',?,?)",
                 (tid, run, json.dumps({"pid": pid, "claim_lock": lock, "exit_code": PERSIST_UNACKED_EXIT_CODE,
                                        "failure_kind": "session_persist",
                                        "failure_reason": "session_persistence_failed:owner_unavailable",
                                        "last_output": "[session-persist-failed] Hermes не смог сохранить"}),
                  NOW - 5))
    conn.commit()

    kbd.detect_crashed_workers(conn)
    state = _state(conn, tid)
    outcome = conn.execute("SELECT outcome FROM task_runs WHERE task_id = ?", (tid,)).fetchone()["outcome"]
    assert outcome == "persisted_without_ack", f"run outcome должен быть persisted_without_ack, а не {outcome}"
    assert int(state["consecutive_failures"]) == 0, "обрыв ack не тратит бюджет неудач"
    assert state["status"] == "ready", "карточка возвращается в очередь, а не в crashed"
    assert getattr(kbd.detect_crashed_workers, "_last_auto_blocked", None) == []

