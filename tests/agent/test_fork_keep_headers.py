"""SPIKE: engine fork/keep request headers (``fork_keep_headers`` on a provider entry).

Off by default. When a provider entry names the headers, the main-turn request carries ONE
handle per conversation under both roles, derived from the same rotation-stable affinity key
the other sticky headers use; a route that declares nothing sends nothing, and a caller-pinned
value survives. Auxiliary (side) calls never carry them — their history differs, so a ``keep``
there would replace the conversation's own kept state.
"""

from __future__ import annotations

from unittest.mock import patch

from typing import Any

from agent import auxiliary_client as aux
from agent.chat_completion_helpers import build_api_kwargs
from agent.fork_keep_headers import fork_keep_handle, merge_fork_keep_headers
from hermes_cli.config_providers import normalize_fork_keep_headers
from run_agent import AIAgent

_MSGS = [{"role": "user", "content": "hello"}]
_BASE = "http://127.0.0.1:8741/v1"
_KEEP = "X-Halogen-Keep"
_FROM = "X-Halogen-From"


def _agent(session_id: str, api_mode: str = "chat_completions") -> AIAgent:
    agent = AIAgent(
        api_key="test-key", base_url=_BASE, model="qwen-test", provider="halogen-lan",
        api_mode=api_mode, quiet_mode=True, skip_context_files=True, skip_memory=True,
        session_id=session_id,
    )
    agent._anthropic_base_url = _BASE
    return agent


def _providers(declared: dict[str, str] | None):
    entry: dict[str, Any] = {"name": "halogen-lan", "provider_key": "halogen-lan", "base_url": _BASE}
    if declared is not None:
        entry["fork_keep_headers"] = declared
    return patch("hermes_cli.config.get_compatible_custom_providers", return_value=[entry])


def test_declared_route_carries_one_stable_handle_on_every_turn():
    with _providers({"keep": _KEEP, "from": _FROM}):
        first = build_api_kwargs(_agent("sess-A"), _MSGS)["extra_headers"]
        second = build_api_kwargs(_agent("sess-A"), _MSGS)["extra_headers"]
        assert first[_KEEP] == first[_FROM] == second[_KEEP] == second[_FROM]
        assert first[_KEEP] == fork_keep_handle("sess-A")
        # The raw session id never goes on the wire; the handle is opaque and prefixed.
        assert "sess-A" not in first[_KEEP] and first[_KEEP].startswith("hermes-")
        # Another conversation gets another handle.
        other = build_api_kwargs(_agent("sess-B"), _MSGS)["extra_headers"]
        assert other[_KEEP] != first[_KEEP]


def test_every_wire_mode_gets_the_headers():
    with _providers({"keep": _KEEP, "from": _FROM}):
        chat = build_api_kwargs(_agent("sess-A"), _MSGS)["extra_headers"]
        anthropic = build_api_kwargs(_agent("sess-A", api_mode="anthropic_messages"), _MSGS)["extra_headers"]
        assert chat[_KEEP] == anthropic[_KEEP] == fork_keep_handle("sess-A")


def test_undeclared_route_sends_nothing():
    for declared in (None, {}):
        with _providers(declared):
            for api_mode in ("chat_completions", "anthropic_messages"):
                headers = build_api_kwargs(_agent("sess-A", api_mode=api_mode), _MSGS).get("extra_headers") or {}
                assert _KEEP not in headers and _FROM not in headers


def test_caller_pinned_header_wins():
    with _providers({"keep": _KEEP, "from": _FROM}):
        pinned = _agent("sess-A")
        pinned.request_overrides = {"extra_headers": {_KEEP: "pinned-by-caller"}}
        headers = build_api_kwargs(pinned, _MSGS)["extra_headers"]
        assert headers[_KEEP] == "pinned-by-caller"
        assert headers[_FROM] == fork_keep_handle("sess-A")


def test_keep_only_declaration_sends_only_keep():
    with _providers({"keep": _KEEP}):
        headers = build_api_kwargs(_agent("sess-A"), _MSGS)["extra_headers"]
        assert headers[_KEEP] == fork_keep_handle("sess-A") and _FROM not in headers


def test_side_calls_never_carry_keep_because_their_history_differs():
    with _providers({"keep": _KEEP, "from": _FROM}):
        token = aux.set_runtime_main("halogen-lan", "qwen-test", base_url=_BASE, session_id="sess-A")
        try:
            headers = aux._build_call_kwargs("halogen-lan", "qwen-test", _MSGS, base_url=_BASE).get("extra_headers") or {}
        finally:
            aux._RUNTIME_MAIN_CONTEXT.reset(token)
        assert _KEEP not in headers and _FROM not in headers


def test_no_handle_without_a_conversation_key():
    assert fork_keep_handle("") == "" and fork_keep_handle(None) == ""  # type: ignore[arg-type]
    kwargs = {"extra_headers": {}}
    with _providers({"keep": _KEEP, "from": _FROM}):
        assert merge_fork_keep_headers(kwargs, "halogen-lan", _BASE, "")["extra_headers"] == {}


def test_config_normalizer_accepts_partial_and_drops_junk():
    assert normalize_fork_keep_headers({"keep": " X-Halogen-Keep ", "from": _FROM}) == {
        "keep": _KEEP, "from": _FROM}
    assert normalize_fork_keep_headers({"keep": _KEEP, "bogus": "x", "from": 3}) == {"keep": _KEEP}
    assert normalize_fork_keep_headers(None) == {} and normalize_fork_keep_headers("nope") == {}
