"""Token-based background balancing (ЛЕТОВО-БАЛАНС 3/5).

The live pool proved the old metric wrong: weights 1451..1553 (7% apart) hid a
1.78x token spread across the four background keys (24.12.2026). These tests
pin the replacement contract — the picker and the rebind gate read the daily
token journal when it answers, keep the exact pre-token behaviour when it
does not, and the acceptance simulation shows the live-shaped skew converging
to max/min ≤ 1.25 daily shares.

Separate module (not appended to ``test_kanban_key_pool_background.py``) so
the token journal fixtures — a real temp ``state.db`` — stay in one place.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from agent import kanban_key_pool as kp
from agent import kanban_key_pool_background as bg
from agent import kanban_key_pool_tokens as tok

BASE_URL = "https://llm.example.test/openai"

# The live 24.12.2026 shape from the card: near-equal weights, 1.78x tokens.
LIVE_TOKENS = {1: 173_836_729, 6: 155_176_512, 7: 136_546_126, 8: 243_221_793}
LIVE_WEIGHTS = {1: 1451, 6: 1501, 7: 1481, 8: 1553}
LIVE_SESSION_COUNTS = {1: 21, 6: 8, 7: 16, 8: 9}


@pytest.fixture()
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Temp key/state files + temp journal, caches cleared before and after."""
    saved = {k: os.environ.get(k) for k in (kp.ENV_KEYPOOL, kp.ENV_KEYPOOL_STATE)}
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_RUN_ID", raising=False)
    monkeypatch.delenv(kp.ENV_SESSION_ID, raising=False)
    kp.reset_process_cache()
    tok.reset_token_cache()
    yield tmp_path
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    kp.reset_process_cache()
    tok.reset_token_cache()


def write_pool(
    tmp_path: Path,
    *,
    background_ids=(1, 6, 7, 8),
    card_ids=(2, 3, 4, 5),
    extra: dict | None = None,
) -> Path:
    keys = [
        {"id": kid, "label": f"background-{kid}", "role": "background",
         "api_key": f"KEY_BG_{kid}"}
        for kid in (background_ids or ())
    ]
    keys += [
        {"id": kid, "label": f"card-{kid}", "role": "card",
         "api_key": f"KEY_CARD_{kid}"}
        for kid in card_ids
    ]
    payload = {
        "version": 1,
        "enabled": True,
        "base_url": BASE_URL,
        "provider": "letovo",
        "max_cards_per_key": 1,
        "keys": keys,
        "background_key_ids": list(background_ids),
    }
    payload.update(extra or {})
    path = tmp_path / "kanban-keypool.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.environ[kp.ENV_KEYPOOL] = str(path)
    os.environ[kp.ENV_KEYPOOL_STATE] = str(tmp_path / "kanban-keypool.state.json")
    kp.reset_process_cache()
    return path


def seed_usage(
    tmp_path: Path,
    rows: list[tuple[str, int | None, int]],
    *,
    with_key_id: bool = True,
    last_seen: float | None = None,
    base_url: str = BASE_URL,
) -> None:
    """Append usage rows to the temp journal (``tmp_path/state.db``).

    ``rows`` are ``(session_id, key_id_or_None, tokens)``; tokens land in
    ``input_tokens`` — the balancer sums the five token columns, the column
    choice is irrelevant to it.
    """
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    cols = (
        "session_id TEXT, billing_base_url TEXT, last_seen REAL, "
        "input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, "
        "cache_write_tokens INTEGER, reasoning_tokens INTEGER"
    )
    if with_key_id:
        cols += ", key_id INTEGER"
    conn.execute(f"CREATE TABLE IF NOT EXISTS session_model_usage ({cols})")
    stamp = time.time() if last_seen is None else last_seen
    for session_id, key_id, tokens in rows:
        if with_key_id:
            conn.execute(
                "INSERT INTO session_model_usage (session_id, billing_base_url, "
                "last_seen, input_tokens, output_tokens, cache_read_tokens, "
                "cache_write_tokens, reasoning_tokens, key_id) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (session_id, base_url, stamp, tokens, 0, 0, 0, 0, key_id),
            )
        else:
            conn.execute(
                "INSERT INTO session_model_usage (session_id, billing_base_url, "
                "last_seen, input_tokens, output_tokens, cache_read_tokens, "
                "cache_write_tokens, reasoning_tokens) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (session_id, base_url, stamp, tokens, 0, 0, 0, 0),
            )
    conn.commit()
    conn.close()


def write_bindings(tmp_path: Path, bindings: dict) -> None:
    (tmp_path / "kanban-keypool.state.json").write_text(
        json.dumps({"background_bindings": bindings}), encoding="utf-8"
    )


