"""Session-contextvar isolation between tests sharing one pytest process.

Regression for cross-file contamination found when scripts/run_card_tests.sh
ran test_kanban_route_anchor_capture.py together with
tests/hermes_cli/test_kanban_notify.py in one pytest process: the anchor test's
``_clear_session_env`` left ``""`` in the HERMES_SESSION_* ContextVars — an
explicit clear that intentionally masks the os.environ fallback — and the
notify origin tests read ``""`` instead of their monkeypatched env values.
The root conftest ``_isolate_session_context_vars`` fixture now resets the vars
before every test; this pair pins that contract in CI (the per-file runner
keeps both tests in one process, definition order): a preceding test's cleared
contextvars must not shadow a later test's os.environ fallback.
"""
from gateway.session_context import _SESSION_PLATFORM, get_session_env


def test_a_leaves_cleared_contextvars_behind():
    """Deliberate contamination: simulates _clear_session_env leaving "" in the vars."""
    _SESSION_PLATFORM.set("")


def test_b_env_fallback_survives_a_preceding_clear(monkeypatch):
    """Without the isolation fixture, test_a's "" masks this env value ("" is
    authoritative, no os.environ fallback) and this assert fails."""
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "telegram")
    assert get_session_env("HERMES_SESSION_PLATFORM") == "telegram"
