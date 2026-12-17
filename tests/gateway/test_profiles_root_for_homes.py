"""``gateway.run._profiles_root_for`` and ``_housekeeping_session_db_idle_sweep`` for a multiplexed
gateway whose ``default`` home is the hermes root.

t_99681bdc: ``_profiles_root_for`` collected ``home.parent`` of EVERY served home and demanded a
single shared parent. A multiplexed gateway serves default at the hermes root (``<root>``) plus each
named profile at ``<root>/profiles/<name>``, so their parents differ (``<root>'s parent`` and
``<root>/profiles``) and it returned None → the idle registry sweep never ran, leaving 614
``profiles/*/state.db`` descriptors open forever. The fix returns the ONE ``profiles`` directory
shared by all NAMED homes even when the default home is that directory or its parent.
"""

import logging

from gateway import run


class _Store:
    _db_handle_cache = None


class _Config:
    def __init__(self, homes):
        self._runtime_profile_homes = homes


class _Runner:
    def __init__(self, homes):
        self.sweep_idle_session_db_handles = lambda _sec: None
        self.session_store = _Store()
        self.config = _Config(homes)


def test_profiles_root_for_multiplex_default_home_is_container():
    """default home is the hermes root itself; named homes live under <root>/profiles → returns
    <root>/profiles, not None (red before the fix)."""
    from gateway.run import _profiles_root_for

    root = __import__("pathlib").Path("/home/hermes/.hermes")
    homes = [("default", root)] + [(f"p{i:02d}", root / "profiles" / f"p{i:02d}") for i in range(50)]
    assert _profiles_root_for(homes) == root / "profiles"


def test_profiles_root_for_all_named_under_one_profiles_dir():
    """Every home already a ``profiles/<name>`` entry keeps prior behaviour: the shared parent."""
    from gateway.run import _profiles_root_for
    from pathlib import Path

    profiles = Path("/home/hermes/.hermes/profiles")
    homes = [("default", profiles / "default"), ("a", profiles / "a"), ("b", profiles / "b")]
    assert _profiles_root_for(homes) == profiles


def test_profiles_root_for_lone_default_root_home_falls_back():
    """Single default-home gateway (no named profiles) keeps prior behaviour: its single parent."""
    from gateway.run import _profiles_root_for
    from pathlib import Path

    assert _profiles_root_for([("default", Path("/home/hermes/.hermes"))]) == Path("/home/hermes")


def test_housekeeping_sweep_reaches_sweep_idle_under_default_root_home(monkeypatch):
    """The housekeeping sweep reaches ``sweep_idle_under`` with the profiles root, not short-circuiting
    on ``_profiles_root_for -> None`` (red before the fix). The body binds ``sweep_idle_under`` from
    its source module at call time, so the patch lands on ``hermes_state_registry``."""
    from pathlib import Path

    root = Path("/home/hermes/.hermes")
    calls = {}

    def fake_sweep_idle_under(directory, idle_seconds, keep_paths=None):
        calls["dir"] = str(directory)
        return 0

    monkeypatch.setattr("hermes_state_registry.sweep_idle_under", fake_sweep_idle_under)
    run._housekeeping_session_db_idle_sweep(_Runner([("default", root), ("a", root / "profiles" / "a")]))
    assert calls.get("dir") == str(root / "profiles"), (
        "sweep_idle_under must be invoked with the profiles root, not short-circuited")
