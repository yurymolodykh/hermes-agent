"""The ``/api/status`` garnish costs stay out of most snapshot collections.

Measured on the live gateway at 8 rps, ``SessionDB._read_one`` (the active-session COUNT query) and
the ``check_config_version`` YAML parse were together the largest single-column hot spots in the
warm ``_collect_status`` profile. Both answers are already documented as "bounded by the probe's
TTL alone" — neither is part of the liveness digest that must flip on the next poll — so each gets a
short memo that survives across collections and re-asks only when its input changes.

These tests pin the memo contracts:

* the active-session gauge re-queries state.db at most once per ``_STATUS_ACTIVE_SESSIONS_CACHE_TTL``;
* a config file stamp change forces the version memo to re-parse; identical stamps do not;
* a failed/empty count is not memoised (a transient error must be retried, not frozen).
"""

from __future__ import annotations

import asyncio

import pytest

from hermes_cli.web_routers import status as status_router


@pytest.fixture(autouse=True)
def _clean_memos():
    status_router._clear_active_sessions_cache()
    status_router._clear_config_version_memo()
    yield
    status_router._clear_active_sessions_cache()
    status_router._clear_config_version_memo()


def test_active_sessions_count_is_memoised_across_collections(monkeypatch):
    calls = []

    def fake_count():
        calls.append(1)
        return 7

    monkeypatch.setattr(status_router, "_count_status_active_sessions", fake_count)

    async def scenario():
        first = await status_router._status_active_sessions()
        second = await status_router._status_active_sessions()
        return first, second

    first, second = asyncio.run(scenario())
    assert (first, second) == (7, 7)
    assert len(calls) == 1, "the second collection must come from the memo, not a second COUNT"


def test_active_sessions_count_refreshes_after_the_memo_ttl(monkeypatch):
    calls = []

    def fake_count():
        calls.append(1)
        return len(calls)

    monkeypatch.setattr(status_router, "_count_status_active_sessions", fake_count)

    async def scenario():
        first = await status_router._status_active_sessions()

        # Age the memo past the TTL using the injectable clock: rewrite the stored (ts, value).
        for key in list(status_router._STATUS_ACTIVE_SESSIONS_CACHE):
            ts, value = status_router._STATUS_ACTIVE_SESSIONS_CACHE[key]
            status_router._STATUS_ACTIVE_SESSIONS_CACHE[key] = (
                ts - status_router._STATUS_ACTIVE_SESSIONS_CACHE_TTL - 1.0, value)
        return first, await status_router._status_active_sessions()

    first, second = asyncio.run(scenario())
    assert (first, second) == (1, 2)
    assert len(calls) == 2, "an aged memo must re-query the count"


def test_active_sessions_memo_is_keyed_by_store_path(monkeypatch):
    """A ``?profile=`` switcher must never read another store's cached count: distinct DB paths get
    independent memo slots (the gauge is deliberately store-wide, but per-store)."""
    calls = []

    def fake_count():
        calls.append(1)
        return len(calls)

    monkeypatch.setattr(status_router, "_count_status_active_sessions", fake_count)
    monkeypatch.setattr("hermes_state._default_db_path", lambda: "/store/a/state.db")

    async def scenario():
        a1 = await status_router._status_active_sessions()
        a2 = await status_router._status_active_sessions()  # same store -> memo hit
        # Switch to another store's DB path -> a fresh slot re-queries.
        monkeypatch.setattr("hermes_state._default_db_path", lambda: "/store/b/state.db")
        b1 = await status_router._status_active_sessions()
        return a1, a2, b1

    a1, a2, b1 = asyncio.run(scenario())
    assert (a1, a2, b1) == (1, 1, 2)
    assert len(calls) == 2, "two stores => two COUNTs; one store within its TTL => one"


class _FakeTimeout(asyncio.TimeoutError):
    pass


def test_a_timeout_is_not_memoised(monkeypatch):
    """A timeout/error returns 0 but is NOT frozen: the next collection retries the real count."""

    def flaky():
        return 5

    # First call times out -> 0, nothing memoised.
    monkeypatch.setattr(status_router, "_count_status_active_sessions", lambda: (_ for _ in ()).throw(_FakeTimeout()))

    async def scenario():
        timeout_value = await status_router._status_active_sessions()
        memo_after_timeout = bool(status_router._STATUS_ACTIVE_SESSIONS_CACHE)

        # Next call (DB recovers) re-queries and returns the real count.
        monkeypatch.setattr(status_router, "_count_status_active_sessions", flaky)
        recovered = await status_router._status_active_sessions()
        return timeout_value, memo_after_timeout, recovered

    timeout_value, memo_after_timeout, recovered = asyncio.run(scenario())
    assert timeout_value == 0
    assert not memo_after_timeout, "a timeout must not be memoised"
    assert recovered == 5, "the next collection retries the real count"


def test_config_version_is_memoised_until_a_stamp_changes(monkeypatch):
    """Identical stamps reuse the parse; a changed config file forces a re-parse (the changed YAML
    must surface on the next collection, matching the snapshot's own signature contract)."""
    state = {"stamp": 1000, "calls": 0}

    def fake_check(*_a, **_kw):
        state["calls"] += 1
        return (state["stamp"], 99)

    monkeypatch.setattr(status_router, "check_config_version", fake_check)

    first_stamp = [("config", state["stamp"], 10, 1), ("env", state["stamp"], 5, 2)]
    monkeypatch.setattr(status_router, "_config_version_stamp_key", lambda: first_stamp)

    a1 = status_router._config_version_memoized()
    a2 = status_router._config_version_memoized()  # same stamps -> memo hit
    assert a1 == a2 == (1000, 99)
    assert state["calls"] == 1, "identical stamps must reuse the cached parse"

    # The config file really changed, so the re-parse on the new stamps must yield the new value.
    state["stamp"] = 2000
    changed = [("config", state["stamp"], 10, 1), ("env", state["stamp"], 5, 2)]
    monkeypatch.setattr(status_router, "_config_version_stamp_key", lambda: changed)
    a3 = status_router._config_version_memoized()
    assert a3 == (2000, 99)
    assert state["calls"] == 2, "a changed stamp must force a re-parse"
