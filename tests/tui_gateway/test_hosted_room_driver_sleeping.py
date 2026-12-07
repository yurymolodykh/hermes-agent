"""Tests for the housing-driver "sleeping rooms" activity gating (t_ae8778f1).

A worker thread is only held for an *active* room: one with a live task, one woken recently, or one
the activity provider reports active; otherwise the room sleeps (no thread) and its profile stays in
place. Activity-state read failures must fail open (the room stays active) so sleep never drops a
message. The idle sentinel logs sleep/work/threads plus a separate wake-by-message tally.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway import hosted_room_driver as state
from gateway import hosted_rooms
from tui_gateway.hosted_room_driver import HostedRoomBinding, HostedRoomRuntime


ROOM_ID = "room-sleep"
ACTIVE_ID = "room-active"
BINDING = HostedRoomBinding(room_id=ROOM_ID, gateway_id="gateway-a", authority_epoch=1)
ACTIVE_BINDING = HostedRoomBinding(room_id=ACTIVE_ID, gateway_id="gateway-a", authority_epoch=1)
PROFILE = "ops"


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    hosted_rooms.create_room(
        path,
        room_id=ROOM_ID,
        name="Sleep room",
        members=[{"profile": PROFILE, "handle": PROFILE}],
        authority_gateway_id=BINDING.gateway_id,
        now=time.time(),
    )
    return path


def _runtime(db, *, room_activity=None, bindings=(BINDING,), poll_interval_seconds=0.005, **kwargs):
    return HostedRoomRuntime(
        db_path=db,
        rooms=bindings,
        room_activity=room_activity,
        turn_lock=SimpleNamespace(  # noop turn lock
            __call__=lambda profile: _noop_cm()),
        transport_resolver=lambda binding, task: _NoopRPC(),
        poll_interval_seconds=poll_interval_seconds,
        lease_ttl_seconds=kwargs.pop("lease_ttl_seconds", 0.4),
        **kwargs,
    )


class _NoopCM:
    def __enter__(self): return None
    def __exit__(self, *exc): return False


def _noop_cm():
    return _NoopCM()


class _NoopRPC:
    """Tiny session adapter for rooms whose worker only needs to be *spawned* (no real turn)."""

    def __getattr__(self, name):
        return lambda **kw: {}


def _wait_for(predicate, *, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not reached before timeout")


def _spawned_ids(runtime) -> set[str]:
    return set(runtime._room_threads)


def _admit(db, room_id: str) -> state.TaskIdentity:
    identity = state.TaskIdentity(room_id, "task-1", "thread-1", "turn-1")
    state.admit_task(
        db, identity,
        payload={"target_profile": PROFILE, "prompt": "inspect", "source_event_seq": 1},
        clock=time.time)
    return identity


def test_sleeping_room_does_not_spawn_a_thread(db):
    """Acceptance: a room with no live task, no recent wake and no provider activity -> no thread."""
    runtime = _runtime(db, room_activity=lambda room_id: False)
    try:
        runtime.start()
        time.sleep(0.05)  # several idle cycles
        assert runtime._room_threads == {}
    finally:
        runtime.stop(timeout=5.0)


def test_wake_spawns_a_thread(db):
    """Acceptance: wakeup(room_id) raises the room's thread even with no live task yet."""
    runtime = _runtime(db, room_activity=lambda room_id: False)
    try:
        runtime.wakeup(room_id=ROOM_ID, from_message=True)
        runtime.start()
        _wait_for(lambda: ROOM_ID in _spawned_ids(runtime))
        assert runtime._wake_by_message == 1
    finally:
        runtime.stop(timeout=5.0)


def test_live_task_holds_the_room_active(db):
    """Acceptance: a live (queued) task keeps the room active even when provider reports idle."""
    _admit(db, ROOM_ID)
    runtime = _runtime(db, room_activity=lambda room_id: False)
    try:
        runtime.start()
        _wait_for(lambda: ROOM_ID in _spawned_ids(runtime))
        assert state.get_task(db, state.TaskIdentity(ROOM_ID, "task-1", "thread-1", "turn-1"))
    finally:
        runtime.stop(timeout=5.0)


def test_activity_state_unavailable_keeps_room_active(db):
    """Acceptance: a raising activity provider must NOT put the room to sleep (fail-open)."""
    # A raising provider means activity state is unavailable; the room must still be serviced.
    runtime = _runtime(db, room_activity=lambda room_id: (_ for _ in ()).throw(RuntimeError("db busy")))
    try:
        runtime.start()
        _wait_for(lambda: ROOM_ID in _spawned_ids(runtime))
    finally:
        runtime.stop(timeout=5.0)


def test_idle_sentinel_logs_sleep_work_and_wake_by_message(db, caplog):
    """Requirement 3: sentinel emits sleep/work/threads plus a wake-by-message tally."""
    import logging
    with caplog.at_level(logging.INFO, logger="tui_gateway.hosted_room_driver"):
        runtime = _runtime(db, room_activity=lambda room_id: False)
        try:
            runtime._wake_by_message = 3
            runtime._sleep_sentinel_log(now=time.time())
        finally:
            runtime.stop(timeout=5.0)
    sleep_line = next(
        (r.getMessage() for r in caplog.records
         if "hosted-room sleep sentinel" in r.getMessage()), None)
    wake_line = next(
        (r.getMessage() for r in caplog.records
         if r.getMessage().startswith("hosted-room wake-by-message")), None)
    assert sleep_line is not None and "sleep=" in sleep_line and "threads=" in sleep_line
    assert wake_line is not None and "total=3" in wake_line
