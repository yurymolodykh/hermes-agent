"""Card-key selection by daily tokens (ЛЕТОВО-БАЛАНС 4/5).

The picker rule under test: among the least-loaded free keys, the key that
actually carried the fewest tokens in the last 24 h wins. When the ledger is
not attributing (no ``key_id`` journal yet — the honest live state until the
gateway restart), the pre-token busy-seconds rule applies byte for byte, so
the token criterion is only ever an improvement, never a new way to break the
choice.

The ledger path is exercised end to end against a synthetic ``state.db`` in
the isolated pool home — the same scan the picker pays in production.
"""

from __future__ import annotations

import json
import sqlite3
import time

import pytest

from agent import kanban_key_pool as kp
from agent import kanban_key_pool_usage as usage
from agent.kanban_key_pool_tokens import reset_token_cache

CARD_KEYS = [2, 3, 4, 5]


@pytest.fixture
def pool(tmp_path, monkeypatch):
    """A real pool: four card keys (2–5), one card per key, isolated files."""
    keys = [{"id": 1, "label": "background", "role": "background",
             "api_key": "KEY_BG_111"}]
    for kid in CARD_KEYS:
        keys.append({"id": kid, "label": f"account-{kid}", "role": "card",
                     "api_key": f"KEY_CARD_{kid}_222"})
    key_file = tmp_path / "kanban-keypool.json"
    key_file.write_text(json.dumps({
        "version": 1,
        "enabled": True,
        "base_url": "https://api.example.test/v1",
        "provider": "letovo",
        "background_key_id": 1,
        "max_cards_per_key": 1,
        "keys": keys,
    }), encoding="utf-8")
    monkeypatch.setenv(kp.ENV_KEYPOOL, str(key_file))
    monkeypatch.setenv(kp.ENV_KEYPOOL_STATE, str(tmp_path / "kanban-keypool.state.json"))
    monkeypatch.delenv(kp.ENV_MAX_CARDS_PER_KEY, raising=False)
    kp.reset_process_cache()
    reset_token_cache()
    monkeypatch.setattr(kp, "_pid_alive", lambda pid: True)
    return tmp_path


# ── the picker rule (pure) ─────────────────────────────────────────────────


def test_token_pick_prefers_the_lower_token_key():
    """The acceptance shape: two keys, one with big tokens, one with small —
    the less-burned key is chosen."""
    assert kp._pick_key([2, 3], {}, None, None,
                        {2: 100_000_000, 3: 10_000_000}) == 3


def test_token_mode_overrides_busy_seconds():
    """Busy time is blind to token intensity: a key that held a slot only
    10 s but burned 90M tokens must lose to a key idle 5000 s with 1M."""
    today = usage.usage_today()
    busy = {"2": {"busy_seconds": 10.0, "cards": 1, "window": today},
            "3": {"busy_seconds": 5000.0, "cards": 1, "window": today}}
    assert kp._pick_key([2, 3], {}, None, busy,
                        {2: 90_000_000, 3: 1_000_000}) == 3


def test_no_tokens_falls_back_to_busy_seconds():
    """Ledger absent (``tokens=None``): the pre-token rule, byte for byte."""
    today = usage.usage_today()
    busy = {"2": {"busy_seconds": 5000.0, "cards": 1, "window": today}}
    assert kp._pick_key([2, 3], {}, None, busy, None) == 3


def test_zero_tokens_fall_back_to_busy_seconds():
    """A live ledger where every card key shows 0 is not evidence — the
    busy-time rule still steers."""
    today = usage.usage_today()
    busy = {"2": {"busy_seconds": 5000.0, "cards": 1, "window": today}}
    assert kp._pick_key([2, 3], {}, None, busy, {2: 0, 3: 0}) == 3


def test_token_tie_keeps_round_robin():
    tok = {2: 5_000_000, 3: 5_000_000, 4: 5_000_000}
    assert kp._pick_key([2, 3, 4], {}, 2, None, tok) == 3
    assert kp._pick_key([2, 3, 4], {}, 4, None, tok) == 2  # wraps the ring


def test_tokens_never_take_an_occupied_slot():
    """Rule 1 (least loaded) stays first: the cheapest key stays untouched
    while its only slot is held — one card = one key is not negotiable."""
    occupied = {3: [{"task_id": "t_x"}]}
    assert kp._pick_key([2, 3], occupied, None, None, {2: 99_000_000, 3: 1}) == 2


# ── the wiring (reserve_for_card passes the ledger through) ───────────────


def test_reserve_hands_the_next_card_to_the_least_burned_key(pool, monkeypatch):
    loads = {2: 40_000_000, 3: 10_000_000, 4: 30_000_000, 5: 20_000_000}
    monkeypatch.setattr(usage, "card_token_loads", lambda cfg: dict(loads))
    first = kp.reserve_for_card("t_a", run_id=1, pid=1000)
    assert first.key_id == 3  # least burned (the busy/RR rule would say #2)
    kp.release_for_task("t_a", pid=999, defer_if_holder=False)
    loads[3] = 60_000_000  # the ledger now shows what card t_a burned on #3
    second = kp.reserve_for_card("t_b", run_id=2, pid=1001)
    assert second.key_id == 5  # next least burned, not the ring neighbour


# ── the ledger read for card keys ──────────────────────────────────────────


def _seed_ledger(home, rows):
    conn = sqlite3.connect(home / "state.db")
    conn.execute(
        "CREATE TABLE session_model_usage ("
        "session_id TEXT, billing_base_url TEXT, last_seen REAL, "
        "input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, "
        "cache_write_tokens INTEGER, reasoning_tokens INTEGER, key_id INTEGER)"
    )
    now = time.time()
    for kid, tokens in rows:
        conn.execute(
            "INSERT INTO session_model_usage VALUES (?,?,?,?,?,?,?,?,?)",
            (f"s{kid}", "https://api.example.test/v1", now,
             tokens, 0, 0, 0, 0, kid),
        )
    conn.commit()
    conn.close()


def test_card_token_loads_reads_the_ledger_for_card_keys(pool):
    """The scan answers for keys 2–5 (not only the background group) and
    ignores the background key's own rows."""
    _seed_ledger(pool, [(2, 111), (3, 222), (4, 333), (5, 444), (1, 999)])
    loads = usage.card_token_loads(kp.load_config())
    assert loads == {2: 111, 3: 222, 4: 333, 5: 444}


def test_card_token_loads_none_without_ledger(pool):
    """No journal, no key_id columns, no bindings to fall back to: the honest
    answer is None and the picker keeps the busy-time rule."""
    assert usage.card_token_loads(kp.load_config()) is None
