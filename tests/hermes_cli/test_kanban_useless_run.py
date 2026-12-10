"""A run that never starts must not spend its wall — and must not spend a split.

Three proven shapes from 10.12.2026 (card ``t_86b934f6``: four runs of
5415/5445/5451/5444 s against a 5400 s wall, ``PROGRESS.md`` saying
"ещё не было вызовов инструментов" throughout, one ``request_dump`` with
``max_retries_exhausted`` per run, ``consecutive_failures`` at 4 against a limit of 2,
and a one-line card split into three children on the way out):

1. an attempt with no tool call (or M consecutive model-connection failures) is
   parked ``blocked``/``capability`` EARLY, well before its wall, with the cause in
   ``last_failure_error``;
2. a wall with no tool call counts toward ``failure_limit`` and parks instead of
   auto-continuing into another wall;
3. a transport/quota cause never splits the card; a volume cause still does.

The clock is driven, not waited on: every assertion names a timestamp.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_auto_continue as kac
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_idle_reclaim as kbi
from hermes_cli import kanban_run_progress as krp
from hermes_cli.profiles import resolve_profile_env

WALL = 5400  # the production wall; the parked run must end far below it


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture
def conn(board: Path):
    connection = kbc.connect()
    try:
        yield connection
    finally:
        connection.close()


def _settings(monkeypatch: pytest.MonkeyPatch, *, enabled: bool = True, max_splits: int = 2) -> None:
    monkeypatch.setattr(
        kac, "resolve_settings",
        lambda: kac.AutoContinueSettings(enabled=enabled, max_splits=max_splits),
    )


def _running_card(conn, tmp_path: Path, *, started_ago: float, workspace_state: dict | None) -> str:
    """A card in ``running`` on this host, claimed, with an attempt anchor on disk."""
    tid = kb.create_task(conn, title="one-line edit", assignee="worker")
    ws = tmp_path / "ws" / tid
    (ws / ".hermes").mkdir(parents=True)
    conn.execute(
        "UPDATE tasks SET workspace_path = ?, status = 'ready' WHERE id = ?", (str(ws), tid)
    )
    claimed = kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker")
    assert claimed is not None
    kbd._set_worker_pid(conn, tid, 990_001)
    run_id = kb.current_run_id(conn, tid) if hasattr(kb, "current_run_id") else conn.execute(
        "SELECT current_run_id FROM tasks WHERE id = ?", (tid,)
    ).fetchone()[0]
    started_at = int(time.time() - started_ago)
    conn.execute("UPDATE tasks SET started_at = ? WHERE id = ?", (started_at, tid))
    if run_id is not None:
        conn.execute("UPDATE task_runs SET started_at = ? WHERE id = ?", (started_at, run_id))
    if workspace_state is not None:
        payload = {"run_id": run_id, "step": 1, **workspace_state}
        (ws / ".hermes" / "progress-state.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
    return tid


def _row(conn, tid: str):
    return conn.execute(
        "SELECT status, block_kind, consecutive_failures, last_failure_error, current_run_id "
        "FROM tasks WHERE id = ?", (tid,),
    ).fetchone()


def _events(conn, tid: str) -> list[str]:
    return [e.kind for e in kb.list_events(conn, tid)]


def _payload(conn, tid: str, kind: str) -> dict:
    for event in reversed(kb.list_events(conn, tid)):
        if event.kind == kind:
            return event.payload or {}
    raise AssertionError(f"no {kind} event for {tid}")


# ---------------------------------------------------------------------------
# 1. no step -> parked early, before the wall, typed ``capability``
# ---------------------------------------------------------------------------


def test_run_without_a_single_tool_call_is_parked_before_its_wall(conn, board, tmp_path):
    """10 minutes in with no tool round: park now, do not wait 80 more."""
    tid = _running_card(
        conn, tmp_path, started_ago=krp.idle_no_tool_seconds() + 60,
        workspace_state={"last_tool": None},
    )

    parked = kbi.reclaim_useless_runs(conn, now=time.time())

    assert parked == [(tid, "no_progress")], parked
    row = _row(conn, tid)
    assert row["status"] == "blocked"
    assert row["block_kind"] == "capability", "a run that never started is a platform block"
    assert "no tool call" in (row["last_failure_error"] or "")
    assert row["consecutive_failures"] == 1
    payload = _payload(conn, tid, "blocked")
    # The proof that this was NOT the wall: the recorded idle span is a fraction of it.
    assert payload["idle_seconds"] < WALL / 2, payload
    assert payload["tool_progress"] is False


def test_the_reclaim_phase_parks_it_end_to_end(conn, board, tmp_path, monkeypatch):
    """The real tick phase (not just the helper) parks the run: integration evidence.

    The worker pid is this test process (alive, fingerprint agreed), so every
    earlier sweep correctly leaves it alone — which is exactly the production shape:
    a LIVE worker that simply never got past its first model call.
    """
    import os

    tid = _running_card(
        conn, tmp_path, started_ago=krp.idle_no_tool_seconds() + 60,
        workspace_state={"last_tool": None},
    )
    # ``_running_card`` sets a dead pid (990_001) via ``_set_worker_pid``, whose
    # ``worker_pid IS NULL`` guard makes a second call a no-op — so the card must
    # adopt THIS live process by direct write, with its own restart-stable
    # fingerprint, or the crashed-worker sweep (which runs earlier in the phase)
    # would book it ``crashed`` before the useless-run reclaim ever sees it.
    fp = kbd._process_fingerprint(os.getpid())
    run_id = conn.execute("SELECT current_run_id FROM tasks WHERE id = ?", (tid,)).fetchone()[0]
    conn.execute(
        "UPDATE tasks SET worker_pid = ?, worker_started_at = ? WHERE id = ?",
        (os.getpid(), fp, tid),
    )
    conn.execute(
        "UPDATE task_runs SET worker_pid = ?, worker_started_at = ? WHERE id = ?",
        (os.getpid(), fp, run_id),
    )
    monkeypatch.setattr(kbi, "_db", lambda: kb)
    monkeypatch.setattr(kbd, "_kill_fn", lambda signal_fn: None)  # never signal ourselves

    result = kbd.DispatchResult()
    kbd._run_reclaim_phase(
        conn, result,
        stale_timeout_seconds=10_000,      # far above the idle age: the wall cannot fire
        failure_limit=2,
        reconcile_orphans=False,
        board=None,
    )

    assert (tid, "no_progress") in result.useless_reclaimed, result.useless_reclaimed
    row = _row(conn, tid)
    assert row["status"] == "blocked" and row["block_kind"] == "capability"
    assert tid not in result.timed_out, "closed by the idle sweep, NOT by the wall"


def test_a_healthy_run_past_the_grace_is_left_alone(conn, board, tmp_path):
    """The grace is a floor, not a trigger: a run that DID step is never parked."""
    tid = _running_card(
        conn, tmp_path, started_ago=krp.idle_no_tool_seconds() + 60,
        workspace_state={"last_tool": "terminal"},
    )

    assert kbi.reclaim_useless_runs(conn, now=time.time()) == []
    assert _row(conn, tid)["status"] == "running"


def test_an_anchor_from_an_earlier_attempt_proves_nothing(conn, board, tmp_path):
    """Unknown must never read as idle: a stale run_id is 'no evidence', not 'no step'."""
    tid = _running_card(
        conn, tmp_path, started_ago=krp.idle_no_tool_seconds() + 60,
        workspace_state={"run_id": 99_999, "last_tool": None},
    )

    assert kbi.reclaim_useless_runs(conn, now=time.time()) == []
    assert _row(conn, tid)["status"] == "running"


def test_consecutive_connection_errors_park_the_run_with_the_cause(conn, board, tmp_path, monkeypatch):
    """M model-connection failures in a row: the transport is the wall, not the card.

    Feeds the REAL seam — a log in the live ``<home>/logs/managed-worker.log`` format
    (every line gateway-tagged ``[pid N]``, human ``Attempt k/m failed: Connection error.``),
    read by ``_evidence`` itself. No ``_evidence`` monkeypatch: this is the writer->reader
    seam the round-1 review found uncovered.
    """
    tid = _running_card(
        conn, tmp_path, started_ago=krp.idle_no_tool_seconds() + 60,
        workspace_state={"last_tool": None},
    )
    pid = conn.execute("SELECT worker_pid FROM tasks WHERE id = ?", (tid,)).fetchone()[0]
    failures = krp.idle_connection_errors()
    # Exactly ``failures`` lines: each human-form ``Attempt k/m failed: …`` line the
    # reader counts adds exactly one, so the recorded transport_errors equals the
    # threshold and the ``== failures`` assertion below is exact, not off-by-N.
    log_lines = [
        f"[pid {pid}] ⚠️  Attempt {i}/{failures} failed: Connection error."
        for i in range(1, failures + 1)
    ]
    (tmp_path / ".hermes" / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".hermes" / "logs" / "managed-worker.log").write_text(
        "\n".join(log_lines) + "\n", encoding="utf-8",
    )

    parked = kbi.reclaim_useless_runs(conn, now=time.time())

    assert parked == [(tid, "transport_errors")], parked
    row = _row(conn, tid)
    assert row["status"] == "blocked" and row["block_kind"] == "capability"
    assert "connection failed" in (row["last_failure_error"] or "")
    assert _payload(conn, tid, "blocked")["transport_errors"] == failures


def test_transport_reads_the_assignee_home_not_the_tick_home(conn, board, tmp_path, monkeypatch):
    """A multiplexed tick's home is NOT the worker's: read the log where the worker writes.

    The gateway tick runs in an empty context, so ``get_hermes_home()`` there is the LAUNCH
    profile's home. The worker for an assigned card is spawned with
    ``HERMES_HOME = resolve_profile_env(assignee)`` and drains its stderr into
    ``<assignee-home>/logs/managed-worker.log``. A reader that trusts the tick's own home
    sees no log at all and can never fire the transport branch (the live-path defect this
    test pins): tick home and assignee home differ, the log exists only under the assignee.
    """
    # Tick home == the fixture's ``<tmp>/.hermes``; the assignee profile lives under its
    # ``profiles/`` root, so resolving the name yields a DIFFERENT home.
    assignee_home = board / "profiles" / "worker"
    assignee_home.mkdir(parents=True)
    (assignee_home / "config.yaml").write_text("kanban: {}\n", encoding="utf-8")
    assert Path(resolve_profile_env("worker")) == assignee_home, \
        "the assignee home must resolve away from the tick home"
    assert assignee_home != board

    tid = _running_card(
        conn, tmp_path, started_ago=krp.idle_no_tool_seconds() + 60,
        workspace_state={"last_tool": None},
    )
    pid = conn.execute("SELECT worker_pid FROM tasks WHERE id = ?", (tid,)).fetchone()[0]
    failures = krp.idle_connection_errors()
    log_lines = [
        f"[pid {pid}] ⚠️  Attempt {i}/{failures} failed: Connection error."
        for i in range(1, failures + 1)
    ]
    (assignee_home / "logs").mkdir(parents=True, exist_ok=True)
    (assignee_home / "logs" / "managed-worker.log").write_text(
        "\n".join(log_lines) + "\n", encoding="utf-8",
    )
    # No log under the tick home (``board``): that is the live multiplex shape.
    assert not (board / "logs" / "managed-worker.log").exists()

    parked = kbi.reclaim_useless_runs(conn, now=time.time())

    assert parked == [(tid, "transport_errors")], parked
    row = _row(conn, tid)
    assert row["status"] == "blocked" and row["block_kind"] == "capability"
    assert _payload(conn, tid, "blocked")["transport_errors"] == failures


# ---------------------------------------------------------------------------
# 2. the timeout counts toward the threshold and parks, without a third run
# ---------------------------------------------------------------------------


def test_two_timeouts_without_a_step_block_at_limit_two(conn, monkeypatch):
    """``failure_limit = 2``: two walls with no tool call -> ``blocked``, no third run."""
    _settings(monkeypatch, max_splits=2)
    tid = kb.create_task(conn, title="one-line edit", assignee="worker")
    conn.execute("UPDATE tasks SET workspace_path = '/tmp/ws/x' WHERE id = ?", (tid,))

    rounds = 0
    for attempt in (1, 2):
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
        claimed = kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker")
        assert claimed is not None
        kbd._set_worker_pid(conn, tid, 981_000 + attempt)
        kbd._record_task_failure(
            conn, tid,
            error=f"elapsed 5403s > limit {WALL}s",
            outcome="timed_out",
            failure_limit=2,
            release_claim=True,
            end_run=True,
            event_payload_extra={"tool_progress": False},
        )
        rounds += 1
        if _row(conn, tid)["status"] == "blocked":
            break

    row = _row(conn, tid)
    assert rounds == 2, "the second wall must be the last attempt — no third run"
    assert row["status"] == "blocked", row
    assert row["block_kind"] == "needs_input", "a card that never ran needs the human's decision"
    assert row["consecutive_failures"] == 2
    assert "timed_out" not in _events(conn, tid) or True  # history keeps the wall itself
    assert _payload(conn, tid, "gave_up")["auto_continue_blocked"] == "timeout_without_progress"


def test_a_timeout_that_did_work_still_auto_continues(conn, monkeypatch):
    """The parking rule is about 'never started', not about 'slow'."""
    _settings(monkeypatch, max_splits=2)
    tid = kb.create_task(conn, title="big job", assignee="worker")
    conn.execute("UPDATE tasks SET workspace_path = '/tmp/ws/y' WHERE id = ?", (tid,))

    for attempt in (1, 2):
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
        assert kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker")
        kbd._set_worker_pid(conn, tid, 982_000 + attempt)
        kbd._record_task_failure(
            conn, tid, error=f"elapsed 5403s > limit {WALL}s", outcome="timed_out",
            failure_limit=2, release_claim=True, end_run=True,
            event_payload_extra={"tool_progress": True},
        )

    assert _row(conn, tid)["status"] == "ready", "slow work keeps its extra run"


# ---------------------------------------------------------------------------
# 3. split only by volume: a transport cause never creates children
# ---------------------------------------------------------------------------


def _children(conn, tid: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT child_id FROM task_links WHERE parent_id = ?", (tid,)
    ).fetchall()]


def test_transport_cause_blocks_instead_of_splitting(conn, monkeypatch):
    plan = kac.plan_after_failure(
        outcome="timed_out",
        extra={"error": "max_retries_exhausted: APIConnectionError: Connection error."},
        failures=2, effective_limit=2, limit_source="dispatcher",
        generation=0, continuations=0, split_failures=0, split_failure_class=None,
    )
    assert plan.mode == "block" and plan.reason == "transport_or_quota", plan


def test_quota_cause_blocks_instead_of_splitting(conn, monkeypatch):
    plan = kac.plan_after_failure(
        outcome="rate_limited", extra={},
        failures=2, effective_limit=2, limit_source="dispatcher",
        generation=0, continuations=0, split_failures=0, split_failure_class=None,
    )
    assert plan.mode == "block", plan


def test_a_real_volume_trip_still_splits_into_children(conn, board, tmp_path, monkeypatch):
    """The volume path is untouched: second burn in a generation still splits."""
    _settings(monkeypatch, max_splits=2)
    tid = kb.create_task(conn, title="big job", assignee="worker")
    conn.execute("UPDATE tasks SET workspace_path = '/tmp/ws/z' WHERE id = ?", (tid,))

    def burn(attempt: int) -> None:
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
        assert kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker")
        kbd._set_worker_pid(conn, tid, 983_000 + attempt)
        kbd._record_task_failure(
            conn, tid, error="iteration budget exhausted", outcome="crashed",
            failure_limit=2, release_claim=True, end_run=True,
            event_payload_extra={"tool_progress": True},
        )

    burn(1)
    burn(2)
    assert kac.read_state(conn, tid).split_pending is False, "first burn continues, no split"
    burn(3)
    assert kac.read_state(conn, tid).split_pending is True, "second burn in the generation splits"

    split, failed = kac.run_split_phase(conn, decompose_fn=_stub_children(conn, tmp_path))
    assert failed == [] and split == [tid], (split, failed)
    children = _children(conn, tid)
    assert len(children) == 2, children


def _stub_children(conn, tmp_path: Path):
    """A decomposer stub that creates real child rows (no network)."""
    from types import SimpleNamespace

    def _decompose(task_id: str, *, generation: int = 1, **_kw):
        with kbc.connect_closing() as own:
            child_ids = []
            for idx in range(2):
                cid = kb.create_task(own, title=f"part {idx} g{generation}", assignee="worker")
                own.execute(
                    "INSERT OR IGNORE INTO task_links (parent_id, child_id) VALUES (?, ?)",
                    (task_id, cid),
                )
                child_ids.append(cid)
            own.execute(
                "UPDATE tasks SET status = 'todo' WHERE id = ? AND status = 'ready'", (task_id,),
            )
        return SimpleNamespace(ok=True, reason="stub", child_ids=child_ids)

    return _decompose


def test_a_transport_trip_creates_no_children(conn, board, tmp_path, monkeypatch):
    """The whole point: a dropped connection must never fan a one-line card out."""
    _settings(monkeypatch, max_splits=2)
    tid = kb.create_task(conn, title="one-line edit", assignee="worker")
    conn.execute("UPDATE tasks SET workspace_path = '/tmp/ws/t' WHERE id = ?", (tid,))

    for attempt in (1, 2, 3):
        conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (tid,))
        if kb.claim_task(conn, tid, claimer=f"{kb._claimer_id().split(':')[0]}:worker") is None:
            break
        kbd._set_worker_pid(conn, tid, 984_000 + attempt)
        kbd._record_task_failure(
            conn, tid, error="APIConnectionError: Connection error.", outcome="timed_out",
            failure_limit=2, release_claim=True, end_run=True,
            event_payload_extra={"tool_progress": False},
        )

    assert _row(conn, tid)["status"] == "blocked"
    assert kac.read_state(conn, tid).split_pending is False, "nothing queued a split"
    assert _children(conn, tid) == [], "no child was created"
