"""`kanban.provider_by_model`: a qwen4 card does not spend the letovo slot quota.

Owner's decision of 22.12.2026: a card whose ``model_override`` is
``qwen4-35b-a3b`` and whose provider resolves to ``letovo`` (a pin, or the
queue pick) is handed ``letovo-qwen4`` — the same endpoint under a name the
slot table does not list, so no ``kanban.provider_slots.letovo`` quota is
spent. Everything else (deepseek-v4-flash on letovo, halogen cards) keeps the
behaviour it had, and an absent ``provider_by_model`` key keeps the old gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_provider_slots as kbslots

LETOVO_URL = "https://llm.letovo.site/openai"
HALOGEN_URL = "http://127.0.0.1:8741/v1"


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
    monkeypatch.setattr(kbd, "_system_memory_sample", dict)
    return hermes


@pytest.fixture(autouse=True)
def _spawnable(all_assignees_spawnable):
    return all_assignees_spawnable


@pytest.fixture()
def conn(home):
    with kbc.connect() as c:
        yield c


def slot_cfg(*, model_providers=None, order=("letovo", "halogen"),
             slots=None, models=None, pool: str | None = "letovo"):
    return kbslots.SlotConfig(
        order=tuple(order),
        slots=slots if slots is not None else {"letovo": 1, "halogen": 2},
        models=models if models is not None else {
            "letovo": "deepseek-v4-flash",
            "letovo-qwen4": "qwen4-35b-a3b",
            "halogen": "halogen-qwen3.8-flash-next",
        },
        day_window=(kbslots.dt_time(8, 0), kbslots.dt_time(20, 0)),
        tz=kbslots._FALLBACK_TZ,
        pool_provider=pool,
        model_providers=dict(model_providers or {}),
        provider_endpoints={
            "letovo": LETOVO_URL,
            "letovo-qwen4": LETOVO_URL,
            "halogen": HALOGEN_URL,
        },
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
    tid = _ready(conn, title)
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status='running', assigned_provider=?, assigned_model=NULL WHERE id=?",
            (provider, tid),
        )
    return tid


def _install(monkeypatch, cfg, *, pool_free=10):
    monkeypatch.setattr(kbd._kbslots, "load_slot_config", lambda: cfg)
    monkeypatch.setattr(
        "hermes_cli.kanban_db_keypool.keypool_free_slots", lambda: pool_free)


# ── (a) a pinned letovo qwen4 card gets letovo-qwen4, no letovo slot spent ──


def test_pinned_letovo_qwen4_card_is_handed_letovo_qwen4_without_spending_letovo(
    conn, monkeypatch, home,
):
    """letovo slot is FULL (one running); a pinned letovo+qwen4 card still runs."""
    cfg = slot_cfg(model_providers={"qwen4-35b-a3b": "letovo-qwen4"})
    _install(monkeypatch, cfg)
    _running(conn, "letovo-busy", "letovo")          # the single letovo slot is taken
    qwen = _ready(conn, "qwen4-card", provider_override="letovo",
                  model_override="qwen4-35b-a3b")

    spawned: list = []

    def fake_spawn(task, workspace, board=None):
        spawned.append(task.id)
        return 424242

    res = kbd.dispatch_once(conn, spawn_fn=fake_spawn, dry_run=False)

    assert qwen in spawned, res
    row = conn.execute(
        "SELECT assigned_provider, assigned_model FROM tasks WHERE id=?", (qwen,)
    ).fetchone()
    assert row["assigned_provider"] == "letovo-qwen4"
    assert row["assigned_model"] == "qwen4-35b-a3b"
    # The letovo counter did not grow: the one running letovo card is all there is.
    assert kbslots.running_counts(conn) == {"letovo": 1, "letovo-qwen4": 1}


# ── (b) no pin: the queue picks letovo, the qwen4 model remaps it ──────────


def test_queued_qwen4_card_with_letovo_first_gets_letovo_qwen4(
    conn, monkeypatch, home,
):
    cfg = slot_cfg(model_providers={"qwen4-35b-a3b": "letovo-qwen4"})
    _install(monkeypatch, cfg)
    qwen = _ready(conn, "qwen4-queued", model_override="qwen4-35b-a3b")

    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 777,
        dry_run=False,
    )

    assert qwen in spawned, res
    row = conn.execute(
        "SELECT assigned_provider, assigned_model FROM tasks WHERE id=?", (qwen,)
    ).fetchone()
    assert row["assigned_provider"] == "letovo-qwen4"
    assert row["assigned_model"] == "qwen4-35b-a3b"
    # The letovo slot quota was not touched at all.
    assert kbslots.running_counts(conn) == {"letovo-qwen4": 1}


# ── (c) deepseek-v4-flash on letovo is unchanged ────────────────────────────


def test_deepseek_flash_on_letovo_keeps_the_letovo_handout(conn, monkeypatch, home):
    cfg = slot_cfg(model_providers={"qwen4-35b-a3b": "letovo-qwen4"})
    _install(monkeypatch, cfg)
    ds = _ready(conn, "deepseek-card", provider_override="letovo",
                model_override="deepseek-v4-flash")

    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 555,
        dry_run=False,
    )

    assert ds in spawned, res
    row = conn.execute(
        "SELECT assigned_provider, assigned_model FROM tasks WHERE id=?", (ds,)
    ).fetchone()
    assert row["assigned_provider"] == "letovo"
    assert row["assigned_model"] == "deepseek-v4-flash"


# ── (d) halogen cards are unchanged ─────────────────────────────────────────


def test_halogen_cards_are_unchanged(conn, monkeypatch, home):
    """Both a halogen model and a halogen-pinned qwen4 card stay on halogen."""
    cfg = slot_cfg(model_providers={"qwen4-35b-a3b": "letovo-qwen4"})
    _install(monkeypatch, cfg)
    _running(conn, "letovo-busy", "letovo")
    hal = _ready(conn, "halogen-card", provider_override="halogen",
                 model_override="halogen-qwen3.8-flash-next")
    hal_qwen = _ready(conn, "halogen-qwen4", provider_override="halogen",
                      model_override="qwen4-35b-a3b")

    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 888,
        dry_run=False,
    )

    assert hal in spawned and hal_qwen in spawned, res
    for tid in (hal, hal_qwen):
        row = conn.execute(
            "SELECT assigned_provider FROM tasks WHERE id=?", (tid,)
        ).fetchone()
        assert row["assigned_provider"] == "halogen"


# ── (e) absent provider_by_model keeps the old behaviour ────────────────────


def test_absent_provider_by_model_keeps_letovo_handout(conn, monkeypatch, home):
    cfg = slot_cfg(model_providers={})
    _install(monkeypatch, cfg)
    qwen = _ready(conn, "qwen4-unmapped", provider_override="letovo",
                  model_override="qwen4-35b-a3b")

    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 999,
        dry_run=False,
    )

    assert qwen in spawned, res
    row = conn.execute(
        "SELECT assigned_provider FROM tasks WHERE id=?", (qwen,)
    ).fetchone()
    assert row["assigned_provider"] == "letovo"


def test_config_key_builds_the_model_provider_map(monkeypatch):
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {
            "kanban": {
                "provider_order": ["letovo", "halogen"],
                "provider_slots": {"letovo": {"day": 2, "night": 4}, "halogen": 2},
                "provider_by_model": {"qwen4-35b-a3b": "letovo-qwen4"},
            },
            "providers": {
                "letovo": {"model": "deepseek-v4-flash", "base_url": LETOVO_URL},
                "letovo-qwen4": {"model": "qwen4-35b-a3b", "base_url": LETOVO_URL},
                "halogen": {"model": "halogen-qwen3.8-flash-next", "base_url": HALOGEN_URL},
            },
        },
    )
    cfg = kbslots.load_slot_config()
    assert cfg is not None
    assert cfg.model_providers == {"qwen4-35b-a3b": "letovo-qwen4"}
    assert cfg.provider_endpoints["letovo"] == cfg.provider_endpoints["letovo-qwen4"]
    assert cfg.provider_endpoints["halogen"] != cfg.provider_endpoints["letovo"]


def test_mapped_handout_still_spends_a_pool_key_when_the_pool_is_tight(
    conn, monkeypatch, home,
):
    """The mapped name skips the SLOT table, not the key pool: 1 free key -> 1 card."""
    cfg = slot_cfg(model_providers={"qwen4-35b-a3b": "letovo-qwen4"})
    _install(monkeypatch, cfg, pool_free=1)
    first = _ready(conn, "qwen4-a", provider_override="letovo", model_override="qwen4-35b-a3b")
    second = _ready(conn, "qwen4-b", provider_override="letovo", model_override="qwen4-35b-a3b")

    spawned: list = []
    res = kbd.dispatch_once(
        conn, spawn_fn=lambda task, ws, board=None: spawned.append(task.id) or 4321,
        dry_run=False,
    )

    assert spawned == [first], res
    assert second in res.skipped_no_capacity or second in res.skipped_keypool_capped