def read_bindings(tmp_path: Path) -> dict:
    path = tmp_path / "kanban-keypool.state.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("background_bindings", {})


# ── the journal reader ─────────────────────────────────────────────────────


class TestTokenLoad:
    def test_ledger_rows_sum_per_key(self, pool):
        write_pool(pool)
        seed_usage(pool, [
            ("s1", 1, 100), ("s2", 6, 200), ("s3", 7, 300), ("s4", 8, 400),
            ("s5", 0, 999), ("s6", None, 555),
        ])
        cfg = kp.load_config()
        load = tok.token_load(cfg, {})
        assert load is not None
        assert load.source == "ledger"
        assert load.key_tokens == {1: 100, 6: 200, 7: 300, 8: 400}
        assert load.session_tokens["s1"] == 100

    def test_rows_outside_window_or_route_are_ignored(self, pool):
        write_pool(pool)
        seed_usage(pool, [("fresh", 1, 100)])
        seed_usage(pool, [("stale", 1, 5000)], last_seen=time.time() - 48 * 3600)
        seed_usage(pool, [("other", 1, 7000)], base_url="https://elsewhere.test/v1")
        load = tok.token_load(kp.load_config(), {})
        assert load is not None
        assert load.key_tokens[1] == 100

    def test_falls_back_to_bindings_without_attribution(self, pool):
        # The live journal today: no key_id column at all (gateway not
        # restarted) — per-session sums mapped through the bindings.
        write_pool(pool)
        seed_usage(pool, [("s1", None, 100), ("s2", None, 200)], with_key_id=False)
        bindings = {
            "s1": {"key_id": 1, "weight": 1.0},
            "s2": {"key_id": 6, "weight": 1.0},
        }
        load = tok.token_load(kp.load_config(), bindings)
        assert load is not None
        assert load.source == "bindings"
        assert load.key_tokens == {1: 100, 6: 200, 7: 0, 8: 0}

    def test_empty_journal_returns_none(self, pool):
        write_pool(pool)
        assert tok.token_load(kp.load_config(), {}) is None
        seed_usage(pool, [])
        tok.reset_token_cache()
        assert tok.token_load(kp.load_config(), {}) is None

    def test_corrupt_store_degrades_to_none(self, pool):
        write_pool(pool)
        (pool / "state.db").write_bytes(b"not a database at all")
        assert tok.token_load(kp.load_config(), {}) is None

    def test_cached_answer_is_reused_until_reset(self, pool):
        write_pool(pool)
        seed_usage(pool, [("s1", 1, 100)])
        cfg = kp.load_config()
        first = tok.token_load(cfg, {})
        assert first is not None and first.key_tokens[1] == 100
        seed_usage(pool, [("s2", 1, 50)])
        cached = tok.token_load(cfg, {})
        assert cached is not None and cached.key_tokens[1] == 100  # TTL cache
        tok.reset_token_cache()
        refreshed = tok.token_load(cfg, {})
        assert refreshed is not None and refreshed.key_tokens[1] == 150


# ── the picker ─────────────────────────────────────────────────────────────


class TestTokenAwarePicking:
    def test_new_session_prefers_least_burned_key_over_least_weight(self, pool):
        # Weight says key 1 (only a zero-weight row on it); the journal says
        # key 1 is the most burned — the journal wins.
        write_pool(pool)
        write_bindings(pool, {"old": {"key_id": 1, "assigned_at": 1.0,
                                      "last_seen": 1.0, "weight": 0.0}})
        seed_usage(pool, [("old", 1, 500), ("x6", 6, 10), ("x7", 7, 20),
                          ("x8", 8, 30)])
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "fresh", now=time.time()) == 6

    def test_weight_mode_when_journal_silent(self, pool):
        # No journal at all → exactly the pre-token behaviour: least weight.
        write_pool(pool)
        write_bindings(pool, {
            "a": {"key_id": 1, "assigned_at": 1.0, "last_seen": 1.0, "weight": 5.0},
            "b": {"key_id": 6, "assigned_at": 1.0, "last_seen": 1.0, "weight": 3.0},
        })
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "fresh", now=time.time()) in (7, 8)


# ── the rebind gate ────────────────────────────────────────────────────────


