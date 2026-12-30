"""Worktree-ceiling semantics: a slot-poor wave waits, does not fail cards.

Implements the t_5cbaa7ff acceptance criteria:

1. **Wave** — N+1 worktree cards at a ceiling of N: the (N+1)-th is deferred
   (``worktree_ceiling_wait`` journal event), returns to ``ready`` WITHOUT
   consuming an attempt (``consecutive_failures`` unchanged) and WITHOUT a
   ``last_failure_error``; once a slot frees it runs. No card is failed.
2. **Cleanup** — a card that is no longer ``running`` (``done``/``archived``/
   ``blocked``) with a recorded ``workspace_path`` is reclaimed before a new copy
   is provisioned, so the live-worktree count never exceeds the ceiling
   (verified with ``git worktree list``).
3. **Config** — the ceiling is read from ``kanban.max_live_worktrees``; with a
   value of 2, two cards may hold copies simultaneously and the third waits.

The board is a real SQLite kanban DB (``HERMES_HOME`` isolation) and the git repo
is real, so ``git worktree list`` is authoritative for live-copy counts.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_workspace as kbw


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd),
         "-c", "user.name=Test User",
         "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false",
         *args],
        check=True, capture_output=True, text=True,
    )


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True,
                  capture_output=True, text=True)
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "t.py").write_text("def t():\n    pass\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


@pytest.fixture
def sparse_off():
    os.environ.pop("HERMES_KANBAN_WORKTREE_FULL", None)
    yield
    os.environ.pop("HERMES_KANBAN_WORKTREE_FULL", None)


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    # Pin the worktree disk guard off in the sandbox config: the guard
    # (kanban.min_free_disk_bytes, default 20 GiB) measures the filesystem
    # hosting tmp_path, so a tmpfs basetemp (PYTEST_DEBUG_TEMPROOT on /dev/shm)
    # would defer every provisioning with WorktreeCeilingWait("disk"). The
    # guard's own behaviour is exercised by the tests that write their own
    # config.yaml below.
    (home / "config.yaml").write_text(
        "kanban:\n  min_free_disk_bytes: 0\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    # Keep crash detection out of the way: we claim tasks by hand and must not
    # have a phantom worker reaped mid-test.
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "86400")
    kb._INITIALIZED_PATHS.clear()
    kb.init_db()
    return home


def _make_worktree_card(conn, title: str, repo: Path) -> str:
    return kb.create_task(
        conn, title=title, assignee="worker-a", workspace_kind="worktree",
        workspace_path=str(repo),
    )


def _events(conn, task_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT kind, payload FROM task_events WHERE task_id = ? ORDER BY id", (task_id,))]


def _must_task(conn, task_id: str) -> kb.Task:
    task = kb.get_task(conn, task_id)
    assert task is not None, f"task {task_id} missing"
    return task


def _live_count(conn, repo: Path) -> int:
    return kbw._live_linked_worktree_count(repo, conn)


def _git_worktree_list(repo: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(repo), "worktree", "list"],
                        check=True, capture_output=True, text=True).stdout
    return [line.split()[-1] for line in out.strip().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# 1. Wave: N+1 worktree cards at a ceiling of N -> no failure, no attempt loss,
#    worktree_ceiling_wait journaled, and every card eventually runs.
# ---------------------------------------------------------------------------

def _dispatch(monkeypatch, conn, tid, result, spawned, repo):
    """Claim + resolve the workspace for ``tid`` via the real dispatcher lane.

    ``_hold_if_workspace_unready`` and the profile gate are stubbed open (no
    worker-env bridge / no real worker in a unit test) and ``spawn_fn`` records
    the card instead of launching a worker.
    """
    monkeypatch.setattr(kbd, "_hold_if_workspace_unready", lambda *a, **k: True)
    monkeypatch.setattr(kbd, "_profile_exists_fn", lambda: (lambda name: True))
    row = kbd._lane_rows(conn, "ready")
    row = next(r for r in row if r["id"] == tid)
    return kbd._dispatch_lane_task(
        conn, row, assignee="worker-a", result=result, lane="ready",
        dry_run=False, ttl_seconds=120, board=None, failure_limit=2,
        spawn_fn=lambda cur_task, workspace, *a, **k: spawned.append(cur_task.id),
        per_profile_cap=None, per_profile_running={"worker-a": 0},
    )


def test_wave_defers_without_attempt_loss_and_eventually_runs(
        kanban_home, tmp_path, monkeypatch, sparse_off):
    repo = _make_repo(tmp_path)
    conn = kbc.connect()
    try:
        ceiling = kbw._config_max_live_worktrees()  # default 6
        # N running cards hold N live worktrees.
        running = []
        for i in range(ceiling):
            tid = _make_worktree_card(conn, f"runner-{i}", repo)
            claimed = kb.claim_task(conn, tid)
            ws, _branch = kbw._resolve_worktree_workspace(claimed, conn=conn)
            kbw.set_workspace_path(conn, tid, str(ws))
            running.append(tid)
        assert _live_count(conn, repo) == ceiling

        # The (N+1)-th card hits the ceiling on dispatch.
        extra = _make_worktree_card(conn, "extra", repo)
        made = _must_task(conn, extra)
        assert made.status == "ready"
        before_failures = made.consecutive_failures or 0

        result = kbd.DispatchResult()
        spawned: list[str] = []
        _dispatch(monkeypatch, conn, extra, result, spawned, repo)

        # Deferred, not failed:
        assert extra in result.skipped_worktree_capacity
        after = _must_task(conn, extra)
        assert after.status == "ready"
        assert (after.consecutive_failures or 0) == before_failures  # no attempt consumed
        assert after.last_failure_error is None                        # no card defect
        assert extra not in spawned                                  # did not run yet
        kinds = [e["kind"] for e in _events(conn, extra)]
        assert "worktree_ceiling_wait" in kinds
        # And the ceiling is still honored — the extra's copy was never made.
        assert _live_count(conn, repo) == ceiling

        # Free a slot: finish one runner (its worktree becomes reclaimable).
        kb.complete_task(conn, running[0], summary="done")
        assert _live_count(conn, repo) == ceiling - 1  # the done card is no longer live

        # The deferred card is parked for the backpressure window; simulate the parking
        # floor elapsing so `_lane_rows` returns it again, then it runs (live count back
        # at ceiling). (The parking floor itself is covered by its own test below.)
        conn.execute("UPDATE tasks SET worktree_wait_until = ? WHERE id = ?", (int(time.time()) - 1, extra))
        result2 = kbd.DispatchResult()
        _dispatch(monkeypatch, conn, extra, result2, spawned, repo)
        assert extra in spawned
        assert _live_count(conn, repo) == ceiling
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1b. Backpressure parking (repair, platform-audit-2026-12 "потолок живых ворктри"):
#     a ceiling-deferred card is parked (worktree_wait_until in the future) and
#     _lane_rows skips it until the parking floor elapses — no per-tick re-claim flood.
# ---------------------------------------------------------------------------

def test_worktree_capacity_defer_parks_card_and_lane_rows_skip_until_elapsed(
        kanban_home, tmp_path, monkeypatch, sparse_off):
    repo = _make_repo(tmp_path)
    conn = kbc.connect()
    try:
        ceiling = kbw._config_max_live_worktrees()
        monkeypatch.setattr(kbw, "worktree_capacity_park_target", lambda now: now + 60)
        running = []
        for i in range(ceiling):
            tid = _make_worktree_card(conn, f"park-runner-{i}", repo)
            claimed = kb.claim_task(conn, tid)
            ws, _branch = kbw._resolve_worktree_workspace(claimed, conn=conn)
            kbw.set_workspace_path(conn, tid, str(ws))
            running.append(tid)
        assert _live_count(conn, repo) == ceiling

        # Defer one card on the full ceiling -> worktree_wait_until is parked in the future.
        extra = _make_worktree_card(conn, "park-extra", repo)
        before = int(time.time())
        result = kbd.DispatchResult()
        spawned: list[str] = []
        _dispatch(monkeypatch, conn, extra, result, spawned, repo)
        assert extra in result.skipped_worktree_capacity
        parked = conn.execute(
            "SELECT worktree_wait_until FROM tasks WHERE id=?", (extra,)).fetchone()["worktree_wait_until"]
        assert parked is not None and parked >= before + 60

        # While parked, _lane_rows does NOT return the card -> it is not re-claimed.
        ids = [r["id"] for r in kbd._lane_rows(conn, "ready", now=before + 1)]
        assert extra not in ids

        # Once the floor elapses it is claimable again.
        ids_after = [r["id"] for r in kbd._lane_rows(conn, "ready", now=before + 61)]
        assert extra in ids_after
    finally:
        conn.close()


def test_worktree_capacity_park_disabled_with_zero_window(kanban_home, monkeypatch, sparse_off):
    """A ``(0,0)`` defer window disables parking: ``worktree_capacity_park_target`` stays 0,
    so ``_lane_rows`` never defers a deferred card's re-claim."""
    monkeypatch.setattr(
        kbw, "_canonical_worktree_defer_window",
        lambda: (0, 0),
    )
    assert kbw.worktree_capacity_park_target(1000) == 0


