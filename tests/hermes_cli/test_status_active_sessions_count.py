"""``/api/status``'s ``active_sessions`` gauge must have NO row path (P3, card t_d37f39d4).

The gauge is public and unscoped, so the only safe shape for it is a COUNT: the day a row-returning
read sits next to a harmless-looking counter, the counter becomes the disclosure. These tests pin
the contract at the one seam that builds the number:

* ``_count_status_active_sessions`` goes through ``SessionDB.count_active_sessions`` and never
  touches ``list_sessions_rich`` (the old row projection) — a spy fails the test if it does;
* the value it publishes is an integer, not a rows collection;
* the number is DELIBERATELY unscoped (a whole-store readiness figure), documented in the code.
"""

from __future__ import annotations

import pytest


class _FakeDB:
    """Records which read the gauge made; a row projection is the failure this guards."""

    def __init__(self, count: int = 0) -> None:
        self._count = count
        self.calls: list[str] = []

    def count_active_sessions(self, *args, **kwargs) -> int:
        self.calls.append("count_active_sessions")
        return self._count

    def list_sessions_rich(self, *args, **kwargs):  # pragma: no cover - must never be called
        self.calls.append("list_sessions_rich")
        return [{"ended_at": None, "last_active": 0, "started_at": 0}]

    def close(self) -> None:
        self.calls.append("close")


@pytest.fixture
def status_module():
    from hermes_cli.web_routers import status
    return status


def test_the_gauge_counts_and_never_lists(status_module, monkeypatch):
    fake = _FakeDB(count=3)
    monkeypatch.setattr(status_module, "_open_session_db_for_profile", lambda profile, read_only: fake)
    # A store "exists"; the garnish's path check must pass.
    monkeypatch.setattr("hermes_state._default_db_path", lambda: __file__)

    value = status_module._count_status_active_sessions()

    assert value == 3
    assert isinstance(value, int)
    assert "list_sessions_rich" not in fake.calls, "the gauge must not project rows"
    assert fake.calls[0] == "count_active_sessions"
    assert fake.calls[-1] == "close"


def test_the_gauge_is_zero_when_no_store_exists(status_module, monkeypatch, tmp_path):
    missing = tmp_path / "absent" / "state.db"
    monkeypatch.setattr("hermes_state._default_db_path", lambda: missing)
    opened: list[object] = []
    monkeypatch.setattr(status_module, "_open_session_db_for_profile",
                        lambda profile, read_only: opened.append(profile))

    assert status_module._count_status_active_sessions() == 0
    assert opened == [], "a missing store must not be bootstrapped by a public probe"


def test_the_source_documents_the_deliberately_unscoped_number(status_module):
    # The operator-facing promise: the number is machine-level and carries no session identity.
    doc = status_module._count_status_active_sessions.__doc__ or ""
    assert "DELIBERATELY" in doc and "no session identity" in doc
