"""A failed config load hands ``_parse_compression_config`` ``{}``; every key must fall back to
DEFAULT_CONFIG, and an explicit ``threshold_tokens: null`` must stay the ratio-only opt-out."""

from types import SimpleNamespace

import pytest
from pytest import approx

from agent.agent_init import _parse_compression_config
from hermes_cli.config import DEFAULT_CONFIG


def _agent():
    return SimpleNamespace(model="m", provider="openrouter", api_mode="chat_completions", quiet_mode=True)


@pytest.mark.parametrize(
    ("agent_cfg", "expected"),
    [
        ({}, DEFAULT_CONFIG["compression"]["threshold_tokens"]),  # config-load failure → shipped default
        ({"compression": {"threshold_tokens": None}}, None),  # explicit null → ratio-only opt-out
    ],
)
def test_threshold_tokens_default_and_null_opt_out(agent_cfg, expected):
    cs = _parse_compression_config(_agent(), agent_cfg)
    assert cs.threshold_tokens == expected
    assert cs.threshold == DEFAULT_CONFIG["compression"]["threshold"]


@pytest.mark.parametrize(
    ("agent_cfg", "expected"),
    [
        ({}, 0.75),  # config-load failure → shipped default (historical floor)
        ({"compression": {"small_ctx_threshold": None}}, 0.75),  # explicit null → shipped default
        ({"compression": {"small_ctx_threshold": 0}}, 0.0),  # disabled: no small-window raise
        ({"compression": {"small_ctx_threshold": 0.70}}, 0.70),  # configured floor
        ({"compression": {"small_ctx_threshold": "garbage"}}, 0.75),  # unparsable → default
    ],
)
def test_small_ctx_threshold_key_reaches_the_settings(agent_cfg, expected):
    """The registered key must be readable through ``_parse_compression_config`` (the agent's one
    reader); an absent/null key keeps the shipped 0.75 and <= 0 disables the raise."""
    assert DEFAULT_CONFIG["compression"]["small_ctx_threshold"] == 0.75
    assert _parse_compression_config(_agent(), agent_cfg).small_ctx_threshold == approx(expected)
