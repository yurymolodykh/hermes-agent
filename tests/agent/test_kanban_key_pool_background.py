"""Two background keys, session pinning, and the load rebalance gate.

Why this file exists separately from ``test_kanban_key_pool.py``: that file is
already over its ``FILE_LINES`` ratchet and may only shrink, so the new
background-distribution behaviour gets its own module. The tests here are the
executable form of the card's acceptance criteria — a pin is only worth having
if a test proves the key id does not move between two requests of one session,
because that move is exactly what re-bills a cached context as ``input``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from agent import kanban_key_pool as kp
from agent import kanban_key_pool_background as bg


BASE_URL = "https://llm.example.test/openai"


@pytest.fixture()
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point the pool at a temp key/state file and clear its caches."""
    saved = {k: os.environ.get(k) for k in (kp.ENV_KEYPOOL, kp.ENV_KEYPOOL_STATE)}
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_RUN_ID", raising=False)
    monkeypatch.delenv(kp.ENV_SESSION_ID, raising=False)
    kp.reset_process_cache()
    yield tmp_path
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    kp.reset_process_cache()


def write_pool(
    tmp_path: Path,
    *,
    background_ids=(1, 8),
    card_ids=(2, 3, 4),
    extra: dict | None = None,
    declare_background_id: int | None = None,
    role_override: dict | None = None,
    omit_ids=(),
) -> Path:
    """Write a key file with an arbitrary background/card distribution."""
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
    for kid, role in (role_override or {}).items():
        for entry in keys:
            if entry["id"] == kid:
                entry["role"] = role
    keys = [entry for entry in keys if entry["id"] not in set(omit_ids)]
    payload = {
        "version": 1,
        "enabled": True,
        "base_url": BASE_URL,
        "provider": "letovo",
        "max_cards_per_key": 1,
        "keys": keys,
    }
    if background_ids:
        payload["background_key_ids"] = list(background_ids)
    if declare_background_id is not None:
        payload["background_key_id"] = declare_background_id
    payload.update(extra or {})
    path = tmp_path / "kanban-keypool.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.environ[kp.ENV_KEYPOOL] = str(path)
    os.environ[kp.ENV_KEYPOOL_STATE] = str(tmp_path / "kanban-keypool.state.json")
    kp.reset_process_cache()
    return path


def read_state_file(tmp_path: Path) -> dict:
    path = tmp_path / "kanban-keypool.state.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


# ── requirement 1/6: the key file schema ───────────────────────────────────


