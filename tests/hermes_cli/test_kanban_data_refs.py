"""Мера 13 «родитель = данные»: the ``data_refs`` column and its pipeline.

A parent card can declare DATA files (``data_refs``) that its child must read
itself instead of trusting the parent's retelling (owner decision 30.12.2026,
quality-degradation-audit measure 13). The contract pinned here:

1. a card with ``data_refs`` renders a mandatory-reading block in the worker
   context (``build_worker_context`` — the same renderer the gateway spawn and
   ``kanban_show`` use);
2. a card without ``data_refs`` renders byte-identical context to before the
   feature (anti-goal: no behaviour change for existing cards);
3. a non-existent path is refused at filing time with an explicit line;
4. the migration adds the column to a pre-feature board;
5. the spawn records a ``data_refs_delivered`` event (the auditable fact of
   hand-off) and records nothing for a card without refs;
6. ``edit_task`` replaces refs and validates paths the same way.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture
def data_file(tmp_path: Path) -> Path:
    src = tmp_path / "q3-measures.md"
    src.write_text("данные источника\n", encoding="utf-8")
    return src


def test_create_with_data_refs_renders_mandatory_reading_block(kanban_home, data_file):
    """Scenario 1: refs round-trip through the row and appear in the worker
    context as the mandatory-reading block naming every path."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="Свод по данным", assignee="worker",
            data_refs=[str(data_file)],
        )
        task = kb.get_task(conn, tid)
        assert task.data_refs == [str(data_file)]
        ctx = kb.build_worker_context(conn, tid)
    assert "Обязательное чтение: данные родителя, не пересказ" in ctx
    assert f"`{data_file}`" in ctx
    # The block is an instruction to read the SOURCE, not to trust the retelling.
    assert "не заменяет" in ctx


def test_card_without_data_refs_context_unchanged(kanban_home):
    """Scenario 2 (anti-goal): a card without refs behaves exactly as before —
    no block, ``data_refs`` stays None, context has no new section."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Обычная карточка", assignee="worker")
        task = kb.get_task(conn, tid)
        assert task.data_refs is None
        ctx = kb.build_worker_context(conn, tid)
    assert "Обязательное чтение" not in ctx


def test_create_with_missing_data_ref_refused(kanban_home, tmp_path):
    """Scenario 3: a path that does not exist at filing time is a refusal with
    an explicit line naming it; no card is created."""
    missing = tmp_path / "nope.md"
    with kbc.connect() as conn:
        with pytest.raises(ValueError, match="data_refs.*не существует"):
            kb.create_task(
                conn, title="Карточка с битым ref", assignee="worker",
                data_refs=[str(missing)],
            )
        assert kb.list_tasks(conn) == []


def test_migration_adds_data_refs_column(kanban_home):
    """Scenario 4: a pre-feature board (column dropped to simulate the old
    schema) gains ``data_refs`` on the next init_db, and old rows read back
    with data_refs=None."""
    db = kbc.init_db()
    with sqlite3.connect(db) as raw:
        raw.execute("CREATE TABLE IF NOT EXISTS _probe_legacy AS SELECT 1 AS x")
        raw.execute("ALTER TABLE tasks DROP COLUMN data_refs")
        raw.commit()
        cols_before = {r[1] for r in raw.execute("PRAGMA table_info(tasks)")}
    assert "data_refs" not in cols_before
    kbc.init_db()  # the migration pass must re-add the column
    with kbc.connect() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
        assert "data_refs" in cols
        tid = kb.create_task(conn, title="После миграции", assignee="worker")
        assert kb.get_task(conn, tid).data_refs is None


def test_spawn_records_data_refs_delivered_event(kanban_home, data_file):
    """Scenario 5: the spawn (``_set_worker_pid`` — the convergence point of
    both the gateway-managed and legacy spawn paths) records the hand-off as a
    run event; a card without refs records nothing."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="Потомок читает источник", assignee="worker",
            data_refs=[str(data_file)],
        )
        kb.claim_task(conn, tid)
        kbd._set_worker_pid(conn, tid, os.getpid())
        events = [e for e in kb.list_events(conn, tid) if e.kind == "data_refs_delivered"]
        assert len(events) == 1
        assert events[0].payload["paths"] == [str(data_file)]
        assert events[0].payload["count"] == 1
        assert events[0].run_id is not None

        plain = kb.create_task(conn, title="Без refs", assignee="worker")
        kb.claim_task(conn, plain)
        kbd._set_worker_pid(conn, plain, os.getpid())
        assert [e for e in kb.list_events(conn, plain)
                if e.kind == "data_refs_delivered"] == []


def test_edit_task_replaces_data_refs_and_validates(kanban_home, data_file, tmp_path):
    """Scenario 6: edit replaces the list (paths validated at edit time); a
    missing path is refused and leaves the stored list untouched."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="Правка refs", assignee="worker", data_refs=[str(data_file)],
        )
        other = tmp_path / "second.md"
        other.write_text("ещё данные\n", encoding="utf-8")
        assert kb.edit_task(conn, tid, data_refs=[str(other)]) is True
        assert kb.get_task(conn, tid).data_refs == [str(other)]
        with pytest.raises(ValueError, match="data_refs.*не существует"):
            kb.edit_task(conn, tid, data_refs=["/nonexistent/path.md"])
        assert kb.get_task(conn, tid).data_refs == [str(other)]


def test_created_event_records_data_refs(kanban_home, data_file):
    """The filing event carries the refs so the hand-off is traceable from the
    parent's own run history, not only from the child's row."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="Постановка с refs", assignee="worker",
            data_refs=[str(data_file)],
        )
        created = [e for e in kb.list_events(conn, tid) if e.kind == "created"]
        assert created and created[0].payload["data_refs"] == [str(data_file)]
        # JSON storage shape: a JSON array of strings in the column.
        raw = conn.execute("SELECT data_refs FROM tasks WHERE id = ?", (tid,)).fetchone()[0]
        assert json.loads(raw) == [str(data_file)]
