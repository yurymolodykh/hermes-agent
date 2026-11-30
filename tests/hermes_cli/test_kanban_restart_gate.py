"""Restart-gate contract: config keys, the ONE dispatch-pause state, and obligation coverage.

The gateway pauses NEW kanban dispatch while it restarts so ``running`` can fall instead of
being refilled during the drain. The pause is published once (``gateway/restart.py``) and read
by the dispatcher's dispatch path; these tests prove the two behaviours that matter — no card
is promoted to ``ready`` and none is claimed while paused — plus that the config keys exist
with their documented defaults and that no SECOND pause flag grew next to it.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

import pytest


@pytest.fixture()
def gate_home(monkeypatch, all_assignees_spawnable):
    """Fresh HERMES_HOME with a kanban DB; returns (home, kb) after a module purge."""
    home = tempfile.mkdtemp(prefix="kanban_restart_gate_test_")
    os.makedirs(os.path.join(home, "profiles", "alpha"), exist_ok=True)
    with open(os.path.join(home, "profiles", "alpha", "config.yaml"), "w") as fh:
        fh.write("{}\n")
    monkeypatch.setenv("HERMES_HOME", home)
    for mod in list(sys.modules.keys()):
        if mod.startswith(("hermes_cli", "hermes_state", "gateway")) or mod == "hermes_constants":
            del sys.modules[mod]
    from hermes_cli import kanban_db
    from hermes_cli import kanban_db_dispatch

    monkeypatch.setattr(kanban_db_dispatch, "_system_memory_sample", dict)
    yield home, kanban_db


def _fake_spawn(*args, **kwargs):
    return 12345


# ─── config ───

def test_defaults_document_the_gate():
    """The three keys exist in DEFAULT_CONFIG with the values the gate and PROGRESS.md cite."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    kanban = DEFAULT_CONFIG["kanban"]
    assert kanban["restart_gate_max_running"] == 1
    assert kanban["restart_gate_timeout"] == 480
    assert kanban["restart_gate_poll_interval"] == 5


def test_settings_clamp_poll_interval_to_five_seconds():
    """A slow poll would overshoot the ceiling by one interval, so it is clamped, not honoured."""
    from gateway.restart import RESTART_GATE_MAX_POLL_INTERVAL_S, restart_gate_settings

    assert RESTART_GATE_MAX_POLL_INTERVAL_S == 5.0
    assert restart_gate_settings({"kanban": {"restart_gate_poll_interval": 60}}).poll_interval_s == 5.0
    # 0 / negative / garbage would spin the gate: floored to a positive interval, never 0.
    for bad in (0, -3, "x", None):
        assert restart_gate_settings({"kanban": {"restart_gate_poll_interval": bad}}).poll_interval_s > 0


def test_settings_honour_zero_timeout_and_read_live_config(gate_home):
    """``0`` timeout is a deliberate disable (restart_after_turn_timeout semantics), not a default."""
    from gateway.restart import restart_gate_settings

    assert restart_gate_settings({"kanban": {"restart_gate_timeout": 0}}).timeout_s == 0.0
    assert restart_gate_settings({"kanban": {"restart_gate_timeout": "bogus"}}).timeout_s == 1800.0
    assert restart_gate_settings({"kanban": {"restart_gate_max_running": -5}}).max_running == 0
    live = restart_gate_settings()  # cfg=None -> load_config_readonly()
    assert live.poll_interval_s > 0 and live.timeout_s >= 0


# ─── the pause state: one state, read by the dispatcher ───

# ─── the gate may not outlive the worker's owner-silence patience ───

def test_default_gate_timeout_leaves_room_under_the_owner_silence_budget():
    """The gate holds the owner silent; a ceiling that reaches the worker's budget kills short runs.

    Live proof (30.11.2026, `t_01d4ea60`): gate ceiling 600 s == ``OWNER_WAIT_FLOOR_S`` 600 s, run
    2086 was 444 s old at SIGTERM and got ``owner_lost`` at exactly 600 s of silence instead of
    ``done``. The invariant is strict: the configured ceiling plus the restart reserve (stop + start
    + platform re-attach) must fit INSIDE the budget, with at least 60 s to spare.
    """
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    from hermes_cli.kanban_worker_client import owner_wait_seconds
    from gateway.restart import GATE_OWNER_RESTART_RESERVE_S

    gate = float(DEFAULT_CONFIG["kanban"]["restart_gate_timeout"])
    budget = owner_wait_seconds()
    assert GATE_OWNER_RESTART_RESERVE_S >= 60.0, "the reserve must cover a real restart"
    assert gate + GATE_OWNER_RESTART_RESERVE_S < budget, (
        f"restart_gate_timeout {gate}s + reserve {GATE_OWNER_RESTART_RESERVE_S}s must be strictly "
        f"below the owner-silence budget {budget}s, or the gate burns every short run's patience"
    )


def test_the_gate_cap_follows_the_owner_silence_budget():
    """One cap for every writer of the ceiling: config, the gate clamp and the generated unit."""
    from gateway.restart import GATE_OWNER_RESTART_RESERVE_S, gate_ceiling_cap_s
    from hermes_cli.kanban_worker_client import owner_wait_seconds

    assert gate_ceiling_cap_s() == owner_wait_seconds() - GATE_OWNER_RESTART_RESERVE_S