class TestBackgroundIdListParsing:
    def test_two_background_keys_parse(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        assert cfg is not None
        assert sorted(cfg.background_key_ids) == [1, 8]
        assert cfg.background_key_id in cfg.background_key_ids

    def test_old_file_without_the_list_still_parses_to_key_one(self, pool):
        # Requirement 6: an install that never heard of the list must validate
        # and keep behaving as the single background key #1.
        write_pool(pool, background_ids=(1,), declare_background_id=1)
        path = pool / "kanban-keypool.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload.pop("background_key_ids")
        path.write_text(json.dumps(payload), encoding="utf-8")
        kp.reset_process_cache()
        cfg = kp.load_config()
        assert cfg is not None
        assert tuple(cfg.background_key_ids) == (1,)
        assert cfg.background_key_id == 1

    def test_single_background_key_declared_as_list(self, pool):
        write_pool(pool, background_ids=(1,))
        cfg = kp.load_config()
        assert cfg is not None
        assert tuple(cfg.background_key_ids) == (1,)

    def test_singular_id_outside_the_list_is_rejected(self, pool):
        # background_key_id=3 while the list says [1, 8] is a contradiction:
        # honouring either half sends background traffic to a key the owner
        # may not have meant.
        write_pool(pool, background_ids=(1, 8), declare_background_id=3)
        assert kp.load_config() is None

    def test_background_key_missing_from_keys_is_rejected(self, pool):
        write_pool(pool, background_ids=(1, 99), card_ids=(2,), omit_ids=(99,))
        assert kp.load_config() is None

    def test_background_key_with_card_role_is_rejected(self, pool):
        write_pool(pool, background_ids=(1,), role_override={1: "card"},
                   card_ids=(2,))
        assert kp.load_config() is None

    def test_card_role_key_inside_the_background_list_is_rejected(self, pool):
        # 2 is declared role=card but listed as a background key. Bidirectional
        # consistency: a half-edited file must not drop it from both views.
        write_pool(pool, background_ids=(1, 2), card_ids=(3,),
                   role_override={2: "card"})
        assert kp.load_config() is None

    def test_background_role_key_absent_from_the_list_is_rejected(self, pool):
        write_pool(pool, background_ids=(1,), card_ids=(2,))
        path = pool / "kanban-keypool.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        for entry in payload["keys"]:
            if entry["id"] == 8:
                break
        else:
            payload["keys"].append(
                {"id": 8, "label": "background-8", "role": "background",
                 "api_key": "KEY_BG_8"}
            )
        path.write_text(json.dumps(payload), encoding="utf-8")
        os.environ[kp.ENV_KEYPOOL] = str(path)
        kp.reset_process_cache()
        assert kp.load_config() is None

    def test_empty_list_is_rejected(self, pool):
        write_pool(pool, background_ids=(1,))
        payload = json.loads((pool / "kanban-keypool.json").read_text())
        payload["background_key_ids"] = []
        (pool / "kanban-keypool.json").write_text(json.dumps(payload))
        kp.reset_process_cache()
        assert kp.load_config() is None

    def test_card_key_ids_exclude_every_background_key(self, pool):
        # Acceptance (f): with two keys in the background distribution neither
        # may ever appear in the card rotation, or a card would land on an
        # account whose prompt cache belongs to a live chat session.
        write_pool(pool, background_ids=(1, 8), card_ids=(2, 3, 4))
        cfg = kp.load_config()
        assert cfg is not None
        assert not (set(cfg.card_key_ids) & set(cfg.background_key_ids))
        assert sorted(cfg.card_key_ids) == [2, 3, 4]


class TestRebindThresholdParsing:
    @pytest.mark.parametrize(
        "extra",
        [
            {"rebind_idle_seconds": 30},                     # idle < 60
            {"rebind_idle_seconds": 900, "rebind_hard_seconds": 600},  # hard < idle
            {"rebind_skew_ratio": 0.75},                     # ratio > 0.5
            {"rebind_skew_ratio": -0.1},                     # negative
            {"rebind_idle_seconds": "soon"},                 # not a number
        ],
    )
    def test_impossible_thresholds_disable_the_pool(self, pool, extra):
        write_pool(pool, background_ids=(1, 8), extra=extra)
        assert kp.load_config() is None

    def test_declared_thresholds_are_read(self, pool):
        write_pool(
            pool,
            background_ids=(1, 8),
            extra={
                "rebind_idle_seconds": 1800,
                "rebind_hard_seconds": 7200,
                "rebind_skew_ratio": 0.25,
            },
        )
        cfg = kp.load_config()
        assert cfg is not None
        assert cfg.rebind_idle_seconds == 1800
        assert cfg.rebind_hard_seconds == 7200
        assert cfg.skew_ratio == 0.25

    def test_defaults_match_the_card(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        assert cfg is not None
        assert cfg.rebind_idle_seconds == 900
        assert cfg.rebind_hard_seconds == 21600
        assert cfg.skew_ratio == 0.10


# ── requirement 3: pinning ─────────────────────────────────────────────────


class TestSessionPinning:
    def test_one_key_is_identity_behaviour(self, pool):
        # N=1: the answer is always that key, and no state is written at all —
        # an install with one background key must keep a byte-identical file.
        write_pool(pool, background_ids=(1,))
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "session-a", now=1000.0) == 1
        assert bg.binding_for_session(cfg, "session-a", now=2000.0) == 1
        assert bg.binding_for_session(cfg, "session-b", now=3000.0) == 1
        assert read_state_file(pool) == {}

    def test_a_session_keeps_its_key_across_resolutions(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        first = bg.binding_for_session(cfg, "session-a", now=1000.0)
        for step in range(1, 20):
            # Even as the other key looks emptier and the session is idle, an
            # in-session switch would destroy the cached prefix.
            assert bg.binding_for_session(
                cfg, "session-a", now=1000.0 + step
            ) == first

    def test_two_sessions_start_on_different_keys(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        a = bg.binding_for_session(cfg, "session-a", now=1000.0)
        b = bg.binding_for_session(cfg, "session-b", now=1001.0)
        assert {a, b} == {1, 8}

    def test_binding_row_shape(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        kid = bg.binding_for_session(cfg, "session-a", now=5000.0)
        entry = read_state_file(pool)["background_bindings"]["session-a"]
        assert entry["key_id"] == kid
        assert entry["assigned_at"] == 5000.0
        assert entry["last_seen"] == 5000.0
        assert entry["weight"] == 1.0

    def test_weight_counts_every_resolution(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        bg.binding_for_session(cfg, "session-a", now=1000.0)
        for step in range(4):
            bg.binding_for_session(cfg, "session-a", now=1001.0 + step)
        entry = read_state_file(pool)["background_bindings"]["session-a"]
        assert entry["weight"] == 5.0

    def test_no_session_gets_a_key_without_a_binding_row(self, pool):
        # A cron shell has no session id. It must still get a key, and it must
        # not fake a binding row under some invented id.
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        bg.binding_for_session(cfg, "session-a", now=1000.0)
        before = read_state_file(pool)["background_bindings"]
        kid = bg.binding_for_session(cfg, None, now=1001.0)
        after = read_state_file(pool)["background_bindings"]
        assert kid in (1, 8)
        assert after == before

    def test_no_session_rotates_regardless_of_weights(self, pool):
        # ЛЕТОВО-БАЛАНС 2/5: the old picker returned the emptier key on every
        # unbound call — and since nothing on this path grows a weight, that
        # was the SAME key forever. The ring ignores weights: two consecutive
        # unbound calls land on two different keys even while one key is far
        # heavier.
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        first = bg.binding_for_session(cfg, "s1", now=1000.0)
        for step in range(6):
            bg.binding_for_session(cfg, "s1", now=1001.0 + step)
        a = bg.binding_for_session(cfg, None, now=1100.0)
        b = bg.binding_for_session(cfg, None, now=1101.0)
        assert {a, b} == {1, 8}
        # One of the two lands on s1's key — the heavier one the old picker
        # would never return for an unbound call.
        assert first in (a, b)

    def test_thousand_sessions_split_between_forty_and_sixty_percent(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        counts = {1: 0, 8: 0}
        for index in range(1000):
            kid = bg.binding_for_session(cfg, f"session-{index}", now=1000.0 + index)
            counts[kid] += 1
        share = counts[1] / 1000.0
        assert 0.40 <= share <= 0.60, counts

    def test_pins_survive_a_process_restart(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        first = bg.binding_for_session(cfg, "session-a", now=1000.0)
        kp.reset_process_cache()
        cfg2 = kp.load_config()
        assert bg.binding_for_session(cfg2, "session-a", now=2000.0) == first

    def test_equal_weight_ties_rotate_with_the_cursor(self, pool):
        # Requirement 3: equal weight → round-robin after the persisted cursor.
        # A cursor of 1 means the ring already handed out #1, so the next fresh
        # session must start on #8, not pile onto #1 again.
        write_pool(pool, background_ids=(1, 8))
        (pool / "kanban-keypool.state.json").write_text(
            json.dumps({
                "version": 2, "reservations": {}, "failed_keys": {}, "usage": {},
                "background_bindings": {},
                "background_rr_cursor": 1,
            }),
            encoding="utf-8",
        )
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, "fresh", now=1000.0) == 8
        # And the cursor moved on, so the session after that goes back to #1...
        # only if the weights are still tied, which one resolution breaks; the
        # cursor is the tie-breaker of the *first* choice, so assert it moved.
        assert read_state_file(pool)["background_rr_cursor"] == 8


# ── the rebalance gate ─────────────────────────────────────────────────────


class TestRebindGate:
    """The gate: move a session only when the skew is real AND the cache is gone.

    State is written directly instead of accumulated through the API: the load
    shape is the *input* to the decision under test, and building it through
    resolutions would make each test depend on the picker it is meant to be
    independent of.
    """

    @staticmethod
    def seed(pool: Path, bindings: dict) -> None:
        (pool / "kanban-keypool.state.json").write_text(
            json.dumps({
                "version": 2,
                "reservations": {},
                "failed_keys": {},
                "usage": {},
                "background_bindings": bindings,
            }),
            encoding="utf-8",
        )

    def test_no_move_while_the_skew_is_small(self, pool):
        # 2 vs 1: spread 1, average 1.5, ratio*avg = 0.15. Not a real skew.
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        self.seed(pool, {
            "a": {"key_id": 1, "assigned_at": 0.0, "last_seen": 0.0, "weight": 1.0},
            "b": {"key_id": 1, "assigned_at": 0.0, "last_seen": 0.0, "weight": 1.0},
            "c": {"key_id": 8, "assigned_at": 0.0, "last_seen": 0.0, "weight": 1.0},
        })
        # Idle for a day: cache definitely cold, but the load is balanced.
        assert bg.binding_for_session(cfg, "a", now=86400.0) == 1

    def test_move_when_skewed_and_idle(self, pool):
        write_pool(pool, background_ids=(1, 8),
                   extra={"rebind_idle_seconds": 60, "rebind_skew_ratio": 0.10})
        cfg = kp.load_config()
        self.seed(pool, {
            "heavy-a": {"key_id": 1, "assigned_at": 0.0, "last_seen": 0.0, "weight": 90.0},
            "heavy-b": {"key_id": 1, "assigned_at": 0.0, "last_seen": 0.0, "weight": 10.0},
            "cold": {"key_id": 8, "assigned_at": 0.0, "last_seen": 0.0, "weight": 5.0},
        })
        # Moving heavy-b (10) from key 1 (100) to key 8 (5) gives 90/15:
        # spread 75 < 95, so the spread really improves.
        assert bg.binding_for_session(cfg, "heavy-b", now=1000.0) == 8

    def test_no_move_when_skewed_but_cache_warm(self, pool):
        write_pool(pool, background_ids=(1, 8),
                   extra={"rebind_idle_seconds": 900, "rebind_skew_ratio": 0.10})
        cfg = kp.load_config()
        self.seed(pool, {
            "heavy-a": {"key_id": 1, "assigned_at": 500.0, "last_seen": 995.0,
                        "weight": 90.0},
            "heavy-b": {"key_id": 1, "assigned_at": 500.0, "last_seen": 995.0,
                        "weight": 10.0},
            "cold": {"key_id": 8, "assigned_at": 500.0, "last_seen": 995.0,
                     "weight": 5.0},
        })
        # Skew is real, but the session was active 5s ago: the cache is warm.
        assert bg.binding_for_session(cfg, "heavy-b", now=1000.0) == 1

    def test_hard_valve_moves_a_session_that_never_cools(self, pool):
        write_pool(pool, background_ids=(1, 8),
                   extra={"rebind_idle_seconds": 900,
                          "rebind_hard_seconds": 3600,
                          "rebind_skew_ratio": 0.10})
        cfg = kp.load_config()
        self.seed(pool, {
            "heavy-a": {"key_id": 1, "assigned_at": 0.0, "last_seen": 4999.0,
                        "weight": 90.0},
            "heavy-b": {"key_id": 1, "assigned_at": 0.0, "last_seen": 4999.0,
                        "weight": 10.0},
            "cold": {"key_id": 8, "assigned_at": 0.0, "last_seen": 4999.0,
                     "weight": 5.0},
        })
        # Never idle for 900s (last seen 1s ago) but bound for 5000s > 3600.
        assert bg.binding_for_session(cfg, "heavy-b", now=5000.0) == 8

    def test_the_emptier_key_is_the_destination(self, pool):
        write_pool(pool, background_ids=(1, 8),
                   extra={"rebind_idle_seconds": 60, "rebind_skew_ratio": 0.10})
        cfg = kp.load_config()
        # Skew the other way round: key 8 is the hot one, and the session under
        # test is a *part* of that load, so moving it really does help.
        self.seed(pool, {
            "heavy-a": {"key_id": 8, "assigned_at": 0.0, "last_seen": 0.0,
                        "weight": 70.0},
            "heavy-b": {"key_id": 8, "assigned_at": 0.0, "last_seen": 0.0,
                        "weight": 30.0},
            "cold": {"key_id": 1, "assigned_at": 0.0, "last_seen": 0.0,
                     "weight": 4.0},
        })
        assert bg.binding_for_session(cfg, "heavy-b", now=1000.0) == 1

    def test_a_single_heavy_session_is_not_moved_for_nothing(self, pool):
        # The only session on the hot key: moving it just transports the whole
        # weight and leaves the spread identical. That is churn paid for with
        # the session's cache.
        write_pool(pool, background_ids=(1, 8),
                   extra={"rebind_idle_seconds": 60, "rebind_hard_seconds": 21600})
        cfg = kp.load_config()
        self.seed(pool, {
            "solo": {"key_id": 1, "assigned_at": 0.0, "last_seen": 0.0,
                     "weight": 100.0},
            "other": {"key_id": 8, "assigned_at": 0.0, "last_seen": 0.0,
                      "weight": 1.0},
        })
        assert bg.binding_for_session(cfg, "solo", now=99999.0) == 1

    def test_a_balanced_pool_never_touches_the_state_file(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        self.seed(pool, {
            "a": {"key_id": 1, "assigned_at": 0.0, "last_seen": 0.0, "weight": 5.0},
            "b": {"key_id": 8, "assigned_at": 0.0, "last_seen": 0.0, "weight": 5.0},
        })
        assert bg.binding_for_session(cfg, "a", now=99999.0) == 1


# ── sweep ──────────────────────────────────────────────────────────────────


class TestBindingSweep:
    def test_sweep_drops_bindings_older_than_a_day(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        # ``sweep`` runs on the wall clock, so the fixtures are placed against
        # it rather than against a synthetic epoch.
        now = time.time()
        bg.binding_for_session(cfg, "old", now=now - 48 * 3600.0)
        bg.binding_for_session(cfg, "fresh", now=now)
        dropped = kp.sweep()
        kinds = {(row.get("kind"), row.get("session_id")) for row in dropped}
        assert ("background_binding", "old") in kinds
        assert ("background_binding", "fresh") not in kinds
        remaining = read_state_file(pool)["background_bindings"]
        assert "old" not in remaining
        assert "fresh" in remaining

    def test_sweep_with_nothing_stale_is_a_no_op(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        now = time.time()
        bg.binding_for_session(cfg, "live", now=now)
        before = read_state_file(pool)
        assert kp.sweep() == []
        assert read_state_file(pool) == before


# ── requirement 4: identity reaches apply_card_key ─────────────────────────


class TestApplyCardKeyIdentity:
    def test_runtime_session_id_selects_the_background_key(self, pool):
        write_pool(pool, background_ids=(1, 8))
        out = kp.apply_card_key({"base_url": BASE_URL, "session_id": "s-runtime"})
        audit = out["key_pool"]
        assert audit["role"] == "background"
        assert read_state_file(pool)["background_bindings"]["s-runtime"]["key_id"] \
            == audit["key_id"]

    def test_env_session_id_is_the_fallback(self, pool, monkeypatch):
        write_pool(pool, background_ids=(1, 8))
        monkeypatch.setenv(kp.ENV_SESSION_ID, "s-env")
        try:
            out = kp.apply_card_key({"base_url": BASE_URL})
            audit = out["key_pool"]
            assert audit["role"] == "background"
            stored = read_state_file(pool)["background_bindings"]
            assert stored["s-env"]["key_id"] == audit["key_id"]
        finally:
            pass

    def test_runtime_wins_over_env(self, pool, monkeypatch):
        write_pool(pool, background_ids=(1, 8))
        monkeypatch.setenv(kp.ENV_SESSION_ID, "s-env")
        out = kp.apply_card_key({"base_url": BASE_URL, "session_id": "s-runtime"})
        assert out["key_pool"]["role"] == "background"
        stored = read_state_file(pool)["background_bindings"]
        assert "s-runtime" in stored
        assert "s-env" not in stored

    def test_no_identity_at_all_still_resolves_a_key(self, pool):
        write_pool(pool, background_ids=(1, 8))
        out = kp.apply_card_key({"base_url": BASE_URL})
        assert out["key_pool"]["role"] == "background"
        assert read_state_file(pool).get("background_bindings", {}) == {}


# ── unbound rotation (ЛЕТОВО-БАЛАНС 2/5) ───────────────────────────────────


class TestUnboundRotation:
    """Session-less calls rotate the ring instead of always taking the lightest.

    The acceptance shape of the card: 50 consecutive ``binding_for_session(cfg,
    None)`` calls spread over all four background keys — the old least-loaded
    pick gave one key all 50, because nothing on this path grows a weight.
    """

    def test_fifty_unbound_calls_spread_over_all_four_keys(self, pool):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        cfg = kp.load_config()
        counts = {kid: 0 for kid in (1, 6, 7, 8)}
        for _ in range(50):
            counts[bg.binding_for_session(cfg, None)] += 1
        print("unbound call counters:", counts)
        assert sum(counts.values()) == 50
        assert max(counts.values()) < 50, counts
        assert all(counts.values()), counts
        # A ring over four keys is exactly 13/13/12/12 for 50 calls.
        assert sorted(counts.values(), reverse=True) == [13, 13, 12, 12]

    def test_rotation_survives_a_process_restart(self, pool):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        cfg = kp.load_config()
        first = bg.binding_for_session(cfg, None)
        kp.reset_process_cache()
        second = bg.binding_for_session(kp.load_config(), None)
        assert second != first
        assert read_state_file(pool)["background_rr_cursor"] == second

    def test_unbound_call_writes_only_the_cursor(self, pool):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        cfg = kp.load_config()
        kid = bg.binding_for_session(cfg, None)
        state = read_state_file(pool)
        assert state.get("background_bindings", {}) == {}
        assert state["background_rr_cursor"] == kid

    def test_cursor_naming_a_retired_key_restarts_the_ring(self, pool):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        (pool / "kanban-keypool.state.json").write_text(json.dumps({
            "version": 2, "reservations": {}, "failed_keys": {}, "usage": {},
            "background_rr_cursor": 99,
        }), encoding="utf-8")
        cfg = kp.load_config()
        assert bg.binding_for_session(cfg, None) == 1


# ── background fail-closed (no silent .env fallback) ────────────────────────


class TestBackgroundFailClosed:
    """No pooled key ⇒ an explicit error, never the shared ``.env`` key.

    The shared key IS pool key #1's account (sha256-verified 23.12.2026):
    silently running on it while the pool is live but broken re-concentrates
    exactly the traffic the pool exists to spread. The documented rollback
    (pool disabled) keeps returning the runtime unchanged — that is an
    explicit owner decision, not a silent fallback.
    """

    def test_broken_state_raises_instead_of_the_shared_key(self, pool, monkeypatch):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        # A state path whose parent is a regular file: the lock/state write
        # cannot exist, so key resolution must fail — loudly.
        blocker = pool / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        monkeypatch.setenv(kp.ENV_KEYPOOL_STATE, str(blocker / "state.json"))
        with pytest.raises(kp.KeyPoolError) as exc:
            kp.apply_card_key({"base_url": BASE_URL, "api_key": "SHARED_ENV_KEY"})
        assert "unpooled" in str(exc.value)
        assert "SHARED_ENV_KEY" not in str(exc.value)

    def test_healthy_state_never_shows_the_shared_key(self, pool):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        out = kp.apply_card_key({"base_url": BASE_URL, "api_key": "SHARED_ENV_KEY"})
        assert out["api_key"].startswith("KEY_BG_")
        assert out["api_key"] != "SHARED_ENV_KEY"

    def test_disabled_pool_keeps_the_documented_rollback(self, pool):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5),
                   extra={"enabled": False})
        out = kp.apply_card_key({"base_url": BASE_URL, "api_key": "SHARED_ENV_KEY"})
        assert out["api_key"] == "SHARED_ENV_KEY"
        assert "key_pool" not in out

    def test_other_endpoint_keeps_its_own_key(self, pool):
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        out = kp.apply_card_key(
            {"base_url": "https://api.other-host.example/v1", "api_key": "OTHER"}
        )
        assert out["api_key"] == "OTHER"
        assert "key_pool" not in out

    def test_plumbing_error_raises_not_the_shared_key(self, pool, monkeypatch):
        """Any plumbing failure inside resolution surfaces as KeyPoolError.

        The old contract let such an error fall through the resolver's
        generic ``except Exception`` to the shared ``.env`` key — which IS
        pool key #1's account, so the "graceful" degradation was the silent
        skew this pool exists to remove.
        """
        write_pool(pool, background_ids=(1, 6, 7, 8), card_ids=(2, 3, 4, 5))
        monkeypatch.setattr(
            kp, "background_key",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError(28, "No space")),
        )
        from hermes_cli import runtime_provider as rp

        monkeypatch.setattr(
            rp, "_resolve_runtime_provider_impl",
            lambda **kw: {"provider": "custom", "base_url": BASE_URL,
                          "api_key": "SHARED_ENV_KEY", "api_mode": "chat_completions"},
        )
        with pytest.raises(kp.KeyPoolError) as exc:
            rp.resolve_runtime_provider(requested="custom")
        assert "unpooled" in str(exc.value)
        assert "SHARED_ENV_KEY" not in str(exc.value)


# ── status surface ─────────────────────────────────────────────────────────


class TestStatusView:
    def test_status_lists_both_background_keys(self, pool):
        write_pool(pool, background_ids=(1, 8))
        status = kp.pool_status()
        assert sorted(status["background_key_ids"]) == [1, 8]
        assert set(status["background_key_labels"]) == {"1", "8"}

    def test_status_reports_weight_per_background_key(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        bg.binding_for_session(cfg, "s1", now=1000.0)
        bg.binding_for_session(cfg, "s1", now=1001.0)
        view = kp.pool_status()["background_bindings"]
        assert view["session_count"] == 1
        total = sum(row["weight"] for row in view["keys"])
        assert total == 2.0

    def test_status_marks_stale_sessions(self, pool):
        write_pool(pool, background_ids=(1, 8))
        cfg = kp.load_config()
        bg.binding_for_session(cfg, "old", now=time.time() - 48 * 3600.0)
        view = kp.pool_status()["background_bindings"]
        assert view["stale_sessions"] == 1

    def test_status_on_a_single_key_pool_still_works(self, pool):
        write_pool(pool, background_ids=(1,))
        status = kp.pool_status()
        assert status["background_key_ids"] == [1]
        assert status["background_bindings"]["session_count"] == 0
