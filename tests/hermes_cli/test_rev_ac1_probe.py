"""Reviewer probe (temporary): AC1 end-to-end through a real dispatcher tick."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_load_gate as gate
from hermes_cli import kanban_db_suppression as kbsupp

pytestmark = pytest.mark.real_load_gate


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture
def gate_seam(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_LOAD_GATE_DISABLED", raising=False)
    monkeypatch.setattr(gate, "configured_load_ceiling", lambda: 1.0)
    monkeypatch.setattr(gate, "configured_probe_timeout", lambda: 1.5)


def test_journal_line_and_state_on_starved_host(kanban_home, all_assignees_spawnable, gate_seam, caplog):
    monkeypatch_sample = gate.LoadSample(load1=14.37, cores=8)
    gate.sample_load = lambda: monkeypatch_sample
    spawns = []
    with caplog.at_level(logging.WARNING):
        with kbc.connect() as conn:
            t1 = kb.create_task(conn, title="a", assignee="alice")
            kb.create_task(conn, title="b", assignee="bob")
            res = kbd.dispatch_once(conn, spawn_fn=lambda t, w, board=None: spawns.append(t.id) or 42)
            row = kb.get_task(conn, t1)
    lines = [r.getMessage() for r in caplog.records if "spawn deferred" in r.getMessage()]
    print("SPAWNS:", spawns)
    print("CARD STATUS:", row.status if row else None, "failures:", getattr(row, "consecutive_failures", None))
    print("LOAD_DEFERRED:", res.load_deferred)
    print("JOURNAL:", lines)
    print("SUPPRESSION:", kbsupp.describe_suppression([res]))
    assert spawns == []
    assert row is not None and row.status == "ready"
    assert lines and "load 14.37 > ceiling" in lines[0]
