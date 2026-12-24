"""One shared queue, one key handed out at spawn time.

The owner's model (02.12.2026): a card owns no provider in advance. When a
vacancy opens the dispatcher takes the next ready card and gives it a key —
Letovo (day 1 / night 6 via the pool) or KTS (3, round the clock, ON TOP of
Letovo). This file fixes the three properties the card body names as
acceptance, each by a machine probe rather than by prose:

* a third/fourth KTS card is refused while Letovo still has a free slot, and
  a card with a provider PIN never gets moved onto the queue's provider;
* the hand-out belongs to the RUN — it is written on the claim and cleared
  when the run ends, so a finished card frees its slot;
* for a card assigned to KTS the Letovo key-pool gate does not apply at all
  (the pool's ceiling bounds only the provider the pool actually owns), and
  with no ``provider_order``/``provider_slots`` config the dispatcher behaves
  exactly as before (the single global key-pool gate).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_provider_slots as kbslots


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    hermes = tmp_path / ".hermes"
    hermes.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(hermes))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    # Host memory pressure must not cap this tick (same neutralizer as conftest).
    monkeypatch.setattr(kbd, "_system_memory_sample", dict)
    return hermes


@pytest.fixture(autouse=True)
def _spawnable(all_assignees_spawnable):
    """Synthetic assignee names must not be read as non-profiles."""
    return all_assignees_spawnable


@pytest.fixture()
def conn(home):
    with kbc.connect() as c:
        yield c


def slot_cfg(order=("deepseek-kb", "letovo"), slots=None, models=None, pool: str | None = "letovo",
             endpoints=None):
    return kbslots.SlotConfig(
        order=tuple(order),
        slots=slots or {"deepseek-kb": 3, "letovo": {"day": 1, "night": 6}},
        models=models or {"deepseek-kb": "deepseek-v4-flash-local",
                          "letovo": "deepseek-v4-flash"},
        day_window=(kbslots.dt_time(8, 0), kbslots.dt_time(20, 0)),
        tz=kbslots._FALLBACK_TZ,
        pool_provider=pool,
        provider_endpoints=endpoints or {},
    )


def _ready(conn, title, provider_override=None, model_override=None):
    tid = kb.create_task(conn, title=title, assignee="worker")
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status='ready', provider_override=?, model_override=? WHERE id=?",
            (provider_override, model_override, tid),
        )
    return tid


def _running(conn, title, provider):
    """A card that already holds ``provider`` (a running worker)."""
    tid = _ready(conn, title)
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status='running', assigned_provider=?, assigned_model=NULL WHERE id=?",
            (provider, tid),
        )
    return tid


def _install(monkeypatch, cfg, *, pool_free=None):
    """Point the dispatcher at ``cfg``; ``pool_free`` stubs the free-key count."""
    monkeypatch.setattr(kbd._kbslots, "load_slot_config", lambda: cfg)
    if pool_free is not None:
        monkeypatch.setattr(
            "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: pool_free)


# ── the queue's capacity rule, without any dispatcher involved ─────────────


def test_queue_prefers_kts_over_letovo():
    cfg = slot_cfg()
    assignment = kbslots.choose(cfg, {}, pinned=None)
    assert assignment is not None
    assert assignment.provider == "deepseek-kb"          # the first in provider_order
    assert assignment.model == "deepseek-v4-flash-local"


def test_queue_falls_through_to_letovo_when_kts_is_full():
    cfg = slot_cfg(pool=None)   # the pool ceiling is exercised separately
    fallback = kbslots.choose(cfg, {"deepseek-kb": 3}, pinned=None)
    assert fallback is not None and fallback.provider == "letovo"


def test_queue_returns_none_when_every_provider_is_full():
    cfg = slot_cfg()
    counts = {"deepseek-kb": 3, "letovo": 1}  # 12:00 Moscow → letovo day limit 1
    assert kbslots.choose(cfg, counts, pinned=None) is None


def test_pin_never_moves_onto_the_queue_provider():
    cfg = slot_cfg(pool=None)
    assignment = kbslots.choose(cfg, {"deepseek-kb": 5}, pinned="letovo")
    assert assignment is not None
    assert assignment.provider == "letovo"
    assert assignment.source == "pin"


def test_a_full_pinned_provider_defers_instead_of_over_subscribing():
    cfg = slot_cfg()
    assert kbslots.choose(cfg, {"deepseek-kb": 3}, pinned="deepseek-kb") is None


def test_letovo_limit_narrows_at_night():
    cfg = slot_cfg()
    night = kbslots.datetime(2026, 12, 3, 23, 0, tzinfo=kbslots._FALLBACK_TZ).timestamp()
    day = kbslots.datetime(2026, 12, 3, 12, 0, tzinfo=kbslots._FALLBACK_TZ).timestamp()
    assert cfg.limit("letovo", night) == 6
    assert cfg.limit("letovo", day) == 1
    assert cfg.limit("deepseek-kb", day) == 3   # int slots are flat, day or night


def test_the_pool_ceiling_narrows_the_provider_it_owns(monkeypatch):
    """Configured slots cannot lend keys that do not exist."""
    cfg = slot_cfg()
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 0)
    assert kbslots.choose(cfg, {}, pinned=None).provider == "deepseek-kb"
    assert kbslots.choose(cfg, {"deepseek-kb": 3}, pinned=None) is None
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 2)
    assert kbslots.choose(cfg, {"deepseek-kb": 3}, pinned=None).provider == "letovo"


# ── t_97843aa9: a pin on the pool endpoint is bounded by the pool ─────────
#
# ``letovo-qwen4`` names the pool's own endpoint under a second name and is
# deliberately absent from provider_slots (the owner's config comment). The
# bypass: choose() handed out that pin without looking at the pool, so every
# such card spawned a worker that died at key resolution (exit 79) and burned
# its retry budget — 53 key_slot_wait + 53 worker_lost in stability window 2,
# 49 of them this pin. The pin spends pool keys; the pool must bound it.

POOL_URL = "https://llm.letovo.test/openai"
PIN_ENDPOINTS = {"letovo": POOL_URL, "letovo-qwen4": POOL_URL,
                 "halogen": "https://halogen.test/v1"}


def test_pin_on_a_pool_endpoint_waits_when_the_pool_is_full(monkeypatch):
    cfg = slot_cfg(endpoints=PIN_ENDPOINTS)
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 0)
    assert kbslots.choose(cfg, {}, pinned="letovo-qwen4") is None


def test_pin_on_a_pool_endpoint_runs_when_a_key_is_free(monkeypatch):
    cfg = slot_cfg(endpoints=PIN_ENDPOINTS)
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 1)
    a = kbslots.choose(cfg, {}, pinned="letovo-qwen4")
    assert a is not None and a.provider == "letovo-qwen4" and a.source == "pin"
    # A key already promised earlier in the same tick counts against the pin.
    assert kbslots.choose(cfg, {}, pinned="letovo-qwen4", reserved=1) is None


def test_pin_on_a_non_pool_provider_ignores_the_pool(monkeypatch):
    """halogen is outside the slot table AND off the pool endpoint: unchanged."""
    cfg = slot_cfg(endpoints=PIN_ENDPOINTS)
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 0)
    a = kbslots.choose(cfg, {}, pinned="halogen")
    assert a is not None and a.provider == "halogen" and a.source == "pin"


def test_pin_on_the_pool_provider_keeps_the_slot_path(monkeypatch):
    """``letovo`` is IN the slot table: the pre-existing path, not the new branch."""
    cfg = slot_cfg(endpoints=PIN_ENDPOINTS)
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 0)
    assert kbslots.choose(cfg, {}, pinned="letovo") is None  # pool empty → wait
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 2)
    a = kbslots.choose(cfg, {}, pinned="letovo")
    assert a is not None and a.provider == "letovo" and a.source == "pin"


def test_absent_config_is_todays_behaviour(monkeypatch):
    """No ``provider_order``/``provider_slots`` ⇒ no slot table at all."""
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"kanban": {"max_in_progress": 4}, "providers": {}},
    )
    assert kbslots.load_slot_config() is None


def test_config_keys_build_the_table(monkeypatch):
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {
            "kanban": {
                "provider_order": ["deepseek-kb", "letovo"],
                "provider_slots": {"deepseek-kb": 3, "letovo": {"day": 1, "night": 6}},
                "provider_day_window": ["08:00", "20:00"],
            },
            "providers": {"letovo": {"model": "deepseek-v4-flash"},
                          "deepseek-kb": {"model": "deepseek-v4-flash-local"}},
        },
    )
    cfg = kbslots.load_slot_config()
    assert cfg is not None
    assert cfg.order == ("deepseek-kb", "letovo")
    assert cfg.models["deepseek-kb"] == "deepseek-v4-flash-local"
    assert cfg.models["letovo"] == "deepseek-v4-flash"


def test_migration_leaves_existing_pinned_cards_untouched(conn, home):
    """Re-running the migration must not rewrite a single existing card.

    The owner's rule 2: cards already on the board keep their pin exactly as it
    was. The two new columns are additive and stay NULL on legacy rows.
    """
    legacy = []
    for prov, mod in (("deepseek-kb", "deepseek-v4-flash-local"),
                      ("letovo", "deepseek-v4-flash"), (None, None)):
        tid = _ready(conn, f"legacy-{prov}", provider_override=prov, model_override=mod)
        legacy.append(tid)
    def snapshot():
        return [tuple(r) for r in conn.execute(
            "SELECT id, status, provider_override, model_override, assigned_provider, "
            "assigned_model FROM tasks ORDER BY id")]
    before = snapshot()
    kbc.init_db(db_path=kb.kanban_db_path(board="default"))
    assert snapshot() == before
    assert all(r[4] is None and r[5] is None for r in snapshot())


# ── the dispatcher: capacity, the pin, and the pool exemption ──────────────


def test_third_kts_card_goes_to_letovo_and_the_fourth_full_queue_defers(
    conn, monkeypatch, home,
):
    """Three KTS slots taken ⇒ the next card gets Letovo; a pinned 4th KTS waits.

    Runs the REAL ``dispatch_once`` lane with a recording ``spawn_fn`` so the
    assertion is on the dispatcher's own decision, not on a helper's.
    """
    cfg = slot_cfg()
    _install(monkeypatch, cfg, pool_free=5)
    for i in range(3):
        _running(conn, f"kts-{i}", "deepseek-kb")
    natural = _ready(conn, "next-in-queue")
    pinned = _ready(conn, "pinned-kts", provider_override="deepseek-kb",
                    model_override="deepseek-v4-flash-local")

    spawned: list = []

    def fake_spawn(task, workspace, board=None):
        spawned.append((task.id, task.provider_override, task.assigned_provider))
        return 424242

    res = kbd.dispatch_once(conn, spawn_fn=fake_spawn, dry_run=False)

    by_id = {tid: (pin, assigned) for tid, pin, assigned in spawned}
    assert natural in by_id, res
    assert by_id[natural] == (None, "letovo")            # queue fell through to Letovo
    assert pinned in res.skipped_no_capacity             # its pin is full: deferred
    assert pinned not in by_id
    # The hand-out is durable and says WHICH provider and model this run got.
    row = conn.execute(
        "SELECT assigned_provider, assigned_model FROM tasks WHERE id=?", (natural,)
    ).fetchone()
    assert row["assigned_provider"] == "letovo"
    assert row["assigned_model"] == "deepseek-v4-flash"


def test_pinned_card_on_a_free_provider_keeps_its_pin(conn, monkeypatch, home):
    cfg = slot_cfg()
    _install(monkeypatch, cfg, pool_free=5)
    pinned = _ready(conn, "pinned-kts", provider_override="deepseek-kb",
                    model_override="deepseek-v4-flash-local")
    spawned: list = []
    kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 777,
    )
    assert pinned in spawned
    row = conn.execute(
        "SELECT provider_override, assigned_provider, assigned_model FROM tasks WHERE id=?",
        (pinned,),
    ).fetchone()
    assert row["provider_override"] == "deepseek-kb"   # the pin is untouched
    assert row["assigned_provider"] == "deepseek-kb"   # and the hand-out matches it
    assert row["assigned_model"] == "deepseek-v4-flash-local"


def test_pool_gate_does_not_apply_to_a_kts_card(conn, monkeypatch, home):
    """The Letovo pool is exhausted, yet a KTS-assigned card still spawns.

    Before the slot table the pool gate was global, so a KTS card burned a
    Letovo key slot and was deferred when the pool was empty. Here
    ``keypool_free_slots()`` is 0 and the KTS slot is free: the card must run.
    """
    cfg = slot_cfg()
    _install(monkeypatch, cfg, pool_free=0)
    card = _ready(conn, "kts-card", provider_override="deepseek-kb",
                  model_override="deepseek-v4-flash-local")
    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 31337,
    )
    assert spawned == [card], res
    assert not res.skipped_keypool_capped and not res.skipped_no_capacity


def test_letovo_card_is_deferred_when_the_pool_is_exhausted(conn, monkeypatch, home):
    """The pool ceiling still bounds the provider it actually owns — and is NAMED.

    The refusal used to be filed under ``skipped_no_capacity`` ("no free provider
    slot") even when the ceiling was the KEY pool: six cards held six keys while the
    tick log blamed the provider (04.12.2026). The bucket must say which resource ran
    out.
    """
    cfg = slot_cfg(order=("letovo",))
    _install(monkeypatch, cfg, pool_free=0)
    card = _ready(conn, "letovo-card")
    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 1,
    )
    assert spawned == []
    assert card in res.skipped_keypool_capped, "a full key pool is not a provider limit"
    assert card not in res.skipped_no_capacity


def test_pool_endpoint_pin_waits_in_the_keypool_bucket(conn, monkeypatch, home):
    """t_97843aa9: a full pool + a pin on the pool endpoint — the card WAITS.

    ``letovo-qwen4`` is not in the slot table but sits on the pool endpoint.
    Before the fix the dispatcher spawned it anyway and the worker died at key
    resolution (exit 79, burned retry budget). Now the gate holds the card in
    ``ready``, files the wait under ``skipped_keypool_capped`` and journals a
    ``capacity_wait`` line.
    """
    cfg = slot_cfg(order=("letovo",), endpoints=PIN_ENDPOINTS)
    _install(monkeypatch, cfg, pool_free=0)
    card = _ready(conn, "qwen4-pinned", provider_override="letovo-qwen4",
                  model_override="qwen4-35b-a3b")
    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 1,
    )
    assert spawned == [], "no worker may spawn without a key"
    assert card in res.skipped_keypool_capped
    assert card not in res.skipped_no_capacity
    task = kb.get_task(conn, card)
    assert task is not None and task.status == "ready"
    kinds = [r["kind"] for r in conn.execute(
        "SELECT kind FROM task_events WHERE task_id=? ORDER BY id", (card,))]
    assert "capacity_wait" in kinds, "the wait must be named in the card's journal"


def test_pool_endpoint_pin_is_bucketed_as_pool_even_off_the_queue_order(
        conn, monkeypatch, home):
    """The bucket names the pool even when the pool provider is not in the order.

    The pin is not in ``cfg.slots``, so the old candidate rule (pin-in-slots or
    the whole order) missed the pool and filed the wait as a provider limit.
    """
    cfg = slot_cfg(order=("deepseek-kb",), endpoints=PIN_ENDPOINTS)
    _install(monkeypatch, cfg, pool_free=0)
    card = _ready(conn, "qwen4-off-order", provider_override="letovo-qwen4")
    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 1,
    )
    assert spawned == []
    assert card in res.skipped_keypool_capped
    assert card not in res.skipped_no_capacity


def test_no_slot_config_keeps_the_global_key_pool_gate(conn, monkeypatch, home):
    """No ``provider_order`` ⇒ today's behaviour: ONE global gate, no assignment."""
    monkeypatch.setattr(kbd._kbslots, "load_slot_config", lambda: None)
    monkeypatch.setattr(kbd, "_keypool_has_free_slot", lambda reserve=0: False)
    card = _ready(conn, "old-behaviour")
    res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 5)
    assert card in res.skipped_keypool_capped
    assert not res.skipped_no_capacity
    row = conn.execute(
        "SELECT assigned_provider FROM tasks WHERE id=?", (card,)
    ).fetchone()
    assert row["assigned_provider"] is None


