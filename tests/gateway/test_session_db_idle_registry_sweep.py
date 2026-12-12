"""``hermes_state_registry.sweep_idle_under`` — idle-close per-profile SessionDB in a live process.

Regression for t_7a9f32bd: a multiplexed gateway's per-profile ``state.db`` handles can be held by a
raw ``acquire()``/borrow path the per-path handle caches never track, so the per-path 15-min idle
sweep never closes them; ``sweep_idle_under`` closes idle single-holder generations under a profile
root while keeping the launch + shared stores and a recently-used profile open, and ``acquire()``
reopens the closed one lazily. Standalone because it must resolve THIS checkout's
``hermes_state_registry`` (the ``gateway`` package is editable-bound to the shared tree).
"""

import os
import time
import logging

import hermes_state_registry as registry


def test_sweep_idle_under_closes_idle_profile_keeps_active_and_launch(tmp_path):
    """Idle per-profile state.db generation is torn down; launch + shared + a recently-used profile
    are kept; the next ``acquire()`` reopens the idle one fresh (lazy reopen preserves function)."""
    home = tmp_path / "hermes"
    profiles = home / "profiles"
    old = profiles / "idle-profile"
    old.mkdir(parents=True)
    new = profiles / "active-profile"
    new.mkdir(parents=True)

    idle_db = registry.acquire(old / "state.db")
    active_db = registry.acquire(new / "state.db")
    launch_db = registry.acquire(home / "state.db")
    assert len(registry.live_shared_session_dbs()) >= 3

    # Age the idle profile's state.db to 1970 so a 1-second idle bound considers it idle; touch the
    # active profile to "now" so a 1-second bound keeps it. (No 15-min sleep in the test.)
    os.utime(old / "state.db", (0, 0))
    os.utime(new / "state.db")

    closed = registry.sweep_idle_under(
        profiles, idle_seconds=1.0,
        keep_paths=[home / "state.db", home / "shared-state.db"])
    assert closed == 1, f"expected exactly the idle profile to close, got {closed}"

    after = {id(d) for d in registry.live_shared_session_dbs()}
    assert id(idle_db) not in after, "idle profile generation must be torn down"
    assert id(active_db) in after, "recently-used profile must stay open"
    assert id(launch_db) in after, "launch store must stay open"

    # Function preserved: the next acquire() reopens the idle profile fresh.
    reopened = registry.acquire(old / "state.db")
    try:
        assert reopened is not None and reopened is not idle_db
        assert id(reopened) in {id(d) for d in registry.live_shared_session_dbs()}
    finally:
        registry.close_all()


def test_sweep_idle_under_noop_for_multi_hold_and_fresh(tmp_path):
    """A generation with more than one holder (genuinely in use) is never torn down even when its
    state.db is old; a fresh one is never touched; keep_paths protects its path."""
    home = tmp_path / "hermes2"
    profiles = home / "profiles"
    dbp = profiles / "held-profile"
    dbp.mkdir(parents=True)
    db1 = registry.acquire(dbp / "state.db")
    db2 = registry.acquire(dbp / "state.db")  # second holder -> refcount 2
    os.utime(dbp / "state.db", (0, 0))  # old mtime but multi-hold -> not ours to close

    closed = registry.sweep_idle_under(profiles, idle_seconds=1.0,
                                      keep_paths=[home / "state.db", home / "shared-state.db"])
    assert closed == 0, "multi-holder idle generation must not be force-closed"
    assert any(d for d in registry.live_shared_session_dbs())
    registry.release_or_close(db1)
    registry.release_or_close(db2)
    registry.close_all()


def test_sweep_under_logs_refcount_when_idle_generation_is_kept_open(tmp_path, caplog):
    """A served profile whose generation is pinned by MORE than one holder and sits idle is not
    force-closed (safety: tearing it down would invalidate the other holders' handle), but the
    sweep must still REPORT it at refcount at sweep time — the t_b85dc420 regression: a silent
    extra ``acquire()`` holder (never released) left every served profile's writer + WAL open
    forever with NO signal. Red before the diagnostic, green after (asserting the refcount log)."""
    home = tmp_path / "h"
    profiles = home / "profiles"
    dbp = profiles / "idle-held"
    dbp.mkdir(parents=True)
    registry.acquire(dbp / "state.db")     # store holder
    registry.acquire(dbp / "state.db")     # second persistent holder, never released
    old = time.time() - 1000
    os.utime(dbp / "state.db", (old, old))  # genuinely idle by mtime
    with caplog.at_level(logging.DEBUG, logger="hermes_state_registry"):
        closed = registry.sweep_idle_under(profiles, idle_seconds=1.0, keep_paths=[])
    assert closed == 0, "multi-holder idle generation must not be force-closed"
    assert any("refcount" in r.message and "state.db" in r.message
               for r in caplog.records), "sweep must report the refcount that keeps the idle gen open"
    registry.close_all()
