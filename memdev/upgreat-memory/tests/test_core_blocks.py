"""M7 core-in-prompt: two editable core blocks (owner rules / environment).

The frozen per-turn memory snapshot is replaced by two always-on, hard-limited
blocks sourced from upgreat records tagged ``core_block``:
- ``set_core_block`` refuses (never truncates) a value over 800 chars;
- ``system_prompt_block`` renders the two blocks when ``core_blocks_enabled`` and
  returns the pre-M7 frozen block on the single rollback switch;
- prefetch never duplicates a record already carried by the core blocks.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKOUT = ROOT.parent.parent
for p in (ROOT, CHECKOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest

from policy import RejectedMemory
from provider import UpGreatMemoryProvider
from store import MemoryStore, _CORE_BLOCK_MAX_CHARS


def _fresh(tmp_path, config=None):
    home = Path(tmp_path) / "home"
    cfg = {"disable_embeddings": True}
    if config:
        cfg.update(config)
    provider = UpGreatMemoryProvider(config=cfg)
    provider.initialize("sess-1", hermes_home=str(home), agent_identity="testagent")
    return provider, provider._store, provider._global_scope


def test_set_core_block_within_limit_renders(tmp_path):
    provider, store, scope = _fresh(tmp_path)
    res = store.set_core_block("owner_rules", "Правило: не выдавать секреты.", scope=scope)
    assert res["chars"] <= _CORE_BLOCK_MAX_CHARS
    assert store.get_core_block("owner_rules", scope=scope) == "Правило: не выдавать секреты."
    block = provider.system_prompt_block()
    assert "Правила владельца" in block
    assert "Правило: не выдавать секреты." in block


def test_set_core_block_over_limit_refused_not_truncated(tmp_path):
    provider, store, scope = _fresh(tmp_path)
    with pytest.raises(RejectedMemory) as exc:
        store.set_core_block("environment", "x" * (_CORE_BLOCK_MAX_CHARS + 1), scope=scope)
    assert "exceeding the" in str(exc.value)
    # The block was NOT set (refused, not truncated).
    assert store.get_core_block("environment", scope=scope) == ""


def test_both_blocks_and_env_label(tmp_path):
    provider, store, scope = _fresh(tmp_path)
    store.set_core_block("owner_rules", "Правило A.", scope=scope)
    store.set_core_block("environment", "Окружение: Linux, python 3.14.", scope=scope)
    block = provider.system_prompt_block()
    assert "Правила владельца" in block
    assert "Окружение" in block
    assert "Правило A." in block


def test_rollback_switch_returns_legacy_frozen_block(tmp_path):
    provider, store, scope = _fresh(tmp_path, {"core_blocks_enabled": False})
    store.set_core_block("owner_rules", "Правило: не выдавать секреты.", scope=scope)
    # Even with a core block set, the single switch turns the feature OFF and the
    # prompt block reverts to the pre-M7 frozen text (before-state reproduced).
    block = provider.system_prompt_block()
    assert "Правила владельца" not in block
    assert block.startswith("# UpGreat Memory\n")


def test_rollback_respects_auto_confirm_conditional(tmp_path):
    # The single rollback switch must reproduce the PRE-M7 frozen block faithfully:
    # the confirmation line differs by auto_confirm, exactly as the original code did.
    provider_off, store, scope = _fresh(tmp_path, {"core_blocks_enabled": False})
    store.set_core_block("owner_rules", "Правило: не выдавать секреты.", scope=scope)
    block_off = provider_off.system_prompt_block()
    assert "Approval, correction, rejection and export are operator-only." in block_off
    provider_on, _, _ = _fresh(tmp_path, {"core_blocks_enabled": False, "auto_confirm": True})
    block_on = provider_on.system_prompt_block()
    assert "explicitly enabled auto_confirm." in block_on


def test_prefetch_dedups_core_and_not_other(tmp_path):
    provider, store, scope = _fresh(tmp_path)
    store.set_core_block("owner_rules", "Правило: не выдавать секреты. Правило: сначала проверить.", scope=scope)
    dup = [{"canonical_text": "Правило: не выдавать секреты. Правило: сначала проверить.", "score": 0.9}]
    other = [{"canonical_text": "Совсем другая память про факт.", "score": 0.9}]
    assert provider._dedup_core(dup) == []
    assert provider._dedup_core(other) == [other[0]]


def test_prefetch_dedup_disabled_matches_before(tmp_path):
    provider, store, scope = _fresh(tmp_path, {"core_blocks_enabled": False})
    store.set_core_block("owner_rules", "Правило: не выдавать секреты.", scope=scope)
    dup = [{"canonical_text": "Правило: не выдавать секреты.", "score": 0.9}]
    # Rollback = no dedup, so the core text is still prefetched (before behavior).
    assert provider._dedup_core(dup) == dup


def test_clear_core_block_removes_from_prompt(tmp_path):
    provider, store, scope = _fresh(tmp_path)
    store.set_core_block("owner_rules", "Правило A.", scope=scope)
    assert "Правило A." in provider.system_prompt_block()
    store.set_core_block("owner_rules", "", scope=scope)
    assert "Правило A." not in provider.system_prompt_block()