def test_the_key_is_held_for_the_run_and_released_at_the_end(conn, monkeypatch, home):
    """A finished run clears the hand-out (that is what frees the slot)."""
    cfg = slot_cfg()
    _install(monkeypatch, cfg, pool_free=5)
    card = _ready(conn, "one-run")
    kbd.dispatch_once(conn, spawn_fn=lambda task, ws, board=None: 9090)
    held = conn.execute(
        "SELECT assigned_provider FROM tasks WHERE id=?", (card,)
    ).fetchone()["assigned_provider"]
    assert held == "deepseek-kb"
    # The worker finishes the card — the run closes and the slot is free again.
    with kb.write_txn(conn):
        kb._end_run(conn, card, outcome="completed", status="done")
        conn.execute("UPDATE tasks SET status='done' WHERE id=?", (card,))
    freed = conn.execute(
        "SELECT assigned_provider, assigned_model FROM tasks WHERE id=?", (card,)
    ).fetchone()
    assert freed["assigned_provider"] is None and freed["assigned_model"] is None


# ── D1: the pool is also a per-tick ceiling ────────────────────────────────


def test_the_pool_counts_keys_spent_earlier_in_the_same_tick(monkeypatch):
    """Two free keys hand out two Letovo cards in one tick, not six.

    Regression: the pool branch asked ``keypool_free_slots() > 0`` without
    netting what the same tick had already handed out, so a six-card night
    window spawned six workers against two keys and four died at key
    resolution (``KeyPoolSlotBusy``).
    """
    cfg = slot_cfg(slots={"deepseek-kb": 3, "letovo": {"day": 6, "night": 6}})
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 2)
    counts = {"deepseek-kb": 3}

    first = kbslots.choose(cfg, counts, pinned=None, reserved=0)
    assert first is not None and first.provider == "letovo"
    counts["letovo"] = counts.get("letovo", 0) + 1

    second = kbslots.choose(cfg, counts, pinned=None, reserved=1)
    assert second is not None and second.provider == "letovo"
    counts["letovo"] += 1

    # Both keys are spoken for: the third card waits for the next tick.
    assert kbslots.choose(cfg, counts, pinned=None, reserved=2) is None


