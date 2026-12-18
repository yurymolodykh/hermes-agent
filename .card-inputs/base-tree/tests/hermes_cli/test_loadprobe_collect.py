"""loadprobe collector's ``live_runs``: live runs come from the BOARD, not cgroup.

The load gate (`kanban_db_load_gate.read_gate_reading`) compares ``live_runs``
(column 9 of the collector CSV) with ``kanban.spawn_max_live_runs``. Workers are
spawned as children of the gateway, not as separate systemd scopes, so the old
cgroup count (`hermes-worker-*.scope` with pids.current>0) was always 0 and the
gate never defers. The source is now the board: rows of ``tasks`` with
``status='running'`` across the root DB and every profile DB. This file pins that.

Read-only, short timeout, fail-open: an unreadable/missing/empty DB contributes 0
and never raises.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "loadprobe" / "loadprobe_collect.py"


@pytest.fixture
def coll(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("loadprobe_collect", _SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # Point the collector at an isolated board root so it never touches the real host.
    monkeypatch.setattr(mod, "BOARD_ROOT", tmp_path)
    return mod


def _make_board(kanban_root: Path, name: str, running: int):
    """Create ``<root>/kanban.db`` (or ``<root>/profiles/<name>/kanban.db``)."""
    db = kanban_root / "kanban.db" if name == "root" else kanban_root / "profiles" / name / "kanban.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT, assignee TEXT)")
        for i in range(running):
            con.execute(
                "INSERT INTO tasks (id, status, assignee) VALUES (?, ?, ?)",
                (f"r{i}", "running", f"w{i}"),
            )
        con.commit()
    finally:
        con.close()
    return db


def test_live_runs_counts_running_across_root_and_profiles(coll, tmp_path):
    """3 running rows across the root and a profile DB sum to 3."""
    _make_board(tmp_path, "root", 2)
    _make_board(tmp_path, "p1", 1)
    assert coll.live_runs() == 3


def test_live_runs_skips_non_running_and_missing(coll, tmp_path):
    """Running-only count: other statuses, empty and absent DBs contribute 0."""
    _make_board(tmp_path, "root", 1)  # 1 running
    db = _make_board(tmp_path, "p2", 0)  # 0 running rows but file exists
    con = sqlite3.connect(db)
    try:
        con.execute("INSERT INTO tasks (id, status, assignee) VALUES ('x1', 'ready', 'a')")
        con.commit()
    finally:
        con.close()
    # An empty file and a random non-DB file must not break the count.
    (tmp_path / "profiles" / "p3").mkdir(parents=True, exist_ok=True)
    (tmp_path / "profiles" / "p3" / "kanban.db").write_bytes(b"")
    assert coll.live_runs() == 1


def test_live_runs_fail_open_on_unreadable_db(coll, tmp_path):
    """A corrupt/unreadable board file must not raise and yields 0 (collector keeps the run)."""
    _make_board(tmp_path, "root", 1)  # 1 valid running row
    # A file that is not actually a sqlite DB must be counted as 0, not crash.
    bad = tmp_path / "profiles" / "p3" / "kanban.db"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"this is not a sqlite database at all" * 8)
    assert coll.live_runs() == 1  # the bad (empty-count) DB contributes 0, valid one still counted


def test_collect_once_writes_live_runs_column(coll, tmp_path, monkeypatch):
    """The CSV row written by ``collect_once`` carries the board-derived live_runs."""
    _make_board(tmp_path, "root", 3)
    monkeypatch.setattr(coll, "DATA_DIR", tmp_path / "probe")
    monkeypatch.setattr(coll, "STATE", tmp_path / "probe" / "state" / "state.json")
    # Freeze time so the CSV filename and body are deterministic and no /proc reads matter.
    def _no_workers():
        return []

    monkeypatch.setattr(coll, "worker_dirs", _no_workers)
    monkeypatch.setattr(coll, "proc_stat_processes", lambda: 0)
    monkeypatch.setattr(coll, "loadavg", lambda: ("0.0", "0.0", "0.0"))
    monkeypatch.setattr(coll, "meminfo", lambda: {"MemFree": 1000, "SwapTotal": 0, "SwapFree": 0})
    monkeypatch.setattr(coll, "gate_mainpid", lambda: None)
    monkeypatch.setattr(coll.time, "strftime", lambda *_a, **_k: "2026-12-11T12:00:00+0300")

    coll.collect_once()
    day = coll.time.strftime("%Y-%m-%d")
    csv = (coll.DATA_DIR / "data" / f"loadprobe-{day}.csv").read_text().splitlines()
    # Header has 11 columns; the body's 10th (index 9) is live_runs = 3.
    body = csv[-1].split(";")
    assert body[9] == "3"