class TestTokenAwareRebind:
    def _skewed(self, pool, *, last_seen: float, session_tokens=600):
        # Key 8 is hot (1000) and the session under test carries 600 of it —
        # moving it must shrink the spread, not relocate it whole.
        write_pool(pool)
        write_bindings(pool, {
            "hot": {"key_id": 8, "assigned_at": last_seen, "last_seen": last_seen,
                    "weight": 50.0},
            "a": {"key_id": 1, "assigned_at": last_seen, "last_seen": last_seen,
                  "weight": 10.0},
        })
        seed_usage(pool, [("hot", 8, session_tokens), ("rest", 8, 400),
                          ("a", 1, 100), ("x6", 6, 200), ("x7", 7, 300)])

    def test_moves_cache_cold_session_off_token_hot_key(self, pool):
        self._skewed(pool, last_seen=time.time() - 4000)
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "hot", now=time.time()) == 1
        assert read_bindings(pool)["hot"]["key_id"] == 1

    def test_no_move_when_cache_warm_despite_token_skew(self, pool):
        self._skewed(pool, last_seen=time.time())
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "hot", now=time.time()) == 8
        assert read_bindings(pool)["hot"]["key_id"] == 8

    def test_balanced_tokens_beat_weight_skew(self, pool):
        # The card's point: weights skewed >10% (the old gate would fire and
        # move "a" off key 1) while tokens are balanced — tokens win, no move.
        write_pool(pool)
        write_bindings(pool, {
            "a": {"key_id": 1, "assigned_at": 1.0, "last_seen": time.time() - 4000,
                  "weight": 1000.0},
            "b": {"key_id": 6, "assigned_at": 1.0, "last_seen": time.time() - 4000,
                  "weight": 100.0},
            "c": {"key_id": 7, "assigned_at": 1.0, "last_seen": time.time() - 4000,
                  "weight": 100.0},
            "d": {"key_id": 8, "assigned_at": 1.0, "last_seen": time.time() - 4000,
                  "weight": 100.0},
        })
        seed_usage(pool, [("a", 1, 1000), ("b", 6, 1050), ("c", 7, 1020),
                          ("d", 8, 1030)])
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "a", now=time.time()) == 1

    def test_zero_token_session_is_not_moved(self, pool):
        # No measured tokens for the session → its hop cannot improve the
        # token spread; moving it would only pay the cache price.
        self._skewed(pool, last_seen=time.time() - 4000, session_tokens=0)
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "hot", now=time.time()) == 8

    def test_move_only_when_it_reduces_spread(self, pool):
        # One heavy session, three empty keys: hopping moves the whole load
        # and the spread is identical — churn, not balancing.
        write_pool(pool)
        write_bindings(pool, {
            "hot": {"key_id": 8, "assigned_at": 1.0,
                    "last_seen": time.time() - 4000, "weight": 50.0},
        })
        seed_usage(pool, [("hot", 8, 1000)])
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "hot", now=time.time()) == 8


# ── acceptance: the live-shaped skew converges ─────────────────────────────


def _seed_live_shape(tmp_path: Path) -> tuple[dict, list]:
    """Bindings + ledger rows reproducing the live 24.12.2026 population."""
    bindings: dict = {}
    rows: list = []
    now = time.time()
    for kid, total in LIVE_TOKENS.items():
        n = LIVE_SESSION_COUNTS[kid]
        per, rem = divmod(total, n)
        wper, wrem = divmod(LIVE_WEIGHTS[kid], n)
        for i in range(n):
            sid = f"s-{kid}-{i}"
            bindings[sid] = {
                "key_id": kid,
                "assigned_at": now - 100000,
                "last_seen": now - 4000,
                "weight": float(wper + (1 if i < wrem else 0)),
            }
            rows.append((sid, kid, per + (1 if i < rem else 0)))
    return bindings, rows


def _run_waves(pool: Path, cfg, waves: int, demand: int) -> dict[int, int]:
    """Simulate ``waves`` hours of traffic over the seeded population.

    Each wave: every known session resolves once (cache-cold — the hour gap
    passes the idle gate), then one new session arrives and burns ``demand``
    tokens on whichever key it lands on. A rebind re-stamps the session's
    ledger rows to the new key, exactly as the live attribution does.
    """
    db = pool / "state.db"

    def restamp(session_id: str, key_id: int) -> None:
        conn = sqlite3.connect(db)
        conn.execute(
            "UPDATE session_model_usage SET key_id=? WHERE session_id=?",
            (key_id, session_id),
        )
        conn.commit()
        conn.close()

    def burn(session_id: str, key_id: int, tokens: int) -> None:
        conn = sqlite3.connect(db)
        conn.execute(
            "INSERT INTO session_model_usage (session_id, billing_base_url, "
            "last_seen, input_tokens, output_tokens, cache_read_tokens, "
            "cache_write_tokens, reasoning_tokens, key_id) VALUES (?,?,?,?,?,?,?,?,?)",
            (session_id, BASE_URL, time.time(), tokens, 0, 0, 0, 0, key_id),
        )
        conn.commit()
        conn.close()

    epoch = time.time()
    sessions = sorted(read_bindings(pool))
    for wave in range(waves):
        epoch += 3600
        for sid in list(sessions):
            got = bg.binding_for_session(cfg, sid, now=epoch)
            tok.reset_token_cache()
            restamp(sid, got)
        sid = f"new-{wave}"
        got = bg.binding_for_session(cfg, sid, now=epoch)
        burn(sid, got, demand)
        sessions.append(sid)
        tok.reset_token_cache()
    conn = sqlite3.connect(db)
    final = {int(k): int(v) for k, v in conn.execute(
        "SELECT key_id, SUM(input_tokens) FROM session_model_usage "
        "WHERE key_id IS NOT NULL GROUP BY key_id"
    ).fetchall()}
    conn.close()
    return final