# ── D2: a dry pass reserves exactly like a real one ────────────────────────


def test_dry_run_reserves_slots_exactly_like_a_real_tick(conn, monkeypatch, home):
    """``--dry-run`` reports the same count and the same skip as the real pass."""
    cfg = slot_cfg(slots={"deepseek-kb": 3, "letovo": {"day": 2, "night": 2}})
    _install(monkeypatch, cfg, pool_free=10)
    for i in range(6):
        _ready(conn, f"dry-{i}")

    dry = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 4242, dry_run=True)
    real = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 4242)

    assert len(dry.spawned) == len(real.spawned) == 5
    assert len(dry.skipped_no_capacity) == len(real.skipped_no_capacity) == 1


# ── D3: the host-wide cap acts WITH the slot table, not instead of it ───────
#
# Семантика изменена 11.12.2026 (89982ca03b, t_08c183f9): max_in_progress и
# per-provider slots действуют независимо и оба применяются каждый тик — слоты
# выбирают провайдера ВНУТРИ потолка, а не заменяют потолок
# (см. docstring `_tick_spawn_budget`). Прежняя версия теста ждала, что слоты
# отменят max_in_progress=1, и падала при 1 спауне вместо 5.


def test_host_cap_bounds_the_slots_and_slots_bound_the_providers(conn, monkeypatch, home):
    """max_in_progress=1 → 1 spawn; без потолка слоты дают 3 KTS + 2 Letovo."""
    cfg = slot_cfg(slots={"deepseek-kb": 3, "letovo": {"day": 2, "night": 2}})
    _install(monkeypatch, cfg, pool_free=10)
    for i in range(5):
        _ready(conn, f"cap-{i}")

    capped = kbd.dispatch_once(
        conn, spawn_fn=lambda *a, **k: 4343, max_in_progress=1, dry_run=True)
    assert len(capped.spawned) == 1, (capped.budget_hold, len(capped.spawned))

    res = kbd.dispatch_once(
        conn, spawn_fn=lambda *a, **k: 4343, dry_run=True)

    # 3 KTS + 2 Letovo: the slot table is the ceiling inside the host cap.
    assert len(res.spawned) == 5, (res.budget_hold, len(res.skipped_no_capacity),
                                   len(res.skipped_per_profile_capped), len(res.skipped_nonspawnable))


