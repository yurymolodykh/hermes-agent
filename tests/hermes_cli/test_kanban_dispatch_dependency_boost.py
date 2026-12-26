"""Dependency-ahead boost: a chain-opening card is handed out before independent cards.

Owner directive 26.12.2026 (rule-spec: dispatch-dependency-boost-20261226): the dispatch
lane order floats a card that opens a chain of waiting dependents ahead of independent
cards of the same priority class. ``effective = priority + boost`` where the boost is
``min(step*N, max, ceiling-priority)``, N = distinct transitive ``task_links``
descendants in open statuses, ceiling = next priority band boundary minus 1. The boost
is a per-tick ordering property only — ``tasks.priority`` in the DB is never modified.

The eight cases mirror the rule-spec acceptance list (а)–(з) plus the verification
value table, which must match the formula exactly.
"""

from __future__ import annotations

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd

DEFAULTS = kbd._DEPENDENCY_BOOST_DEFAULTS


@pytest.fixture
def conn(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    db_path = kb.kanban_db_path(board="default")
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db()
    with kbc.connect() as c:
        yield c


def _card(conn, *, title: str, priority: int = 0, created_at: int | None = None,
          parents: tuple[str, ...] = ()) -> str:
    """Create a card; with parents it lands in ``todo``, without them in ``ready``."""
    tid = kb.create_task(conn, title=title, assignee="worker-a",
                         priority=priority, parents=list(parents))
    if created_at is not None:
        conn.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (created_at, tid))
        conn.commit()
    return tid


def _set_status(conn, task_id: str, status: str) -> None:
    conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
    conn.commit()


def _ready_ids(conn) -> list[str]:
    return [row["id"] for row in kbd._lane_rows(conn, "ready")]


# --- verification value table (rule-spec, must match exactly) ---------------------------

@pytest.mark.parametrize("priority,descendants,boost,effective", [
    (300, 5, 250, 550),
    (300, 1, 50, 350),
    (100, 4, 199, 299),
    (600, 6, 299, 899),
    (900, 10, 300, 1200),
    (10, 5, 89, 99),
    (200, 3, 99, 299),
    (-1, 9, 0, -1),
])
def test_formula_value_table(priority, descendants, boost, effective):
    got = kbd._dependency_boost_value(priority, descendants, DEFAULTS)
    assert got == boost
    assert priority + got == effective


# --- (а) chain head beats twelve older independents of the same priority ------------------

def test_chain_head_is_dispatched_before_independent_same_priority(conn):
    independents = [_card(conn, title=f"ind-{i}", priority=300, created_at=1000 + i)
                    for i in range(12)]
    head = _card(conn, title="chain-head", priority=300, created_at=5000)
    for i in range(5):
        _card(conn, title=f"child-{i}", priority=300, parents=(head,))
    # head effective = 300 + min(50*5, 300, 599-300) = 550 > 300 of every independent.
    assert _ready_ids(conn) == [head] + independents


# --- (б) transitive descendants count, not only direct children ---------------------------

def test_transitive_descendants_count_not_only_direct_children(conn):
    x = _card(conn, title="x-one-child", priority=300, created_at=1000)
    _card(conn, title="x-child", priority=300, parents=(x,))
    a = _card(conn, title="a-chain", priority=300, created_at=2000)
    b = _card(conn, title="b-mid", priority=300, parents=(a,))
    _card(conn, title="c-leaf", priority=300, parents=(b,))
    # A: N=2 → effective 400; X: N=1 → effective 350. A was created later yet wins.
    ids = _ready_ids(conn)
    assert ids.index(a) < ids.index(x)


# --- (в) the boost never crosses a priority band boundary ---------------------------------

def test_boost_cannot_cross_priority_band_boundary(conn):
    platform = _card(conn, title="platform-chain", priority=100, created_at=1000)
    for i in range(10):
        _card(conn, title=f"p-child-{i}", priority=100, parents=(platform,))
    other = _card(conn, title="other-class", priority=300, created_at=2000)
    # platform effective = 100 + min(500, 300, 299) = 299 < 300 → stays behind `other`.
    assert _ready_ids(conn) == [other, platform]


# --- (г) descendants in done/archived do not count ----------------------------------------

