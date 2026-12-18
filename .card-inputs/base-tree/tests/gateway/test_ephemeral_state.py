"""Ephemeral presence markers live in RAM (owner's decision, 08.12).

The three gateway markers — ``dashboard_clients.heartbeat``, ``gateway.heartbeat``,
``gateway.lifecycle.json`` — are pure presence: a timestamp and "alive". Rewriting them on disk every
30s on an idle box is churn with no value, so they default to ``<runtime dir>/hermes-state``
(``/run/user/<uid>`` on Linux, a tmpfs) and fall back to ``<HERMES_HOME>/state``.

These tests exercise the real resolvers with a real temporary "runtime dir", not the live one.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

from gateway import ephemeral_state as eph


@pytest.fixture
def ram_env(tmp_path, monkeypatch):
    """A native-home process with an owned per-user runtime dir under tmp_path."""
    home = tmp_path / "hermes"
    home.mkdir()
    runtime = tmp_path / "run-user"
    runtime.mkdir()
    monkeypatch.delenv("HERMES_TEST_ISOLATION", raising=False)
    monkeypatch.delenv(eph.ENV_OVERRIDE, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(eph, "_native_home", lambda: home)
    monkeypatch.setattr(eph, "_config_override", lambda: "")
    return home, runtime


def test_markers_default_to_the_runtime_dir(ram_env):
    _home, runtime = ram_env
    expected = runtime / eph.RUNTIME_STATE_DIRNAME
    assert eph.state_dir() == expected
    assert eph.marker_path(eph.MARKER_GATEWAY_HEARTBEAT) == expected / "gateway.heartbeat"
    # The directory is materialized on demand (a fresh boot has no /run state).
    assert expected.is_dir()


def test_all_three_resolvers_point_into_ram(ram_env):
    from gateway.lifecycle_ledger import get_lifecycle_sentinel_path
    from gateway.scale_to_zero import dashboard_client_heartbeat_path
    from gateway.shutdown_watchdog import get_loop_heartbeat_path

    _home, runtime = ram_env
    base = runtime / eph.RUNTIME_STATE_DIRNAME
    assert get_loop_heartbeat_path() == base / "gateway.heartbeat"
    assert get_lifecycle_sentinel_path() == base / "gateway.lifecycle.json"
    assert dashboard_client_heartbeat_path() == base / "dashboard_clients.heartbeat"


def test_missing_runtime_dir_falls_back_to_disk(ram_env, monkeypatch):
    home, _runtime = ram_env
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(home.parent / "does-not-exist"))
    assert eph.state_dir() == home / "state"


def test_runtime_dir_of_another_user_is_refused(tmp_path, ram_env, monkeypatch):
    home, _runtime = ram_env
    foreign = tmp_path / "foreign-run"
    foreign.mkdir()
    real_stat = Path.stat

    def fake_stat(self, *a, **k):
        info = real_stat(self, *a, **k)
        if self == foreign:

            class _Info:
                st_uid = os.getuid() + 1  # pretend it belongs to root
                st_mode = info.st_mode

            return _Info()
        return info

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(foreign))
    monkeypatch.setattr(Path, "stat", fake_stat)
    assert eph.state_dir() == home / "state"


def test_uncreatable_runtime_dir_falls_back_to_disk(ram_env, monkeypatch):
    home, _runtime = ram_env

    def boom(self, *a, **k):
        raise PermissionError("read-only runtime")

    monkeypatch.setattr(Path, "mkdir", boom)
    assert eph.state_dir() == home / "state"


def test_env_override_wins_and_disk_value_restores_old_layout(ram_env, monkeypatch):
    home, runtime = ram_env
    monkeypatch.setenv(eph.ENV_OVERRIDE, "disk")
    assert eph.state_dir() == home / "state"

    custom = runtime / "custom-state"
    monkeypatch.setenv(eph.ENV_OVERRIDE, str(custom))
    assert eph.state_dir() == custom


def test_config_value_is_honoured_when_env_is_unset(ram_env, monkeypatch):
    _home, runtime = ram_env
    custom = runtime / "from-config"
    monkeypatch.setattr(eph, "_config_override", lambda: str(custom))
    assert eph.state_dir() == custom


def test_relative_config_value_is_ignored(ram_env, monkeypatch):
    _home, runtime = ram_env
    monkeypatch.setattr(eph, "_config_override", lambda: "relative/state")
    assert eph.state_dir() == runtime / eph.RUNTIME_STATE_DIRNAME


def test_test_isolation_forces_the_disk_layout(ram_env, monkeypatch):
    home, _runtime = ram_env
    monkeypatch.setenv("HERMES_TEST_ISOLATION", str(home))
    assert eph.state_dir() == home / "state"


def test_a_different_profile_home_gets_its_own_subdirectory(ram_env):
    """Two gateways on one host must not read each other's liveness markers."""
    home, runtime = ram_env
    other = home / "profiles" / "second"
    other.mkdir(parents=True)
    mine = eph.state_dir(home)
    theirs = eph.state_dir(other)
    assert mine != theirs
    assert theirs.parent == runtime / eph.RUNTIME_STATE_DIRNAME


def test_wipe_of_the_runtime_dir_is_self_healing(ram_env):
    """Acceptance criterion 7: the markers reappear after /run is cleared."""
    from gateway.shutdown_watchdog import get_loop_heartbeat_path, write_loop_heartbeat

    _home, runtime = ram_env
    write_loop_heartbeat(home=None)
    heartbeat = get_loop_heartbeat_path()
    assert heartbeat.exists()
    shutil.rmtree(runtime / eph.RUNTIME_STATE_DIRNAME)
    assert not heartbeat.exists()
    write_loop_heartbeat(home=None)
    assert get_loop_heartbeat_path().exists()


def test_lifecycle_sentinel_is_recreated_after_the_runtime_dir_is_cleared(ram_env):
    from gateway.lifecycle_ledger import get_lifecycle_sentinel_path, mark_exited, record_startup

    _home, runtime = ram_env
    record_startup(home=None)
    sentinel = get_lifecycle_sentinel_path()
    assert sentinel.exists()
    shutil.rmtree(runtime / eph.RUNTIME_STATE_DIRNAME)
    assert not sentinel.exists()
    # A cleared sentinel reads as "no previous life": a clean boot, never an error.
    assert record_startup(home=None) is None
    assert get_lifecycle_sentinel_path().exists()
    mark_exited(0, reason="graceful_shutdown")


def test_idle_system_does_not_touch_the_disk_marker(ram_env):
    """Acceptance criterion 6: with the markers in RAM, ``<HERMES_HOME>/state`` stays quiet."""
    from gateway.scale_to_zero import touch_dashboard_client_heartbeat

    home, runtime = ram_env
    disk_marker = home / "state" / "dashboard_clients.heartbeat"
    started = time.time()
    for _ in range(3):
        assert touch_dashboard_client_heartbeat() is True
    assert time.time() - started < 5
    assert not disk_marker.exists()
    assert (runtime / eph.RUNTIME_STATE_DIRNAME / "dashboard_clients.heartbeat").exists()


def test_marker_presence_is_still_read_by_the_idle_check(ram_env):
    """The panel's client is still seen: the RAM marker drives the same mtime read."""
    from gateway.scale_to_zero import dashboard_client_last_seen, touch_dashboard_client_heartbeat

    touch_dashboard_client_heartbeat()
    seen = dashboard_client_last_seen()
    assert seen is not None and abs(seen - time.time()) < 5
