"""Tests for ``fallback_matrix`` — the fallback chain chosen by the PRIMARY model.

Two independent primary/backup pairs must be able to run at the same time: a flat
``fallback_providers`` list cannot tell which primary it belongs to. A ``fallback_matrix`` row keyed
by provider+model gives that primary its own chain; a primary without a row keeps the old flat
behaviour exactly.
"""

from __future__ import annotations

import types

import pytest

import hermes_yaml as yaml
from hermes_cli.fallback_config import (
    matrix_chain_for_primary,
    select_fallback_chain,
    select_fallback_chain_for_config,
)

_LETOVO_HALOGEN = {
    "primary": {"provider": "letovo", "model": "deepseek-v4-flash"},
    "chain": [
        {
            "provider": "halogen",
            "model": "halogen-qwen3.8-flash-next",
            "base_url": "http://127.0.0.1:8741/v1",
            "key_env": "HALOGEN_API_KEY",
        }
    ],
}
_HALOGEN_LETOVO = {
    "primary": {"provider": "halogen", "model": "halogen-qwen3.8-flash-next"},
    "chain": [
        {"provider": "letovo", "model": "deepseek-v4-flash", "key_env": "LETOVO_LLM_API_KEY"}
    ],
}
_LETOVO_QWEN = {
    "primary": {"provider": "letovo", "model": "qwen4-35b-a3b"},
    "chain": [{"provider": "qwen4-4090", "model": "qwen4-35b-a3b", "key_env": "QWEN4_4090_API_KEY"}],
}
_QWEN_LETOVO = {
    "primary": {"provider": "qwen4-4090", "model": "qwen4-35b-a3b"},
    "chain": [{"provider": "letovo", "model": "qwen4-35b-a3b", "key_env": "LETOVO_LLM_API_KEY"}],
}


def _matrix_config(**overrides):
    cfg = {
        "model": {"provider": "letovo", "default": "deepseek-v4-flash"},
        "fallback_providers": [{"provider": "halogen", "model": "halogen-qwen3.8-flash-next"}],
        "fallback_matrix": [_LETOVO_HALOGEN, _HALOGEN_LETOVO, _LETOVO_QWEN, _QWEN_LETOVO],
    }
    cfg.update(overrides)
    return cfg


class TestMatrixScenarios:
    """Four primary routes, each resolving to its own backup."""

    @pytest.mark.parametrize(
        "provider, model, expected_provider, expected_model",
        [
            ("letovo", "deepseek-v4-flash", "halogen", "halogen-qwen3.8-flash-next"),
            ("halogen", "halogen-qwen3.8-flash-next", "letovo", "deepseek-v4-flash"),
            ("letovo", "qwen4-35b-a3b", "qwen4-4090", "qwen4-35b-a3b"),
            ("qwen4-4090", "qwen4-35b-a3b", "letovo", "qwen4-35b-a3b"),
        ],
    )
    def test_primary_gets_its_own_chain(self, provider, model, expected_provider, expected_model):
        chain = select_fallback_chain(_matrix_config(), provider, model) or []
        assert len(chain) == 1
        assert chain[0]["provider"] == expected_provider
        assert chain[0]["model"] == expected_model

    def test_two_pairs_run_side_by_side(self):
        cfg = _matrix_config()
        first = select_fallback_chain(cfg, "letovo", "deepseek-v4-flash")
        second = select_fallback_chain(cfg, "letovo", "qwen4-35b-a3b")
        assert first != second
        assert first[0]["provider"] == "halogen"
        assert second[0]["provider"] == "qwen4-4090"

    def test_chain_entry_keeps_its_fields(self):
        chain = select_fallback_chain(_matrix_config(), "letovo", "deepseek-v4-flash")
        assert chain[0] == {
            "provider": "halogen",
            "model": "halogen-qwen3.8-flash-next",
            "base_url": "http://127.0.0.1:8741/v1",
            "key_env": "HALOGEN_API_KEY",
        }


class TestFallbackToFlatList:
    def test_unknown_primary_keeps_fallback_providers(self):
        cfg = _matrix_config()
        chain = select_fallback_chain(cfg, "openrouter", "anthropic/claude-sonnet-4.6")
        assert chain == [{"provider": "halogen", "model": "halogen-qwen3.8-flash-next"}]

    def test_no_matrix_key_keeps_old_behaviour(self):
        cfg = {
            "model": {"provider": "letovo", "default": "deepseek-v4-flash"},
            "fallback_providers": [{"provider": "halogen", "model": "halogen-qwen3.8-flash-next"}],
        }
        assert select_fallback_chain(cfg, "letovo", "deepseek-v4-flash") == cfg["fallback_providers"]
        assert select_fallback_chain_for_config(cfg) == cfg["fallback_providers"]

    def test_same_model_other_provider_does_not_match(self):
        cfg = _matrix_config(
            fallback_matrix=[
                {
                    "primary": {"provider": "other", "model": "deepseek-v4-flash"},
                    "chain": [{"provider": "nous", "model": "Hermes-4"}],
                }
            ]
        )
        chain = select_fallback_chain(cfg, "letovo", "deepseek-v4-flash")
        assert chain == [{"provider": "halogen", "model": "halogen-qwen3.8-flash-next"}]

    def test_malformed_rows_are_ignored(self):
        cfg = _matrix_config(
            fallback_matrix=["junk", {"primary": {"provider": "letovo"}}, 7],
        )
        assert matrix_chain_for_primary(cfg, "letovo", "deepseek-v4-flash") is None
        assert select_fallback_chain(cfg, "letovo", "deepseek-v4-flash") == cfg["fallback_providers"]