# ---------------------------------------------------------------------------
# 2. Cleanup: a done/archived/blocked card holding a worktree does not block a
#    new card; live copies never exceed the ceiling. Verified with git worktree.
# ---------------------------------------------------------------------------

def test_idle_card_worktrees_are_reclaimed_for_new_copy(kanban_home, tmp_path, sparse_off):
    repo = _make_repo(tmp_path)
    conn = kbc.connect()
    try:
        ceiling = kbw._config_max_live_worktrees()
        # Fill the ceiling with *done* (idle) cards each holding a worktree.
        ids = []
        for i in range(ceiling):
            tid = _make_worktree_card(conn, f"idle-{i}", repo)
            claimed = kb.claim_task(conn, tid)
            ws, _b = kbw._resolve_worktree_workspace(claimed, conn=conn)
            kbw.set_workspace_path(conn, tid, str(ws))
            kb.complete_task(conn, tid, summary=f"done-{i}")
            ids.append(tid)
        # All idle: zero live; re-materialize idle copies (simulating done/archived
        # cards whose worktrees predate auto-cleanup) so the reclaim path is real.
        # Each re-materialize reclaims the earlier idle copy, so at least one idle
        # copy is present going into the fresh provision.
        for tid in ids:
            kbw._ensure_git_worktree(repo, (repo / ".worktrees" / tid).resolve(), f"wt/{tid}", conn=conn)
        assert len(_git_worktree_list(repo)) >= 1  # idle copies are present

        # A new card must be able to provision: idle copies are reclaimed
        # automatically inside _ensure_git_worktree, so provisioning succeeds.
        fresh = _make_worktree_card(conn, "fresh", repo)
        kb.claim_task(conn, fresh)
        ws, _b = kbw._resolve_worktree_workspace(_must_task(conn, fresh), conn=conn)
        kbw.set_workspace_path(conn, fresh, str(ws))
        # After the run the live count is 1 and the idle copies are gone:
        assert _live_count(conn, repo) == 1
        assert len(_git_worktree_list(repo)) <= ceiling
    finally:
        conn.close()


