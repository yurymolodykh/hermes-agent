"""Circuit breaker arming for transient transport failover (timeout/overload/5xx).

Regression for the platform-audit-2026-12 repair: llm.letovo.site fails with APITimeout and
SSL UNEXPECTED_EOF, which classify as ``FailoverReason.timeout``. ``_arm_rate_limit_cooldown``
previously armed the ``_rate_limited_until`` breaker ONLY for rate-limit reasons, so a
persistently-down primary was re-selected every next turn and the reserve provider (halogen)
was never used for simple tasks until the slow timeout dance replayed.

The breaker must park the primary for an extended exponential cooldown on TRANSIENT transport
reasons too (what letovo actually produces), and must NOT arm for deterministic/non-transient
verdicts (honest retry: only transient faults gate the primary).
"""

import time
from unittest.mock import patch

from agent.error_classifier import FailoverReason
from agent.fallback_cooldown import _arm_rate_limit_cooldown


def _make_agent(*, provider="letovo", fallback_activated=False, backoff_count=0,
               rate_limited_until=0.0):
    return type(
        "AgentStub",
        (),
        {
            "provider": provider,
            "_primary_runtime": {"provider": "letovo", "model": "deepseek-v4-flash"},
            "_fallback_activated": fallback_activated,
            "_rate_limit_backoff_count": backoff_count,
            "_rate_limited_until": rate_limited_until,
        },
    )()


# ``_provider_reset_delay`` lazily imports agent.credential_pool → hermes_cli.auth → pm.install_hint,
# an import chain that is brittle in the sandbox; mock it to None so the exponential path (the one
# letovo's APITimeout/SSL failures take — no provider-declared reset) is what we exercise.
def _arm(agent, reason):
    with patch("agent.fallback_cooldown._provider_reset_delay", return_value=None):
        return _arm_rate_limit_cooldown(agent, reason)


def test_timeout_arms_breaker_with_exponential_backoff():
    """letovo's real failure mode (APITimeout/SSL → timeout) parks the primary."""
    agent = _make_agent(backoff_count=0)
    seconds = _arm(agent, FailoverReason.timeout)
    # First transport failure -> 60s exponential floor, armed in the future.
    assert seconds is not None and seconds >= 60
    assert agent._rate_limited_until > time.monotonic()
    assert agent._rate_limit_backoff_count == 1


def test_transport_breaker_escalates_exponentially():
    """Repeated transport failures climb the ladder so the cooldown extends (up to 4h)."""
    agent = _make_agent(backoff_count=3)
    _arm(agent, FailoverReason.timeout)
    second = _arm(agent, FailoverReason.overloaded)
    # 60 * 2^4 = 960s at backoff_count=4; strictly greater than the first 60s.
    assert second > 60


def test_transport_reason_does_not_rearm_when_not_leaving_primary():
    """While already on the fallback (halogen), a transport fault does not re-arm the breaker."""
    agent = _make_agent(provider="halogen", fallback_activated=True)
    assert _arm(agent, FailoverReason.timeout) is None


def test_format_error_does_not_arm_breaker():
    """Deterministic client verdicts arm nothing — the honest retry keeps them from parking."""
    agent = _make_agent()
    seconds = _arm(agent, FailoverReason.format_error)
    assert seconds is None
    assert agent._rate_limited_until == 0.0


def test_billing_arms_breaker():
    """Billing keeps its historical rate-limit-family arming (unchanged behaviour)."""
    agent = _make_agent()
    seconds = _arm(agent, FailoverReason.billing)
    assert seconds is not None
    assert agent._rate_limited_until > time.monotonic()
