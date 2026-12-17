"""Light-task iteration budget (card t_b3d3a555, Д5-3).

The light class (short tool-free справка/письмо) must not accumulate 20+ model calls.
With ``agent.light_task_budget`` (default on) the turn starts with a hard 4-6 call cap;
on exhaustion the existing budget stop requests one toolless summary and attaches a
note; the cap is restored on the next (non-light) turn.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent.light_budget import (
    LIGHT_BUDGET_MAX,
    LIGHT_BUDGET_MIN,
    is_light_request,
    light_budget_for_turn,
    load_light_budget_config,
)


def _cfg(enabled=True, max_iterations=5):
    return {"agent": {"light_task_budget": {"enabled": enabled, "max_iterations": max_iterations}}}


def test_config_absent_is_off_and_malformed_is_off():
    # Owner decision 17.12.2026: the code default is DISABLED — an absent/empty section
    # must never apply the 5-iteration cap, and a new profile without the section gets 240.
    assert load_light_budget_config({}) == (False, 5)
    assert load_light_budget_config({"agent": {}}) == (False, 5)
    assert load_light_budget_config(_cfg(enabled=False)) == (False, 5)
    assert load_light_budget_config({"agent": {"light_task_budget": "bad"}}) == (False, 5)
    # and the turn-level helper returns None for a short text request under empty config
    assert light_budget_for_turn("привет", config={}) is None


@pytest.mark.parametrize(("raw", "expected"), [(1, LIGHT_BUDGET_MIN), (4, 4), (6, 6), (50, LIGHT_BUDGET_MAX), ("5", 5), ("x", 5), (True, 5)])
def test_config_clamps_to_4_6(raw, expected):
    enabled, cap = load_light_budget_config(_cfg(max_iterations=raw))
    assert enabled is True and cap == expected


def test_light_predicate_matches_short_text_only_request():
    assert is_light_request("Напиши проект ответа команде на запрос о сроках")
    assert is_light_request("Дай справку: что такое TCP")
    assert not is_light_request("Запусти тесты и пришли лог")
    assert not is_light_request("Посмотри файл /home/hermes/x.md")
    assert not is_light_request(None)


def test_budget_only_for_light_request_with_config_enabled():
    q = "Напиши письмо-проект команде"
    assert light_budget_for_turn(q, config=_cfg()) == 5
    assert light_budget_for_turn("Запусти тесты", config=_cfg()) is None
    assert light_budget_for_turn(q, config=_cfg(enabled=False)) is None


def test_turn_start_applies_then_restores_budget(monkeypatch):
    from agent.turn_context import _reset_per_turn_agent_state
    from agent.iteration_budget import IterationBudget

    agent = SimpleNamespace(
        max_iterations=240,
        iteration_budget=IterationBudget(240),
        api_mode="chat_completions",
        quiet_mode=True,
        _tool_guardrails=SimpleNamespace(reset_for_turn=lambda: None),
        _memory_store=None,
        _compression_warning=None,
        model="m",
        provider="p",
    )
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: _cfg(),
    )
    # a light turn starts with the small cap
    _reset_per_turn_agent_state(agent, user_message="Напиши письмо команде")
    assert agent.iteration_budget.max_total == 5
    assert agent._light_turn_budget == 5
    # a non-light turn restores the base budget
    _reset_per_turn_agent_state(agent, user_message="Запусти тесты и пришли лог")
    assert agent.iteration_budget.max_total == 240
    assert agent._light_turn_budget is None
    # opted-out config leaves even a light turn on the base budget
    monkeypatch.setattr("hermes_cli.config.load_config_readonly", lambda: _cfg(enabled=False))
    _reset_per_turn_agent_state(agent, user_message="Напиши письмо команде")
    assert agent.iteration_budget.max_total == 240
    assert agent._light_turn_budget is None


def test_budget_stop_names_the_light_cap_and_marks_the_answer():
    from agent.turn_finalizer import _resolve_budget_fallback

    agent = SimpleNamespace(
        max_iterations=240,
        _light_turn_budget=5,
        iteration_budget=SimpleNamespace(remaining=0, used=5, max_total=5),
        quiet_mode=True,
        _emit_diagnostic_status=lambda *a, **k: None,
        _safe_print=lambda *a, **k: None,
        _handle_max_iterations=lambda messages, n: "Лучший ответ на пяти шагах",
        _format_turn_completion_explanation=lambda reason: f"note for {reason}",
        model="m",
    )
    out, reason, preserved, interrupted = _resolve_budget_fallback(
        agent, final_response=None, api_call_count=5, interrupted=False, failed=False,
        messages=[{"role": "user", "content": "Напиши письмо"}],
        _turn_exit_reason="budget_exhausted",
        _pending_verification_response=None,
        _pending_verification_response_previewed=False,
        logger=MagicMock(),
    )
    assert reason == "max_iterations_reached(5/5)"
    assert out.startswith("Лучший ответ на пяти шагах")
    assert "note for max_iterations_reached(5/5)" in out
    assert preserved is False and interrupted is False