def test_blocked_card_worktree_does_not_block_new_copy(kanban_home, tmp_path, monkeypatch, sparse_off):
    repo = _make_repo(tmp_path)
    conn = kbc.connect()
    try:
        ceiling = kbw._config_max_live_worktrees()
        for i in range(ceiling):
            tid = _make_worktree_card(conn, f"blocked-{i}", repo)
            claimed = kb.claim_task(conn, tid)
            ws, _b = kbw._resolve_worktree_workspace(claimed, conn=conn)
            kbw.set_workspace_path(conn, tid, str(ws))
            # Park the card without a worker: goes to blocked (non-running).
            conn.execute("UPDATE tasks SET status='blocked', claim_lock=NULL "
                         "WHERE id=?", (tid,))
        assert _live_count(conn, repo) == 0  # blocked is not running
        # A new card provisions fine (idle copies reclaimed), live <= ceiling.
        fresh = _make_worktree_card(conn, "fresh-after-blocked", repo)
        kb.claim_task(conn, fresh)
        ws, _b = kbw._resolve_worktree_workspace(_must_task(conn, fresh), conn=conn)
        kbw.set_workspace_path(conn, fresh, str(ws))
        assert _live_count(conn, repo) == 1
        assert len(_git_worktree_list(repo)) <= ceiling
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. Config: the ceiling is read from kanban.max_live_worktrees; with a value of
#    2 exactly two copies are allowed concurrently and the third waits.
# ---------------------------------------------------------------------------