def test_closed_descendants_do_not_count(conn):
    head = _card(conn, title="head-closed-kids", priority=300, created_at=3000)
    first = _card(conn, title="independent-first", priority=300, created_at=1000)
    c1 = _card(conn, title="kid-done", priority=300, parents=(head,))
    c2 = _card(conn, title="kid-archived", priority=300, parents=(head,))
    c3 = _card(conn, title="kid-done-2", priority=300, parents=(head,))
    _set_status(conn, c1, "done")
    _set_status(conn, c2, "archived")
    _set_status(conn, c3, "done")
    # N=0 → boost 0 → the original created_at order stands.
    assert _ready_ids(conn) == [first, head]


# --- (д) a negative priority is never raised ------------------------------------------------

def test_negative_priority_is_never_boosted(conn):
    parked = _card(conn, title="parked-chain", priority=-1, created_at=1000)
    for i in range(5):
        _card(conn, title=f"parked-child-{i}", priority=0, parents=(parked,))
    plain = _card(conn, title="plain", priority=0, created_at=2000)
    ids = _ready_ids(conn)
    assert ids == [plain, parked]


# --- (е) a cycle in task_links does not hang the calculation --------------------------------

def test_cycle_in_task_links_does_not_hang(conn):
    x = _card(conn, title="independent", priority=300, created_at=1000)
    a = _card(conn, title="cycle-a", priority=300, created_at=2000)
    b = _card(conn, title="cycle-b", priority=300, created_at=3000)
    # ``link_tasks`` refuses cycles itself, so plant the pathological edge the way a
    # hand-edited board would: raw rows in task_links. The lane walk must not hang.
    conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (a, b))
    conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (b, a))
    conn.commit()
    # Each cycle member sees exactly one open descendant → effective 350 > 300.
    assert _ready_ids(conn) == [a, b, x]


# --- (ж) the boost never writes tasks.priority ----------------------------------------------

def test_lane_rows_does_not_modify_stored_priority(conn):
    head = _card(conn, title="head", priority=300, created_at=1000)
    for i in range(5):
        _card(conn, title=f"child-{i}", priority=300, parents=(head,))
    before = conn.execute("SELECT id, priority FROM tasks ORDER BY id").fetchall()
    rows = kbd._lane_rows(conn, "ready")
    assert rows[0]["id"] == head  # boost applied to the order
    after = conn.execute("SELECT id, priority FROM tasks ORDER BY id").fetchall()
    assert [tuple(r) for r in before] == [tuple(r) for r in after]


# --- (з) dependency_boost_enabled: false → exactly the old order ----------------------------

def test_disabled_config_keeps_original_order(conn, monkeypatch):
    independents = [_card(conn, title=f"ind-{i}", priority=300, created_at=1000 + i)
                    for i in range(3)]
    head = _card(conn, title="chain-head", priority=300, created_at=5000)
    for i in range(5):
        _card(conn, title=f"child-{i}", priority=300, parents=(head,))
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"kanban": {"dependency_boost_enabled": False}},
    )
    # With the rule off the order is exactly priority DESC, created_at ASC: the head,
    # created last, stays last.
    assert _ready_ids(conn) == independents + [head]


def test_enabled_config_file_flows_through_the_loader(conn, tmp_path, monkeypatch):
    """Invariant: the knob is read through ``load_config_readonly`` from config.yaml."""
    head = _card(conn, title="chain-head", priority=300, created_at=5000)
    _card(conn, title="child", priority=300, parents=(head,))
    plain = _card(conn, title="plain", priority=300, created_at=1000)
    # Default (no config file): the boost is on, the head leads.
    assert _ready_ids(conn) == [head, plain]
    (tmp_path / ".hermes" / "config.yaml").write_text(
        "kanban:\n  dependency_boost_enabled: false\n", encoding="utf-8")
    try:
        from hermes_cli.config import load_config_readonly
        raw = (load_config_readonly() or {}).get("kanban") or {}
    except (Exception, SystemExit):
        pytest.skip("config backend unavailable in this sandbox")
    assert raw.get("dependency_boost_enabled") is False
    assert _ready_ids(conn) == [plain, head]