# ── D6: only pool hand-outs reserve the pool ───────────────────────────────


def test_a_kts_handout_does_not_eat_a_pooled_key(monkeypatch):
    """One free key + three free KTS slots: one Letovo card, not zero.

    Regression (acceptance-2, D6): the reserve passed to the pool was the whole
    tick's spawn count, so handing three cards to KTS made ``free - reserved``
    negative and Letovo got nothing at all.
    """
    cfg = slot_cfg(slots={"deepseek-kb": 3, "letovo": {"day": 6, "night": 6}})
    monkeypatch.setattr("hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: 1)
    counts: dict[str, int] = {}
    pool_reserved = 0

    for _ in range(3):
        a = kbslots.choose(cfg, counts, pinned=None, reserved=pool_reserved)
        assert a is not None and a.provider == "deepseek-kb"
        counts["deepseek-kb"] = counts.get("deepseek-kb", 0) + 1

    # Only the pooled provider reserved anything so far.
    a = kbslots.choose(cfg, counts, pinned=None, reserved=pool_reserved)
    assert a is not None and a.provider == "letovo"
    counts["letovo"] = counts.get("letovo", 0) + 1
    pool_reserved += 1

    # The single key is now spoken for.
    assert kbslots.choose(cfg, counts, pinned=None, reserved=pool_reserved) is None


def test_dispatch_gives_pool_cards_after_kts_in_the_same_tick(conn, monkeypatch, home):
    """Real tick: KTS slots filled first must leave the pooled key usable."""
    cfg = slot_cfg(slots={"deepseek-kb": 3, "letovo": {"day": 6, "night": 6}})
    _install(monkeypatch, cfg, pool_free=2)
    for i in range(5):
        _ready(conn, f"mix-{i}")

    # A real pass, so each hand-out is persisted (a dry pass records nothing).
    res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 5151,
                            reconcile_orphans=False)

    by_provider = {"deepseek-kb": 0, "letovo": 0}
    for tid, _assignee, _ws in res.spawned:
        row = conn.execute(
            "SELECT assigned_provider FROM tasks WHERE id = ?", (tid,)).fetchone()
        by_provider[row[0]] += 1
    # 3 KTS + 2 Letovo (two keys) — not 3 KTS + 0 Letovo, not 5 Letovo.
    assert by_provider == {"deepseek-kb": 3, "letovo": 2}, by_provider