class TestAliasesAndBaseUrl:
    def test_custom_prefix_and_case_are_normalized(self):
        assert matrix_chain_for_primary(_matrix_config(), "custom:letovo", "DEEPSEEK-V4-FLASH") is not None
        assert matrix_chain_for_primary(_matrix_config(), "LETOVO", "deepseek-v4-flash") is not None

    def test_shared_base_url_matches_provider_alias(self):
        # letovo-qwen4 and letovo are two config names for one endpoint (same base_url).
        cfg = {
            "providers": {
                "letovo": {"base_url": "https://llm.letovo.site/openai"},
                "letovo-qwen4": {"base_url": "https://llm.letovo.site/openai"},
            },
            "fallback_matrix": [
                {
                    "primary": {"provider": "letovo", "model": "qwen4-35b-a3b"},
                    "chain": [{"provider": "qwen4-4090", "model": "qwen4-35b-a3b"}],
                }
            ],
        }
        chain = select_fallback_chain(cfg, "letovo-qwen4", "qwen4-35b-a3b")
        assert chain == [{"provider": "qwen4-4090", "model": "qwen4-35b-a3b"}]

    def test_primary_base_url_argument_matches_row(self):
        cfg = {
            "fallback_matrix": [
                {
                    "primary": {
                        "provider": "letovo",
                        "model": "qwen4-35b-a3b",
                        "base_url": "https://llm.letovo.site/openai",
                    },
                    "chain": [{"provider": "qwen4-4090", "model": "qwen4-35b-a3b"}],
                }
            ],
        }
        chain = select_fallback_chain(
            cfg, "custom:letovo-qwen4", "qwen4-35b-a3b", "https://llm.letovo.site/openai/"
        )
        assert chain == [{"provider": "qwen4-4090", "model": "qwen4-35b-a3b"}]


class TestEmptyChain:
    def test_explicit_empty_chain_disables_fallback_for_that_primary(self):
        cfg = _matrix_config(
            fallback_matrix=[{"primary": {"provider": "letovo", "model": "deepseek-v4-flash"}, "chain": []}]
        )
        assert matrix_chain_for_primary(cfg, "letovo", "deepseek-v4-flash") == []
        assert select_fallback_chain(cfg, "letovo", "deepseek-v4-flash") == []
        # another primary still gets the flat list
        assert select_fallback_chain(cfg, "openrouter", "claude") == cfg["fallback_providers"]


class TestConfigReadAndAgentInit:
    def test_matrix_is_read_from_temp_config(self, tmp_path, monkeypatch):
        home = tmp_path / ".hermes"
        home.mkdir()
        (home / "config.yaml").write_text(yaml.safe_dump(_matrix_config()), encoding="utf-8")
        monkeypatch.setenv("HERMES_HOME", str(home))
        from hermes_cli.config import load_config

        cfg = load_config()
        chain = select_fallback_chain(cfg, "letovo", "qwen4-35b-a3b")
        assert chain == [{"provider": "qwen4-4090", "model": "qwen4-35b-a3b", "key_env": "QWEN4_4090_API_KEY"}]

    def test_init_fallback_chain_uses_matrix_row_for_agent_primary(self, monkeypatch):
        from agent.agent_init_fallback import _init_fallback_chain

        monkeypatch.setattr(
            "hermes_cli.config.load_config_readonly", lambda: _matrix_config(), raising=False
        )
        agent = types.SimpleNamespace(
            provider="qwen4-4090", model="qwen4-35b-a3b", base_url="http://127.0.0.1:8082/v1",
            quiet_mode=True,
        )
        _init_fallback_chain(agent, [{"provider": "halogen", "model": "halogen-qwen3.8-flash-next"}])
        assert agent._fallback_chain == [
            {"provider": "letovo", "model": "qwen4-35b-a3b", "key_env": "LETOVO_LLM_API_KEY"}
        ]

    def test_init_fallback_chain_keeps_flat_chain_without_row(self, monkeypatch):
        from agent.agent_init_fallback import _init_fallback_chain

        monkeypatch.setattr(
            "hermes_cli.config.load_config_readonly", lambda: _matrix_config(), raising=False
        )
        agent = types.SimpleNamespace(
            provider="openrouter", model="claude", base_url="", quiet_mode=True
        )
        flat = [{"provider": "halogen", "model": "halogen-qwen3.8-flash-next"}]
        _init_fallback_chain(agent, flat)
        assert agent._fallback_chain == flat
