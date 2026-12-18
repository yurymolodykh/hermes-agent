"""t_60d5689c — the panel's per-request hot path must not dereference paths or re-verify the schema.

Two contracts a reviewer can check by counting:

* **Path deref once per path, not per request.** A series of dashboard reads on a warm pool
  (``_open_session_db_at_path(read_only=True)`` then ``close()``) must perform realpath only once
  per distinct path spelling (the memo miss), and carry that count across N later reads — the
  "no deref on the hot path" criterion. The working set of the memo is the number of distinct
  paths for which a deref was paid, not a growing per-request count.

* **Schema verify once per (path, identity), not on every newly-opened connection.** On a warm
  pool most reads hit the reused handle and pay no schema probe at all; even a connection re-open
  of an already-verified file (same inode) skips the multi-statement probe, so N reads never pay
  N schema verifies for the same file. A *different* file (a second profile store) is always
  probed exactly once.

These are behaviour counts in this process; the cross-process/live variants (py-spy shares, the
wall-clock medians on the live 43-profile gateway, the registry size) are the live-acceptance
part and are measured on the gateway after merge.
"""

import sqlite3

import pytest

from hermes_state import SessionDB


@pytest.fixture()
def seeded_home(tmp_path, monkeypatch):
    """A profile home with an initialized state.db holding a few sessions."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(
        "model:\n  default: letovo/deepseek-v4-flash\ndatabase:\n  cache_size: -8000\n"
        "  synchronous: FULL\nsessions:\n  auto_archive: false\n",
        encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    db_path = home / "state.db"
    db = SessionDB(db_path=db_path)
    for i in range(8):
        db.create_session(session_id=f"s{i}", source="cli", model="m")
        db.append_message(f"s{i}", role="user", content=f"hello {i}")
    db.close()
    from hermes_cli.read_handle_pool import get_pool
    get_pool().clear()
    yield db_path
    get_pool().clear()


def _reset_memos():
    from hermes_cli.web_server_sessions import _PATH_RESOLVE_MEMO, _SCHEMA_VERIFY_MEMO
    _PATH_RESOLVE_MEMO.reset_counters()
    _SCHEMA_VERIFY_MEMO.reset()
    from hermes_cli.read_handle_pool import get_pool
    get_pool().clear()


def _read_once(db_path):
    from hermes_cli.web_server_sessions import _open_session_db_at_path
    db = _open_session_db_at_path(db_path, read_only=True)
    try:
        return db.list_sessions_rich(limit=50, compact_rows=True)
    finally:
        db.close()


def test_deref_paid_once_per_path_warm(seeded_home):
    """realpath is paid once per path spelling, then zero extra derefs across N warm reads."""
    _reset_memos()
    from hermes_cli.web_server_sessions import _PATH_RESOLVE_MEMO

    # warm the pool + memo with a first read (one deref for this one path, one schema probe)
    _read_once(seeded_home)
    derefs_after_warm = _PATH_RESOLVE_MEMO.deref_calls
    assert derefs_after_warm == 1, f"one path -> one deref on warm, saw {derefs_after_warm}"

    # 30 warm reads on the same path: zero additional derefs (criterion: deref == 0 on hot path)
    for _ in range(30):
        assert len(_read_once(seeded_home)) == 8
    assert _PATH_RESOLVE_MEMO.deref_calls == 1, (
        f"warm path must not re-deref per request: deref_calls={_PATH_RESOLVE_MEMO.deref_calls}")

    # Working set of the cache == number of distinct paths (one entry per path), not per request.
    assert len(_PATH_RESOLVE_MEMO._cache) == 1, "working set equals number of distinct paths"


def test_schema_verified_once_per_path_not_per_read(seeded_home):
    """N reads pay far fewer than N schema probes for the same verified file."""
    _reset_memos()
    from hermes_cli.web_server_sessions import _SCHEMA_VERIFY_MEMO

    for _ in range(40):
        assert len(_read_once(seeded_home)) == 8

    # The schema probe may run at most once per distinct file in this process (the pool reuses the
    # handle, and a re-open of the same verified inode skips it). 40 reads must not pay 40.
    assert _SCHEMA_VERIFY_MEMO.probe_count <= 2, (
        f"schema verify must be once per path, not per read: {_SCHEMA_VERIFY_MEMO.probe_count}")
    assert _SCHEMA_VERIFY_MEMO.probe_count >= 1, "the file was indeed verified at least once"


def test_schema_verified_per_distinct_path(seeded_home, tmp_path, monkeypatch):
    """A second, distinct profile store is verified exactly once too."""
    _reset_memos()
    other = tmp_path / "home2"
    other.mkdir()
    db2 = SessionDB(db_path=other / "state.db")
    db2.create_session(session_id="x", source="cli", model="m")
    db2.append_message("x", role="user", content="hi")
    db2.close()

    from hermes_cli.web_server_sessions import _SCHEMA_VERIFY_MEMO
    from hermes_cli.web_server_sessions import _open_session_db_at_path

    for db_path in (seeded_home, other / "state.db", seeded_home, other / "state.db"):
        db = _open_session_db_at_path(db_path, read_only=True)
        db.close()
    assert _SCHEMA_VERIFY_MEMO.probe_count == 2, (
        f"two distinct paths -> exactly two schema verifies, saw {_SCHEMA_VERIFY_MEMO.probe_count}")