# ── D7: one provider spelled two ways is still one provider ────────────────


def test_running_counts_sums_provider_spellings(conn):
    """``deepseek-kb`` and ``custom:deepseek-kb`` must add up, not overwrite."""
    _running(conn, "plain", "deepseek-kb")
    _running(conn, "plain-2", "deepseek-kb")
    legacy = _ready(conn, "legacy")
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status='running', provider_override='custom:deepseek-kb' "
            "WHERE id = ?", (legacy,))

    assert kbslots.running_counts(conn) == {"deepseek-kb": 3}


def test_a_legacy_pin_cannot_oversubscribe_its_provider(conn, monkeypatch, home):
    """Three KTS running (one legacy spelling) at limit 3 → no fourth card."""
    cfg = slot_cfg(slots={"deepseek-kb": 3, "letovo": {"day": 6, "night": 6}})
    _install(monkeypatch, cfg, pool_free=10)
    _running(conn, "a", "deepseek-kb")
    _running(conn, "b", "deepseek-kb")
    legacy = _ready(conn, "legacy-kts")
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status='running', provider_override='custom:deepseek-kb' "
            "WHERE id = ?", (legacy,))
    next_id = _ready(conn, "next-kts", provider_override="deepseek-kb")

    res = kbd.dispatch_once(conn, spawn_fn=lambda *a, **k: 5252, dry_run=True,
                            reconcile_orphans=False)

    assert len(res.spawned) == 0
    assert next_id in res.skipped_no_capacity


