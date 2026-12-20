"""ОС-08 input contract: conditional gate + schema migration.

The merged candidate (98914af469) read ``synthetic_input_contract`` unconditionally,
which crashed every ``--recover-block`` transition on a live board without the table.
These probes pin the productionized contract:

* a board without the table, or a card without a contract row, keeps the pre-ОС-08
  parent gate (``parents_ok = kb._parents_satisfied``) and never sets ``needs_input``;
* a card with a contract row runs the contract gate (validator / reviewer verdict);
* the schema migration creates the table (fresh and legacy boards) idempotently.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_recovery_transition as krt


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / ".hermes"
    (home / "profiles" / "worker").mkdir(parents=True)
    (home / "profiles" / "worker" / "config.yaml").write_text("model: synthetic\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    for key in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    with kbc.connect_closing() as conn:
        yield conn


def _block(conn, child: str) -> int:
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (child,))
        kb._append_event(conn, child, "blocked", {"kind": "transient",
                                                  "reason": "connection reset synthetic"})
    return conn.execute(
        "SELECT id FROM task_events WHERE task_id=? AND kind='blocked' ORDER BY id DESC LIMIT 1",
        (child,)).fetchone()[0]


def _card(conn, parent_done: bool) -> tuple[str, str]:
    parent = kb.create_task(conn, title="parent", assignee="worker")
    child = kb.create_task(conn, title="child", assignee="worker", parents=[parent])
    if parent_done:
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='done' WHERE id=?", (parent,))
    return parent, child


def test_contract_table_exists_after_init_and_migration_is_idempotent(tmp_path: Path,
                                                                     monkeypatch):
    home = tmp_path / ".hermes"
    (home / "profiles" / "worker").mkdir(parents=True)
    (home / "profiles" / "worker" / "config.yaml").write_text("model: synthetic\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    for key in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db_path = tmp_path / "legacy-kanban.db"
    # A pre-ОС-08 board: a full schema that predates the contract table.
    legacy = sqlite3.connect(db_path)
    legacy.executescript(kb.SCHEMA_SQL)
    legacy.execute("DROP TABLE synthetic_input_contract")
    legacy.commit()
    legacy.close()

    for _ in range(2):  # second pass proves the migration is idempotent
        with kbc.connect_closing(db_path) as conn:
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='synthetic_input_contract'"
            ).fetchone() is not None
            cols = [r["name"] for r in conn.execute(
                "PRAGMA table_info(synthetic_input_contract)")]
            assert cols == ["child_id", "producer", "path", "validator", "verdict", "reviewer"]


def test_no_contract_signal_keeps_parent_gate_without_needs_input(board):
    _parent, child = _card(board, parent_done=True)
    event = _block(board, child)
    assert krt.recover_block_transition(board, child, event, "src://repair") == "resumed"
    payload = kb.list_events(board, child)[-1].payload
    assert payload["action"] == "resumed"
    assert payload["modelled_action"] != "needs_input"
    assert kb.get_task(board, child).status in {"ready", "todo"}


def test_no_contract_table_at_all_works_like_before_the_merge(board):
    with kb.write_txn(board):
        board.execute("DROP TABLE synthetic_input_contract")
    _parent, child = _card(board, parent_done=True)
    event = _block(board, child)
    assert krt.recover_block_transition(board, child, event, "src://repair") == "resumed"
    assert kb.get_task(board, child).status in {"ready", "todo"}


def test_open_parent_without_contract_waits_for_parent_not_input(board):
    _parent, child = _card(board, parent_done=False)
    event = _block(board, child, )
    assert krt.recover_block_transition(board, child, event, "src://repair") == "unchanged"
    payload = kb.list_events(board, child)[-1].payload
    assert payload["modelled_action"] == "wait_parent"
    assert payload.get("reason") != "input_not_confirmed"
    assert kb.get_task(board, child).status not in {"ready", "running"}


def _with_contract(board, tmp_path: Path, path_text: str | None) -> str:
    parent, child = _card(board, parent_done=True)
    path = tmp_path / f"{child}.txt"
    if path_text is not None:
        path.write_text(path_text)
    with kb.write_txn(board):
        board.execute(
            "INSERT INTO synthetic_input_contract(child_id, producer, path, validator) "
            "VALUES (?,?,?,?)", (child, parent, str(path), "text-valid"))
    return child


def test_contract_signal_with_valid_input_resumes(board, tmp_path):
    child = _with_contract(board, tmp_path, "valid")
    event = _block(board, child)
    assert krt.recover_block_transition(board, child, event, "src://repair") == "resumed"
    assert kb.get_task(board, child).status in {"ready", "todo"}


@pytest.mark.parametrize("path_text", [None, "wrong"])
def test_contract_signal_with_unconfirmed_input_yields_needs_input(board, tmp_path,
                                                                   path_text):
    child = _with_contract(board, tmp_path, path_text)
    event = _block(board, child)
    assert krt.recover_block_transition(board, child, event, "src://repair") == "needs_input"
    assert kb.get_task(board, child).status == "blocked"
    payload = kb.list_events(board, child)[-1].payload
    assert payload["action"] == "needs_input"
    assert payload["reason"] == "input_not_confirmed"
