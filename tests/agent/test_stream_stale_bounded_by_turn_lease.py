"""The stale-stream guard must trip before the session-turn lease expires.

2026-11-21 incident: every profile configured ``providers.letovo.stale_timeout_seconds: 900``
while ``LEASE_TTL_SECONDS`` is 300. A provider stall therefore never reached the stale detector
(one hit in a whole day, 11:06:02) — the lease expired first and hard-interrupted the turn,
killing the card's run with exit 130 and burning a dispatcher retry. Twelve such kills and 129
``worker_receipt_timeout`` receipts were spent discovering that patience longer than the lease
is not patience at all.

The invariant these tests pin: a configured stale threshold is bounded by the lease, on BOTH the
streaming and the non-streaming resolvers, so a silent provider costs one request attempt
instead of the whole run.
"""

import pytest

from agent import chat_completion_helpers as helpers
from agent import turn_facade_lease
from hermes_cli.timeouts import get_provider_stale_timeout


def test_lease_ceiling_leaves_room_for_one_refresh_interval():
    """The ceiling sits below the TTL by at least one refresh interval: a stale kill must still be
    followed by a renewal that extends the authority, or the very next tick loses the lease."""
    assert turn_facade_lease.MAX_STREAM_STALE_SECONDS < turn_facade_lease.LEASE_TTL_SECONDS
    refresh_interval = 60.0  # ``_session_turn_lease_refresh_interval`` default
    assert turn_facade_lease.LEASE_TTL_SECONDS - turn_facade_lease.MAX_STREAM_STALE_SECONDS >= refresh_interval


@pytest.mark.parametrize("configured", [60.0, 110.0, 180.0])
def test_a_threshold_under_the_ceiling_is_untouched(configured):
    """Operator patience below the ceiling is respected verbatim — this is not a blanket clamp."""
    assert helpers._bound_stale_to_lease(configured) == configured


@pytest.mark.parametrize("configured", [240.1, 300.0, 900.0, 3600.0])
def test_a_threshold_over_the_ceiling_is_bounded_with_a_warning(configured, caplog):
    """Configuration above the lease ceiling yields the ceiling, and says why: silently honouring
    900s would keep killing runs, silently ignoring it would hide the operator's intent."""
    with caplog.at_level("WARNING"):
        bounded = helpers._bound_stale_to_lease(configured)
    assert bounded == turn_facade_lease.MAX_STREAM_STALE_SECONDS
    assert any("session-turn-lease ceiling" in record.getMessage() for record in caplog.records)


class _Probe:
    """Minimal host for the real resolvers: no network, no client construction."""

    def __init__(self, base_url):
        self.base_url = base_url
        self._base_url = base_url
        self.provider = "letovo"
        self.model = "deepseek-v4-flash"
        self.api_mode = "chat_completions"
        self.api_kwargs = {"model": self.model, "messages": [{"role": "user", "content": "hi"}]}
        self.run_budget_seconds = None
        self._run_budget_started_at = None


def _stream_stale(probe):
    """Runs the real streaming resolver on a stand-in for the streaming call object."""
    from types import SimpleNamespace

    holder = SimpleNamespace(agent=probe, api_kwargs=probe.api_kwargs, _stream_stale_timeout=None)
    holder._resolve_stale_timeout = helpers._StreamingCall._resolve_stale_timeout.__get__(holder)
    holder._resolve_stale_timeout()
    return holder._stream_stale_timeout


def test_real_streaming_resolver_honours_the_incident_config_but_stays_under_the_lease(monkeypatch):
    """The exact configured value from the incident (900s typed into the profile config) must come
    out of the real resolver at or below the lease ceiling, on the cloud endpoint in use."""
    assert get_provider_stale_timeout("letovo", "deepseek-v4-flash") in (None, 900.0, 110.0)
    monkeypatch.setattr(helpers, "get_provider_stale_timeout", lambda *_a: 900.0)
    resolved = _stream_stale(_Probe("https://llm.letovo.site/openai"))
    assert 0 < resolved <= turn_facade_lease.MAX_STREAM_STALE_SECONDS


def test_real_streaming_resolver_bounds_the_local_endpoint_branch_too(monkeypatch):
    """The 900s ``agent.local_stream_stale_timeout`` branch had the same flaw as the cloud one: a
    loopback provider that stops sending would be resolved by the lease, not the stale detector."""
    monkeypatch.setattr(helpers, "_local_stream_stale_timeout_default", lambda: 900.0)
    resolved = _stream_stale(_Probe("http://127.0.0.1:8080/v1"))
    assert resolved == turn_facade_lease.MAX_STREAM_STALE_SECONDS


def test_real_cloud_resolver_bounds_an_explicit_900s(monkeypatch):
    """The shared cloud resolver (streaming path, Bedrock) bounds explicit config too — an operator's
    900s cannot outlive the lease and silently never fire."""
    monkeypatch.setattr(helpers, "get_provider_stale_timeout", lambda *_a: 900.0)
    resolved = helpers._cloud_stale_timeout_for(_Probe("https://llm.letovo.site/openai"),
                                                _Probe("x").api_kwargs)
    assert resolved == turn_facade_lease.MAX_STREAM_STALE_SECONDS