# ── D8: provider_day_window_days — weekends keep the night limit ──────────


def _msk(day, hour, minute=0):
    """Epoch seconds for ``2026-12-<day> <hour>:<minute>`` Moscow (2026-12-18 is a Friday)."""
    return kbslots.datetime(2026, 12, day, hour, minute, tzinfo=kbslots._FALLBACK_TZ).timestamp()


# Fri 18th = 08:00-20:00 window active; Sat 19th / Sun 20th = always night.
FRIDAY_12 = _msk(18, 12)   # day
SATURDAY_12 = _msk(19, 12)  # always night (outside Mon-Fri days)
SUNDAY_09 = _msk(20, 9)    # always night, and inside the 08:00-20:00 hour window
SATURDAY_03 = _msk(19, 3)  # night by time anyway


def test_monfri_window_weekday_day_and_weekend_night():
    """{day: 1, night: 4} with the default Mon-Fri days: Fri 12:00 -> day 1."""
    cfg = kbslots.SlotConfig(
        order=("letovo",),
        slots={"letovo": {"day": 1, "night": 4}},
        models={},
        day_window=(kbslots.dt_time(8, 0), kbslots.dt_time(20, 0)),
        tz=kbslots._FALLBACK_TZ,
        days=frozenset({0, 1, 2, 3, 4}),
    )
    assert cfg.limit("letovo", FRIDAY_12) == 1      # Fri in the day window -> day limit
    assert cfg.limit("letovo", SATURDAY_12) == 4   # Sat daytime -> night limit
    assert cfg.limit("letovo", SUNDAY_09) == 4     # Sun 09:00 -> still night
    assert cfg.limit("letovo", SATURDAY_03) == 4   # Sat 03:00 -> night