def test_a_tuned_owner_budget_moves_the_gate_cap(monkeypatch):
    """A larger ``HERMES_KANBAN_OWNER_WAIT_SECONDS`` buys the gate a larger cap, never the reverse."""
    from gateway.restart import GATE_OWNER_RESTART_RESERVE_S, gate_ceiling_cap_s

    monkeypatch.setenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", "900")
    assert gate_ceiling_cap_s() == 900.0 - GATE_OWNER_RESTART_RESERVE_S
    monkeypatch.setenv("HERMES_KANBAN_OWNER_WAIT_SECONDS", "60")
    # Below the floor the worker still waits 600 s, so the cap does not shrink under the floor.
    assert gate_ceiling_cap_s() == 600.0 - GATE_OWNER_RESTART_RESERVE_S


def test_pause_state_round_trips_and_is_live_only(gate_home):
    """Engage → paused; disengage → not paused; a dead pid or another epoch reads as not paused."""
    from gateway import restart as gr

    home = gate_home[0]
    assert gr.restart_gate_paused(home=home) is False
    gr.engage_restart_gate(reason="restart", home=home)
    assert gr.restart_gate_paused(home=home) is True
    assert gr.read_restart_gate(home=home)["reason"] == "restart"
    assert gr.disengage_restart_gate(home=home) is True
    assert gr.restart_gate_paused(home=home) is False
    assert gr.disengage_restart_gate(home=home) is False  # idempotent

    # A marker left by a killed gateway must never wedge dispatch forever.
    gr.engage_restart_gate(home=home)
    body = gr.read_restart_gate(home=home)
    dead = dict(body, pid=_IMPOSSIBLE_PID)
    import json

    gr.restart_gate_path(home).write_text(json.dumps(dead), encoding="utf-8")
    assert gr.restart_gate_paused(home=home) is False


_IMPOSSIBLE_PID = 2 ** 31 - 2


def test_foreign_instantiation_epoch_drops_the_pause(gate_home):
    """A durable home that outlived a container restart must not keep dispatch paused."""
    import json

    from gateway import restart as gr

    home = gate_home[0]
    gr.engage_restart_gate(home=home)
    body = gr.read_restart_gate(home=home)
    body["epoch"] = "other-boot:1"
    gr.restart_gate_path(home).write_text(json.dumps(body), encoding="utf-8")
    assert gr.restart_gate_paused(home=home) is False


def test_dispatcher_promotes_and_claims_while_unpaused(gate_home):
    """Baseline: with no marker the tick promotes todo→ready and spawns the card."""
    home, kb = gate_home
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    with kbc.connect_closing() as conn:
        kb.create_board(slug="default", name="Test")
        task_id = kb.create_task(conn, title="gate open", assignee="alpha")
    with kbc.connect_closing() as conn:
        res = kbd.dispatch_once(conn, spawn_fn=_fake_spawn, dry_run=True)
    assert res.paused is None
    assert [s[0] for s in res.spawned] == [task_id]


def test_dispatcher_holds_promotions_and_claims_while_paused(gate_home):
    """THE contract: while the gate is engaged nothing is promoted to ready or claimed."""
    from gateway.restart import disengage_restart_gate, engage_restart_gate

    home, kb = gate_home
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    with kbc.connect_closing() as conn:
        kb.create_board(slug="default", name="Test")
        held_id = kb.create_task(conn, title="held", assignee="alpha")
    engage_restart_gate(reason="restart", home=home)
    try:
        with kbc.connect_closing() as conn:
            res = kbd.dispatch_once(conn, spawn_fn=_fake_spawn, dry_run=True)
        assert res.paused == "restart_gate"
        assert res.spawned == []
        with kbc.connect_closing() as conn:
            row = conn.execute(
                "SELECT status, claim_lock FROM tasks WHERE id = ?", (held_id,)).fetchone()
        # never claimed: the card is still unclaimed work, not a running worker
        assert row[1] is None
        assert row[0] in {"ready", "todo"}

        # The pause is a HOLD, not a fault: it must not arm the "dispatcher stuck" warning.
        assert kbd.capacity_bound([res]) is False
        assert "paused:restart_gate" in kbd.describe_suppression([res])
    finally:
        disengage_restart_gate(home=home)

    # Releasing the gate lets the same card through on the very next tick.
    with kbc.connect_closing() as conn:
        res = kbd.dispatch_once(conn, spawn_fn=_fake_spawn, dry_run=True)
    assert res.paused is None
    assert [s[0] for s in res.spawned] == [held_id]


