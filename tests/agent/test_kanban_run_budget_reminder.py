"""t_0c55ac46: card run-budget reminder at the 100th minute (5999 -> none, 6000 -> once).

Platform test for the card-only soft budget lift in ``gateway/session_kanban.py``:
the one-shot ``_maybe_inject_run_budget_wrapup`` notice must stay silent at 5999 s,
appear exactly once at 6000 s, and the hard fuse ``DEFAULT_MAX_RUNTIME_SECONDS`` must
stay 9000 s (owner decision 22.12.2026; was 7200 s until then).
Profile budgets (ordinary chats) are not touched.
"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_patched_session_kanban():
    """Load the patched module in isolation: only the pure helper is exercised."""
    src = ROOT / "gateway" / "session_kanban.py"
    assert src.is_file(), f"session_kanban.py is missing: {src}"
    # Importing the real module pulls the state runtime; the helper has no state deps, so
    # execute just the helper definition plus the formula by exec of the module source is
    # avoided: we exec the helper function source block we inserted.
    text = src.read_text(encoding="utf-8")
    start = text.index("def _card_run_budget_seconds(")
    end = text.index("\n\ndef build_kanban_policy(")
    ns: dict = {}
    exec(text[start:end], ns)
    return ns["_card_run_budget_seconds"]


def test_card_budget_gives_the_100th_minute_for_the_default_fuse():
    fn = _load_patched_session_kanban()
    budget = fn(7200)
    assert budget == pytest.approx(7500.0), budget
    # the notice fires at 80 % of the frozen budget -> exactly 6000 s
    assert 0.8 * budget == pytest.approx(6000.0)


def test_card_budget_is_none_without_a_fuse():
    fn = _load_patched_session_kanban()
    assert fn(None) is None
    assert fn(0) is None
    assert fn("bad") is None


def _agent_with_budget(seconds: float, started: float):
    import types

    agent = types.SimpleNamespace(
        run_budget_seconds=seconds,
        _run_budget_started_at=started,
        _run_budget_wrapup_injected=False,
    )
    return agent


def test_wrapup_notice_silent_at_5999_seconds():
    from agent.conversation_loop import _maybe_inject_run_budget_wrapup

    now = time.time()
    agent = _agent_with_budget(7500.0, now - 5999)
    messages = [{"role": "user", "content": "work"},
                {"role": "tool", "content": "result"}]
    orig = time.time
    time.time = lambda: now
    try:
        assert _maybe_inject_run_budget_wrapup(agent, messages) is False
        assert agent._run_budget_wrapup_injected is False
        assert len(messages) == 2
    finally:
        time.time = orig


def test_wrapup_notice_fires_once_at_6000_seconds():
    from agent.conversation_loop import (
        RUN_BUDGET_WRAPUP_NOTICE,
        _maybe_inject_run_budget_wrapup,
    )

    now = time.time()
    agent = _agent_with_budget(7500.0, now - 6000)
    messages = [{"role": "user", "content": "work"},
                {"role": "tool", "content": "result"}]
    orig = time.time
    time.time = lambda: now
    try:
        assert _maybe_inject_run_budget_wrapup(agent, messages) is True
        assert agent._run_budget_wrapup_injected is True
        body = messages[-1]["content"]
        assert isinstance(body, str) and body.count(RUN_BUDGET_WRAPUP_NOTICE) == 1
        assert body.endswith(RUN_BUDGET_WRAPUP_NOTICE)
        # second call: one-shot latch, no second notice
        assert _maybe_inject_run_budget_wrapup(agent, messages) is False
        assert messages[-1]["content"].count(RUN_BUDGET_WRAPUP_NOTICE) == 1
    finally:
        time.time = orig


def test_hard_fuse_is_still_9000_in_the_running_install():
    from hermes_cli import kanban_db as kb

    assert kb.DEFAULT_MAX_RUNTIME_SECONDS == 9000