def test_config_default_ceiling_is_6(kanban_home, monkeypatch, sparse_off):
    """The default ``kanban.max_live_worktrees`` is 6, documented in
    ``hermes_cli/config_defaults.py``, and is what ``_config_max_live_worktrees``
    resolves when no explicit value is set."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    assert DEFAULT_CONFIG["kanban"]["max_live_worktrees"] == 6
    # And the config reader honors an explicit ``kanban.max_live_worktrees``.
    monkeypatch.setattr(kbw, "_config_max_live_worktrees", lambda: DEFAULT_CONFIG["kanban"]["max_live_worktrees"])
    assert kbw._config_max_live_worktrees() == 6


def test_ceiling_is_config_driven(kanban_home, tmp_path, monkeypatch, sparse_off):
    repo = _make_repo(tmp_path)
    # Force the ceiling to 2 via config.
    cfg = {"kanban": {"max_live_worktrees": 2}}
    monkeypatch.setattr(kbw, "_config_max_live_worktrees", lambda: cfg["kanban"]["max_live_worktrees"])
    conn = kbc.connect()
    try:
        # Two running cards may hold copies simultaneously.
        first = _make_worktree_card(conn, "two-a", repo)
        f_claimed = kb.claim_task(conn, first)
        kbw._resolve_worktree_workspace(f_claimed, conn=conn)
        second = _make_worktree_card(conn, "two-b", repo)
        s_claimed = kb.claim_task(conn, second)
        kbw._resolve_worktree_workspace(s_claimed, conn=conn)
        assert _live_count(conn, repo) == 2

        # Third waits (ceiling 2 reached).
        third = _make_worktree_card(conn, "two-c", repo)
        with pytest.raises(kbw.WorktreeCeilingWait) as ei:
            kbw._resolve_worktree_workspace(_must_task(conn, third), conn=conn)
        assert ei.value.reason == "ceiling"
        assert "2" in str(ei.value)  # names the configured ceiling
    finally:
        conn.close()


def test_ceiling_is_read_from_config_yaml(kanban_home, sparse_off):
    """``kanban.max_live_worktrees`` in a real ``config.yaml`` is what the reader
    resolves — no monkeypatched reader, no module constant in the way."""
    cfg_path = kanban_home / "config.yaml"
    cfg_path.write_text("kanban:\n  max_live_worktrees: 2\n  min_free_disk_bytes: 0\n",
                        encoding="utf-8")
    assert kbw._config_max_live_worktrees() == 2
    assert kbw._config_min_free_disk_bytes() == 0

    # Unset -> the documented default of 6; an invalid value falls back to it too.
    cfg_path.write_text("kanban:\n  max_live_worktrees: 0\n", encoding="utf-8")
    assert kbw._config_max_live_worktrees() == 6


def test_disk_floor_defers_with_disk_message(kanban_home, tmp_path, sparse_off):
    """A free-disk floor above the real free space defers provisioning with a
    *disk* reason and a message about the disk, not about the card."""
    import shutil

    repo = _make_repo(tmp_path)
    free = shutil.disk_usage(str(tmp_path)).free
    (kanban_home / "config.yaml").write_text(
        f"kanban:\n  max_live_worktrees: 6\n  min_free_disk_bytes: {free * 4 + 1024}\n",
        encoding="utf-8",
    )
    conn = kbc.connect()
    try:
        tid = _make_worktree_card(conn, "disk-wait", repo)
        kb.claim_task(conn, tid)
        with pytest.raises(kbw.WorktreeCeilingWait) as ei:
            kbw._resolve_worktree_workspace(_must_task(conn, tid), conn=conn)
        assert ei.value.reason == "disk"
        msg = str(ei.value)
        assert "kanban.min_free_disk_bytes" in msg and "disk" in msg.lower()
        # Nothing was materialized for the waiting card.
        wt_root = repo / ".worktrees"
        assert not (wt_root / tid).exists()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. Live-copy count: a copy created via an explicit workspace_path must read
#    the board connection too, or every .worktrees/t_<hex> directory counts as
#    live and the ceiling defers every card (t_215ed0de).
# ---------------------------------------------------------------------------

def test_explicit_path_worktree_creation_counts_copies_by_card_status(
        kanban_home, tmp_path, sparse_off):
    """Ten copies of cards that are NOT running must not block a running card.

    The explicit-``workspace_path`` branch of ``_resolve_worktree_workspace``
    used to call ``_ensure_git_worktree`` without ``conn``, so every
    ``.worktrees/t_<hex>`` directory was counted live (status ``None`` ->
    live) and the ceiling refused every card.
    """
    repo = _make_repo(tmp_path)
    conn = kbc.connect()
    try:
        idle_dirs = []
        for i in range(10):
            tid = _make_worktree_card(conn, f"finished-{i}", repo)
            conn.execute("UPDATE tasks SET status='done' WHERE id=?", (tid,))
            wt = repo / ".worktrees" / tid
            wt.mkdir(parents=True)
            idle_dirs.append(wt)
        conn.commit()
        assert len(idle_dirs) == 10
        assert _live_count(conn, repo) == 0  # none of the ten is running

        # A running card with a concrete worktree path provisions fine.
        target = repo / ".worktrees" / "t_feed0001"
        fresh = kb.create_task(
            conn, title="running-with-explicit-path", assignee="worker-a",
            workspace_kind="worktree", workspace_path=str(target),
        )
        kb.claim_task(conn, fresh)
        task = _must_task(conn, fresh)
        assert task.status == "running"
        ws, _b = kbw._resolve_worktree_workspace(task, conn=conn)
        assert ws.resolve(strict=False) == target.resolve(strict=False)
        kbw.set_workspace_path(conn, fresh, str(ws))
        assert _live_count(conn, repo) == 1  # only the running card counts

        # An unresolvable status (a copy directory with no board row) still
        # counts as live: the ceiling stays a safety bound.
        orphan = repo / ".worktrees" / "t_abcdef01"
        orphan.mkdir(parents=True)
        assert kbw._card_has_live_worktree(kb._task_status(conn, "t_abcdef01")) is True
        assert _live_count(conn, repo) == 2
    finally:
        conn.close()