def test_running_workers_survive_the_pause(gate_home):
    """Already-running workers keep their claims: the gate only stops NEW work entering."""
    from gateway.restart import disengage_restart_gate, engage_restart_gate

    home, kb = gate_home
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd

    with kbc.connect_closing() as conn:
        kb.create_board(slug="default", name="Test")
        live_id = kb.create_task(conn, title="live", assignee="alpha")
    with kbc.connect_closing() as conn:
        kbd.dispatch_once(conn, spawn_fn=_fake_spawn)
        before = conn.execute(
            "SELECT status, claim_lock FROM tasks WHERE id = ?", (live_id,)).fetchone()
    assert before[0] == "running", before

    engage_restart_gate(reason="restart", home=home)
    try:
        with kbc.connect_closing() as conn:
            res = kbd.dispatch_once(conn, spawn_fn=_fake_spawn)
        with kbc.connect_closing() as conn:
            after = conn.execute(
                "SELECT status, claim_lock FROM tasks WHERE id = ?", (live_id,)).fetchone()
        assert res.spawned == []
        assert after[0] == "running"
        assert after[1] == before[1]  # claim untouched
    finally:
        disengage_restart_gate(home=home)


def test_watcher_predicate_consults_the_same_state(gate_home):
    """The embedded watcher's existing predicate answers from the one marker, not a second flag."""
    from gateway.kanban_watchers_common import _kanban_dispatch_allowed
    from gateway.restart import disengage_restart_gate, engage_restart_gate

    home = gate_home[0]
    assert _kanban_dispatch_allowed() is True
    engage_restart_gate(home=home)
    try:
        assert _kanban_dispatch_allowed() is False
    finally:
        disengage_restart_gate(home=home)
    assert _kanban_dispatch_allowed() is True


def test_no_parallel_pause_flag_exists():
    """Guard against a second pause flag sneaking in beside the restart gate.

    The task forbids a parallel flag: the gate reuses the one dispatch-pause state. If a later
    change adds ``dispatch_pause``/``dispatch_paused``/``pause_dispatch``/``gate_active``, the
    dispatcher would have two sources of truth and one of them would be forgotten.
    """
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    banned = ("dispatch_pause", "pause_dispatch", "dispatch_paused", "gate_active")
    hits = []
    for dirpath, _dirnames, filenames in os.walk(root):
        if "/tests" in dirpath or dirpath.endswith("/tests") or "/.git" in dirpath:
            continue
        for name in filenames:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            hits.extend(f"{path}: {token}" for token in banned if token in text)
    assert hits == []


# ─── host obligation coverage ───

def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


@pytest.fixture()
def obligation_repo(tmp_path):
    """A repo with HEAD, its parent, and an UNRELATED branch commit (the origin/main case)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("2\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "child")
    child = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "--orphan", "other")
    (repo / "b.txt").write_text("other\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "unrelated")
    foreign = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    return repo, {"base": base, "child": child, "foreign": foreign}


def test_obligation_unarmed_is_satisfied(monkeypatch):
    """No armed record → nothing owed → the restart may proceed."""
    from gateway import restart as gr

    monkeypatch.setattr(gr, "obligation_coverage",
                        gr.obligation_coverage.__wrapped__ if hasattr(gr.obligation_coverage, "__wrapped__")
                        else gr.obligation_coverage)
    import hermes_cli.update_host_obligation as uho

    monkeypatch.setattr(uho, "read_host_obligation", lambda: None)
    assert gr.obligation_coverage("abc1234").satisfied is True


def test_obligation_satisfied_by_descendant_and_by_equality(obligation_repo, monkeypatch):
    """Coverage is 'equal to OR descended from expected_sha' — the whole point of the fix."""
    import hermes_cli.update_host_obligation as uho

    from gateway import restart as gr

    repo, shas = obligation_repo
    expected = shas["base"]
    monkeypatch.setattr(uho, "read_host_obligation", lambda: {"expected_sha": expected})

    equal = gr.obligation_coverage(expected, repo=repo)
    assert equal.satisfied is True and "equals" in equal.detail

    descendant = gr.obligation_coverage(shas["child"], repo=repo)
    assert descendant.satisfied is True and "descends" in descendant.detail
    assert descendant.expected_sha == expected and descendant.serviced_sha == shas["child"]


def test_obligation_unsatisfiable_is_refused_with_both_shas(obligation_repo, monkeypatch):
    """The origin/main case: expected_sha is not in this branch → refuse, and say which shas."""
    import hermes_cli.update_host_obligation as uho

    from gateway import restart as gr

    repo, shas = obligation_repo
    monkeypatch.setattr(uho, "read_host_obligation", lambda: {"expected_sha": shas["foreign"]})

    cov = gr.obligation_coverage(shas["child"], repo=repo)
    assert cov.satisfied is False
    assert shas["foreign"][:12] in cov.detail and shas["child"][:12] in cov.detail
    assert "does not descend" in cov.detail


def test_obligation_is_read_only(obligation_repo, monkeypatch):
    """The gate must never discharge the record: only the update procedure clears it."""
    import hermes_cli.update_host_obligation as uho

    from gateway import restart as gr

    repo, shas = obligation_repo
    record = {"expected_sha": shas["foreign"], "owners": ["default"]}
    calls = []

    def _read():
        calls.append(1)
        return dict(record)

    monkeypatch.setattr(uho, "read_host_obligation", _read)

    gr.obligation_coverage(shas["child"], repo=repo)
    assert calls  # it did read
    assert record == {"expected_sha": shas["foreign"], "owners": ["default"]}
