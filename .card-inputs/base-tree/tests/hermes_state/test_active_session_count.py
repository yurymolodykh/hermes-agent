"""``SessionDB.count_active_sessions``: the dashboard's active-session gauge as ONE count.

``/api/status`` is a PUBLIC, unscoped liveness probe. Its ``active_sessions`` number used to be
produced by listing the 50 most recent sessions and filtering them in Python — a row projection
whose rows were discarded after counting. That is the P3 shape this file pins shut:

* the count is a bare integer (no row can leave the method);
* the owner scope it accepts is the same arm every listing walks (so a scoped number is honest);
* the row filters agree with the sidebar (an archived or ended session is not "active");
* a store with no live rows answers 0 rather than falling back to "the whole store".

Rows are stamped with explicit timestamps through SQL rather than ``append_message``: the gauge
reads ``sessions`` only, and message insertion pulls in transcript/git plumbing this contract does
not exercise.
"""

from __future__ import annotations

import time

import pytest

from hermes_state import SessionDB


@pytest.fixture
def db(tmp_path):
    store = SessionDB(db_path=tmp_path / "state.db")
    yield store
    store.close()


def _stamp(db, session_id: str, *, activity: float, ended: float | None = None,
           archived: int = 0) -> None:
    db._conn.execute(
        "UPDATE sessions SET started_at = ?, last_activity_at = ?, ended_at = ?, archived = ? "
        "WHERE id = ?", (activity, activity, ended, archived, session_id))
    db._conn.commit()


def test_it_counts_open_recent_sessions_and_returns_an_int(db):
    now = time.time()
    db.create_session("live", source="local", user_id="person/alice")
    _stamp(db, "live", activity=now)
    db.create_session("old", source="local", user_id="person/alice")
    _stamp(db, "old", activity=now - 4000)
    db.create_session("ended", source="local", user_id="person/alice")
    _stamp(db, "ended", activity=now, ended=now)

    count = db.count_active_sessions()

    assert isinstance(count, int)
    assert count == 1  # only "live": "old" is outside the 300 s window, "ended" is closed


def test_the_window_is_the_same_300s_the_dashboard_used(db):
    now = time.time()
    db.create_session("s", source="local")
    _stamp(db, "s", activity=now)
    assert db.count_active_sessions() == 1
    assert db.count_active_sessions(window_s=0.0) == 0  # nothing is active inside zero seconds


def test_the_owner_scope_is_honoured_and_empty_fails_closed(db):
    now = time.time()
    db.create_session("alice", source="local", user_id="person/alice")
    _stamp(db, "alice", activity=now)
    db.create_session("bob", source="local", user_id="person/bob")
    _stamp(db, "bob", activity=now)

    assert db.count_active_sessions() == 2                    # unscoped: the store
    assert db.count_active_sessions(user_id="person/alice") == 1
    assert db.count_active_sessions(user_id=[]) == 0           # identity not established


def test_archived_sessions_are_not_active(db):
    db.create_session("arch", source="local")
    _stamp(db, "arch", activity=time.time(), archived=1)
    assert db.count_active_sessions() == 0


def test_an_empty_store_answers_zero(db):
    assert db.count_active_sessions() == 0
