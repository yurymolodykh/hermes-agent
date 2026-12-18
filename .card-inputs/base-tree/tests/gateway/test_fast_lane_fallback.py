"""Fallback contract for the fast lane (card t_87d502da): a failed, timed-out or
empty fast attempt must return None so the caller runs the ordinary full pipeline —
the task never dies on the fast lane.
"""

import asyncio

import gateway.run_turn_fast_lane as fl
from gateway.run_turn_fast_lane import fast_lane_attempt

_ENABLED = {"fast_lane": {"enabled": True, "route_to_profile": True, "timeout_seconds": 5}}
_DISABLED = {}


def _attempt(message, *, is_internal=False):
    return asyncio.run(fast_lane_attempt(None, message, [], None, is_internal=is_internal))


class TestFastLaneFallback:
    def test_disabled_config_never_attempts(self, monkeypatch):
        called = []
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _DISABLED)
        monkeypatch.setattr("agent.fast_lane.run_fast_turn",
                            lambda *a, **k: called.append(1) or {"final_response": "x"})
        assert _attempt("Что такое TCP?") is None
        assert called == []

    def test_tool_request_falls_back(self, monkeypatch):
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _ENABLED)
        monkeypatch.setattr("agent.fast_lane.run_fast_turn",
                            lambda *a, **k: {"final_response": "не должен запускаться"})
        assert _attempt("Запусти тесты") is None

    def test_internal_turn_falls_back(self, monkeypatch):
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _ENABLED)
        assert _attempt("Что такое TCP?", is_internal=True) is None

    def test_successful_fast_answer_is_returned(self, monkeypatch):
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _ENABLED)
        monkeypatch.setattr("agent.fast_lane.run_fast_turn",
                            lambda *a, **k: {"final_response": "TCP — это протокол.",
                                             "messages": [], "api_call_count": 1})
        result = _attempt("Что такое TCP?")
        assert result is not None
        assert result["final_response"] == "TCP — это протокол."

    def test_fast_failure_falls_back_to_ordinary_route(self, monkeypatch):
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _ENABLED)
        monkeypatch.setattr("agent.fast_lane.run_fast_turn", lambda *a, **k: None)
        assert _attempt("Что такое TCP?") is None

    def test_fast_exception_falls_back(self, monkeypatch):
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _ENABLED)

        def boom(*a, **k):
            raise RuntimeError("provider down")

        monkeypatch.setattr("agent.fast_lane.run_fast_turn", boom)
        assert _attempt("Что такое TCP?") is None

    def test_fast_timeout_falls_back(self, monkeypatch):
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _ENABLED)
        import agent.fast_lane as afl
        import threading

        monkeypatch.setattr(afl, "load_fast_lane_config",
                            lambda cfg: afl.FastLaneConfig(enabled=True, timeout_seconds=0.2))

        def slow(*a, **k):
            threading.Event().wait(2)
            return {"final_response": "поздно"}

        monkeypatch.setattr(afl, "run_fast_turn", slow)
        assert _attempt("Что такое TCP?") is None

    def test_empty_fast_answer_falls_back(self, monkeypatch):
        monkeypatch.setattr(fl, "_gateway_fast_lane_config", lambda: _ENABLED)
        monkeypatch.setattr("agent.fast_lane.run_fast_turn", lambda *a, **k: {"final_response": ""})
        assert _attempt("Что такое TCP?") is None


class TestRunFastTurnSafety:
    def test_unresolvable_runtime_returns_none(self, monkeypatch):
        from agent.fast_lane import FastLaneConfig, run_fast_turn

        monkeypatch.setattr("agent.fast_lane.resolve_fast_runtime", lambda profile: None)
        assert run_fast_turn("Что такое TCP?", [], FastLaneConfig(enabled=True)) is None

    def test_agent_exception_is_swallowed(self, monkeypatch):
        from agent.fast_lane import FastLaneConfig, run_fast_turn
        import sys
        from types import SimpleNamespace

        monkeypatch.setattr("agent.fast_lane.resolve_fast_runtime",
                            lambda profile: ("m", {"api_key": "k", "base_url": "u", "provider": "p"}))

        def boom(**kwargs):
            raise RuntimeError("cannot build agent")

        monkeypatch.setitem(sys.modules, "run_agent", SimpleNamespace(AIAgent=boom))
        assert run_fast_turn("Что такое TCP?", [], FastLaneConfig(enabled=True)) is None
