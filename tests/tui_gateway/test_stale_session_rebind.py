"""session-scoped RPC on a runtime id that left memory: typed 4129 instead of silent 4001.

A client holds a ``session_id`` the gateway no longer has in ``_sessions`` (detached on WS
disconnect and orphan-reaped, LRU-evicted, or torn down after the idle TTL). Two cases exist:

* a STORED session row still backs it (``state.db`` of the owning profile) — resumable via
  ``session.resume`` on the stored id. This must NOT answer a silent 4001 ``not_found`` (the mobile
  client has no local resume heuristics, so it read as "request never arrived"); it answers a typed
  ``4129 session_stale`` carrying ``stored_session_id`` and logs all the diagnostic fields.
* no stored row — the id is simply unknown here, so the established ``4001 session not found``
  contract (which the desktop recovers from) is preserved.

``idle_ttl_secs`` and the LRU eviction path are untouched by design (leaning on the resumable
signal, not on disabling eviction).
"""

from __future__ import annotations

import threading

import pytest

from tui_gateway import server


class _StubProfileDB:
    """``get_session`` returns a truthy row only for ids present in ``self.rows``."""

    def __init__(self, rows: dict):
        self.rows = rows

    def get_session(self, stored_id):
        return self.rows.get(stored_id)

    def close(self):
        pass


@pytest.fixture
def stale_aware(monkeypatch):
    """Route the stale-id probe at a stub store and a deterministic runtime owner."""
    monkeypatch.setattr(
        server,
        "_open_profile_session_db",
        lambda profile_home: _StubProfileDB({"stored-session-1": {"id": "stored-session-1"}}),
    )
    monkeypatch.setattr(server, "_profile_home", lambda profile: None)
    monkeypatch.setattr("gateway.runtime_ownership.live_runtime_owner", lambda home: 4242)
    server._sessions.clear()


def test_stale_but_stored_answers_session_stale_not_4001(stale_aware, caplog):
    """A runtime id out of memory with a stored row answers 4129 ``session_stale`` + stored id."""
    sid = "stored-session-1"
    server._sessions.clear()  # the runtime id is gone from memory

    session, err = server._sess_nowait({"session_id": sid}, "rid-1")

    assert session is None
    assert err["error"]["code"] == 4129, err
    assert err["error"]["code"] != 4001, err
    assert err["error"]["message"] == "session_stale"
    assert "not_found" not in str(err), err
    assert "4001" not in str(err), err
    assert err["error"]["data"]["stored_session_id"] == sid


def test_stale_without_stored_row_keeps_4001(stale_aware, caplog):
    """An unknown id (no stored row) keeps the established 4001 contract clients recover from."""
    session, err = server._sess_nowait({"session_id": "no-such-session"}, "rid-2")

    assert session is None
    assert err["error"]["code"] == 4001, err


def test_live_session_still_resolves(stale_aware):
    """An id that IS in ``_sessions`` resolves normally — the new probe never runs."""
    sid = "live-abc"
    server._sessions[sid] = {
        "history": [],
        "history_lock": threading.Lock(),
        "session_key": "stored-session-1",
    }

    try:
        session, err = server._sess_nowait({"session_id": sid}, "rid-3")

        assert err is None
        assert session is server._sessions[sid]
    finally:
        server._sessions.pop(sid, None)


def test_stale_log_has_all_structured_fields(stale_aware, caplog):
    """Exactly one structured refusal log with method/session_id/profile/runtime_owner/reason."""
    sid = "stored-session-1"

    with caplog.at_level("WARNING"):
        server._sess_nowait({"session_id": sid}, "rid-4")

    stale_records = [r for r in caplog.records if "reason=session_stale" in r.getMessage()]
    assert len(stale_records) == 1, "expected exactly one session_stale log record"

    log = str(stale_records[0].getMessage())
    for field in ("session_id=", "stored_session_id=", "profile=", "runtime_owner=", "reason=session_stale"):
        assert field in log, f"missing {field!r} in log: {log!r}"
    assert f"session_id={sid!r}" in log