def test_monfri_days_absent_key_resolves_to_weekday_night(monkeypatch):
    """No ``provider_day_window_days`` key (shipped default Mon-Fri): Sat daytime -> night."""
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {
            "kanban": {
                "provider_order": ["letovo"],
                "provider_slots": {"letovo": {"day": 1, "night": 4}},
                "provider_day_window": ["08:00", "20:00"],
            },
            "providers": {},
        },
    )
    cfg = kbslots.load_slot_config()
    assert cfg is not None
    assert cfg.limit("letovo", FRIDAY_12) == 1    # Fri -> day
    assert cfg.limit("letovo", SATURDAY_12) == 4  # Sat -> night


def test_empty_provider_day_window_days_widens_to_all_days(monkeypatch):
    """Explicit ``provider_day_window_days: []`` -> the window applies every day."""
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {
            "kanban": {
                "provider_order": ["letovo"],
                "provider_slots": {"letovo": {"day": 1, "night": 4}},
                "provider_day_window": ["08:00", "20:00"],
                "provider_day_window_days": [],
            },
            "providers": {},
        },
    )
    cfg = kbslots.load_slot_config()
    assert cfg is not None
    assert cfg.days is None  # "all days"
    assert cfg.limit("letovo", SATURDAY_12) == 1  # Sat 12:00 in-window -> day limit


def test_invalid_provider_day_window_days_warns_and_treats_as_all_days(monkeypatch, caplog):
    """An unusable non-empty list -> one WARN and the every-day window."""
    import logging
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {
            "kanban": {
                "provider_order": ["letovo"],
                "provider_slots": {"letovo": {"day": 1, "night": 4}},
                "provider_day_window": ["08:00", "20:00"],
                "provider_day_window_days": ["mon", "funday"],
            },
            "providers": {},
        },
    )
    with caplog.at_level(logging.WARNING):
        cfg = kbslots.load_slot_config()
    assert cfg is not None
    assert cfg.days is None  # fallback: every day
    assert cfg.limit("letovo", SATURDAY_12) == 1  # Sat 12:00 -> day limit
    assert any("provider_day_window_days" in r.message for r in caplog.records)