class TestAcceptanceSimulation:
    def test_live_shaped_skew_converges_to_max_min_1_25(self, pool):
        write_pool(pool)
        bindings, rows = _seed_live_shape(pool)
        seed_usage(pool, rows)
        write_bindings(pool, bindings)
        before = max(LIVE_TOKENS.values()) / min(LIVE_TOKENS.values())
        assert before > 1.75  # the live shape the card describes

        final = _run_waves(pool, kp.load_config(), waves=40, demand=20_000_000)
        shares = {kid: final[kid] / sum(final.values()) for kid in final}
        ratio = max(final.values()) / min(final.values())
        assert ratio <= 1.25, f"shares {shares} ratio {ratio:.3f}"
        # The rebinder did the work, not only the fresh-session picker:
        # some seeded session changed key.
        moved = [sid for sid, entry in read_bindings(pool).items()
                 if not sid.startswith("new-")
                 and entry["key_id"] != int(sid.split("-")[1])]
        assert moved, "expected at least one token-driven rebind"

    def test_weight_mode_leaves_the_live_shaped_skew(self, pool, monkeypatch):
        # Contrast: with the journal silenced (pre-token behaviour) the same
        # traffic keeps the spread above the owner's threshold — proof the
        # fix is the token metric, not the simulation.
        write_pool(pool)
        bindings, rows = _seed_live_shape(pool)
        seed_usage(pool, rows)
        write_bindings(pool, bindings)
        monkeypatch.setattr(bg, "_token_loads", lambda cfg, bindings: None)
        final = _run_waves(pool, kp.load_config(), waves=40, demand=20_000_000)
        assert max(final.values()) / min(final.values()) > 1.25


class TestEnvRefreshDoesNotStompPoolKey:
    """ЛЕТОВО-БАЛАНС 6/7/8 (t_a7626c3a): the per-turn `.env` credential refresh
    runs at every conversation turn and adopted the shared env key — which IS
    pool key #1 — on a background session bound to key 6/7/8, so the ledger
    showed key_id=1 for sessions whose background binding was 7. The pool key
    is a rotation source, like the credential pool: the refresh must leave it
    alone when the env key differs."""

    def _make_agent(self, api_key: str):
        from unittest.mock import MagicMock

        from run_agent import AIAgent

        agent = object.__new__(AIAgent)
        agent.provider = "custom"
        agent.requested_provider = "letovo"
        agent.api_mode = "chat_completions"
        agent.base_url = BASE_URL
        agent.api_key = api_key
        agent._client_kwargs = {"base_url": BASE_URL, "api_key": api_key}
        agent._fallback_activated = False
        agent._replace_primary_openai_client = MagicMock(return_value=True)
        agent._reapply_route_client_config = MagicMock()
        return agent

    def test_background_pool_key_survives_env_refresh(self, pool):
        write_pool(pool)
        agent = self._make_agent("KEY_BG_7")
        # .env resolves to the shared env key, which is pool key #1.
        agent._resolve_env_credentials = lambda: ("KEY_BG_1", BASE_URL, BASE_URL)

        assert agent._try_refresh_env_client_credentials() is False
        assert agent.api_key == "KEY_BG_7"
        assert agent._client_kwargs["api_key"] == "KEY_BG_7"
        agent._replace_primary_openai_client.assert_not_called()

    def test_env_edit_on_non_pool_key_is_still_adopted(self, pool):
        write_pool(pool)
        agent = self._make_agent("sk-not-a-pool-key")
        agent._resolve_env_credentials = lambda: ("sk-fresh", BASE_URL, BASE_URL)

        assert agent._try_refresh_env_client_credentials() is True
        assert agent.api_key == "sk-fresh"
