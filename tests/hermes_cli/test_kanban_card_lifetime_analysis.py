"""The lifetime gate routes a stuck card to ANALYSIS instead of parking it.

Owner ruling 02.12.2026: after three rounds the orchestrator analyses the situation and
decides, and only a decision that genuinely needs the owner reaches a human. ``triage``
is not served by the dispatcher, so parking a card there is exactly the wait the ruling
forbids while a machine decision is possible.

Pinned here:

1. the incident shape (``t_d5be3b9a``): three runs over the limit, two budget stops, one
   review return → NO fourth spawn, a разбор card for ``01-orchestrator``, the stuck card
   back in ``todo`` with that card as its PARENT;
2. closing the analysis card promotes the stuck card to ``ready`` for the profile the
   analysis chose;
3. the analysis budget itself is finite: the third trip lands in ``triage``;
4. the machine-hour axis alone routes to analysis with a "split along a seam" instruction.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from hermes_cli import kanban_card_lifetime as kbl
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from hermes_cli import kanban_db_sizing as kbs

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(kbs, "GATE_SINCE", 0)
    # Config isolation: these tests describe the gate's own contract, so the host's
    # ``kanban`` section must not decide what they see. A host that runs with
    # ``analysis_max_rounds: 0`` (the 10.12 emergency brake) would otherwise turn every
    # expected разбор into a triage and fail the suite for an unrelated reason.
    monkeypatch.setattr(kbl, "_kanban_section", lambda: {"analysis_max_rounds": 2})
    kb.init_db()
    return home


def _incident(conn, task_id: str, *, starts: int = 3, budget: int = 2, returns: int = 1,
              seconds: tuple[int, ...] = (60, 60, 60), base: int = 10_000) -> None:
    """Write the run history of ``t_d5be3b9a``: N runs, K budget stops, R review returns.

    ``base`` positions the runs in the past (seconds before now). The gate decides
    "latest run" by ``started_at``, so a test that mixes two histories fixes the order
    through these bases instead of relying on insert order.
    """
    now = int(time.time())
    for i in range(starts):
        outcome = "timed_out" if i < budget else ("changes_requested" if i < budget + returns else "completed")
        error = "Iteration budget exhausted (180/180)" if i < budget else None
        conn.execute(
            "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
            " ended_at, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (task_id, "03-software-engineer", "failed" if i < budget else "done", outcome,
             now - base + i * 100, now - base + i * 100 + seconds[i % len(seconds)],
             error),
        )
    conn.commit()


def _last_routed_at(conn, task_id: str) -> int:
    """Unix time of the card's latest ``routed_to_analysis`` event (0 when none)."""
    row = conn.execute(
        "SELECT MAX(created_at) AS at FROM task_events WHERE task_id = ? "
        "AND kind = 'routed_to_analysis'",
        (task_id,),
    ).fetchone()
    return int((row["at"] if row else 0) or 0)


def _fresh_run(conn, task_id: str, *, after: int, outcome: str = "completed") -> None:
    """Write one non-technical executor run strictly after the last routing event."""
    started = int(after) + 1
    conn.execute(
        "INSERT INTO task_runs (task_id, profile, status, outcome, started_at, ended_at)"
        " VALUES (?, ?, 'done', ?, ?, ?)",
        (task_id, "03-software-engineer", outcome, started, started + 60),
    )
    conn.commit()


def _events(conn, task_id: str, kind: str) -> list:
    return conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = ?", (task_id, kind)
    ).fetchall()


def test_incident_card_is_routed_to_analysis_not_spawned_a_fourth_time(kanban_home: Path) -> None:
    """``t_d5be3b9a`` shape: 3 runs, 2 budget stops, 1 review return → разбор card, todo."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="incident replay", assignee="03-software-engineer",
            created_by="operator-01",
        )
        _incident(conn, tid)
        assert kbl.lifetime_stats(conn, tid)["runs"] >= kbl.RUNS_LIMIT

        escalation = kbl.escalate_if_stuck(conn, tid)

        assert escalation is not None and escalation.kind == "analysis", escalation
        assert escalation.analysis_card, "the gate must name the analysis card it created"
        analysis = kb.get_task(conn, escalation.analysis_card)
        assert analysis is not None
        assert analysis.assignee == "01-orchestrator"
        assert analysis.priority == kbl.ANALYSIS_PRIORITY
        assert analysis.max_runtime_seconds == kbl.ANALYSIS_MAX_RUNTIME_SECONDS

        stuck = kb.get_task(conn, tid)
        assert stuck.status == "todo", "a routed card waits for its analysis, it is not parked"
        assert escalation.analysis_card in kb.parent_ids(conn, tid)

        routed = _events(conn, tid, "routed_to_analysis")
        assert len(routed) == 1
        import json

        payload = json.loads(routed[0]["payload"])
        assert payload["analysis_card"] == escalation.analysis_card
        assert payload["reason"]
        assert payload["stats"]["runs"] >= kbl.RUNS_LIMIT

    with kbc.connect() as conn:
        # The dispatcher must not spawn the stuck card while the analysis is open: it is
        # in ``todo`` behind an unfinished parent, so no run appears.
        assert kb.get_task(conn, tid).status == "todo"
        runs_before = conn.execute(
            "SELECT COUNT(*) AS n FROM task_runs WHERE task_id = ?", (tid,),
        ).fetchone()["n"]
        assert runs_before == kbl.RUNS_LIMIT


def test_closing_the_analysis_returns_the_card_to_its_chosen_executor(kanban_home: Path) -> None:
    """``done`` on the analysis card promotes the stuck card to ``ready``, assignee kept."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="needs analysis", assignee="03-software-engineer",
            created_by="operator-01",
        )
        _incident(conn, tid)
        escalation = kbl.escalate_if_stuck(conn, tid)
        assert escalation is not None and escalation.analysis_card
        analysis_card = escalation.analysis_card

        # The analysis worker decides the card must go to a different profile.
        assert kb.assign_task(conn, tid, "15-sre-qa")
        assert kb.claim_task(conn, analysis_card)
        assert kb.complete_task(conn, analysis_card, summary="РАЗБОР: A1 смена исполнителя")

        task = kb.get_task(conn, tid)
        assert task.status == "ready", "the parent closed — the card is back in the lane"
        assert task.assignee == "15-sre-qa", "the executor the analysis chose must be kept"


def test_the_third_trip_lands_in_triage(kanban_home: Path) -> None:
    """The analysis budget is finite: analysis → same defect → analysis → human."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="loop", assignee="03-software-engineer", created_by="operator-01",
        )
        _incident(conn, tid)

        first = kbl.escalate_if_stuck(conn, tid)
        assert first is not None and first.kind == "analysis"
        assert kbl.escalate_if_stuck(conn, tid) is None, "no second card while one is open"

        # First analysis closes without fixing anything: the card comes back to the lane.
        assert kb.claim_task(conn, first.analysis_card)
        assert kb.complete_task(conn, first.analysis_card, summary="разбор 1: без изменения")
        assert kb.get_task(conn, tid).status == "ready"
        assert kbl.lifetime_stats(conn, tid)["analysis_rounds"] == 1

        # A fresh round needs fresh evidence: one new executor run after the routing.
        _fresh_run(conn, tid, after=_last_routed_at(conn, tid))
        second = kbl.escalate_if_stuck(conn, tid)
        assert second is not None and second.kind == "analysis", "round 2 is still automated"
        assert kb.claim_task(conn, second.analysis_card)
        assert kb.complete_task(conn, second.analysis_card, summary="разбор 2: без изменения")

        third = kbl.escalate_if_stuck(conn, tid)

        assert third is not None and third.kind == "triage", "round 3 is the human's"
        assert third.analysis_card is None
        assert kb.get_task(conn, tid).status == "triage"
        comments = [c.body for c in kb.list_comments(conn, tid)]
        assert any("исчерпан лимит разборов" in body for body in comments), comments


def test_machine_hours_alone_route_to_analysis_with_a_split_instruction(kanban_home: Path) -> None:
    """A card that burned the machine-hour ceiling is too big, even with few runs."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="long runner", assignee="03-software-engineer", created_by="operator-01",
        )
        now = int(time.time())
        # Two runs, no budget stop, no review return — only the clock trips (2 × 2.5 h).
        for i in range(2):
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
                " ended_at) VALUES (?, ?, 'done', 'completed', ?, ?)",
                (tid, "03-software-engineer", now - 40_000 + i, now - 40_000 + i + 9_000),
            )
        conn.commit()

        stats = kbl.lifetime_stats(conn, tid)
        assert stats["runs"] < kbl.RUNS_LIMIT, "only the machine-hour axis may trip here"
        assert stats["machine_seconds"] >= kbl.CARD_MAX_MACHINE_HOURS * 3600

        escalation = kbl.escalate_if_stuck(conn, tid)

        assert escalation is not None and escalation.kind == "analysis"
        analysis = kb.get_task(conn, escalation.analysis_card)
        assert analysis is not None
        body = analysis.body or ""
        assert "деление по шву" in body, "the machine-hour route must prescribe a split"
        assert "машинных часов" in body
        assert kb.get_task(conn, tid).status == "todo"


def _fat_runs(conn, task_id: str, *, outcome: str, seconds: int, metadata: dict | None = None,
              base: int = 4_000) -> None:
    """Write two long ``seconds``-long runs with the given outcome (e.g. 3 h each)."""
    now = int(time.time())
    m = None if metadata is None else __import__("json").dumps(metadata)
    for i in range(2):
        conn.execute(
            "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
            " ended_at, metadata) VALUES (?, ?, 'failed', ?, ?, ?, ?)",
            (task_id, "03-software-engineer", outcome, now - base + i * 100,
             now - base + i * 100 + seconds, m),
        )
    conn.commit()


def test_quota_and_transport_deaths_are_not_machine_volume(kanban_home: Path) -> None:
    """AC «квота не объём» обе стороны.

    Two 3-hour runs that died on the infrastructure axis (``rate_limited``, ``blocked``,
    ``key_slot_wait``, ``spawn_failed``, or ``metadata.infrastructure = 1``) must not count
    toward ``machine_seconds`` — the card's shape was never measured. The identical card
    whose two runs show real work (no infrastructure outcome) DOES trip the machine-hour
    gate. Both values are printed and asserted so the escape is visible both ways.
    """
    three_hours = 3 * 3600

    with kbc.connect() as conn:
        # Direction 1: two rate_limited runs of 3 h each → zero machine volume, no trip.
        quota = kb.create_task(
            conn, title="quota, not volume", assignee="03-software-engineer", created_by="operator-01",
        )
        _fat_runs(conn, quota, outcome="rate_limited", seconds=three_hours)
        q_stats = kbl.lifetime_stats(conn, quota)
        print(f"[квота-не-объём] quota card machine_seconds={q_stats['machine_seconds']}")
        assert q_stats["runs"] == 0
        assert q_stats["machine_seconds"] == 0, "rate_limited deaths are not machine volume"

        # Also on the metadata axis: two runs marked infrastructure died long after start.
        infra = kb.create_task(
            conn, title="host refusal", assignee="03-software-engineer", created_by="operator-01",
        )
        _fat_runs(conn, infra, outcome="completed", seconds=three_hours, metadata={"infrastructure": 1})
        i_stats = kbl.lifetime_stats(conn, infra)
        print(f"[квота-не-объём] infrastructure metadata card machine_seconds={i_stats['machine_seconds']}")
        assert i_stats["runs"] == 0
        assert i_stats["machine_seconds"] == 0, "infrastructure-metadata deaths are not machine volume"

        assert kbl.escalate_if_stuck(conn, quota) is None, "no разбор for a quota wall"
        assert kb.get_task(conn, quota).status == "ready"
        assert _events(conn, quota, "routed_to_analysis") == []

        # Direction 2: the same card shape with real (non-infrastructure) runs trips the gate.
        real = kb.create_task(
            conn, title="real 6 machine-hours", assignee="03-software-engineer", created_by="operator-01",
        )
        _fat_runs(conn, real, outcome="completed", seconds=three_hours)
        r_stats = kbl.lifetime_stats(conn, real)
        print(f"[квота-не-объём] real-work card machine_seconds={r_stats['machine_seconds']}")
        assert r_stats["runs"] == 2
        assert r_stats["machine_seconds"] == 2 * three_hours
        assert r_stats["machine_seconds"] >= kbl.CARD_MAX_MACHINE_HOURS * 3600

        escalation = kbl.escalate_if_stuck(conn, real)
        assert escalation is not None and escalation.kind == "analysis", escalation


def test_the_dispatcher_routes_the_incident_card_and_spawns_no_fourth_run(
    kanban_home: Path, all_assignees_spawnable,
) -> None:
    """End to end through the dispatch lane: no fourth worker, one разбор card spawned."""
    from hermes_cli import kanban_db_dispatch as kbd

    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="incident at the lane", assignee="03-software-engineer",
            created_by="operator-01", workspace_kind="scratch",
        )
        _incident(conn, tid)
        spawns: list[str] = []

        result = kbd.dispatch_once(
            conn, spawn_fn=lambda task, workspace, board=None: spawns.append(task.id) or 1,
            max_spawn=None,
        )

        routed = dict(result.routed_to_analysis)
        assert tid in routed, result.routed_to_analysis
        analysis_card = routed[tid]
        assert tid not in spawns, "the stuck card must not be spawned a fourth time"
        assert kb.get_task(conn, tid).status == "todo"
        assert kb.get_task(conn, analysis_card).assignee == "01-orchestrator"

        # The next tick spawns the разбор card (its row was created after this tick's ready
        # set was read) and must NOT manufacture a second analysis card for the same offence.
        again = kbd.dispatch_once(
            conn, spawn_fn=lambda task, workspace, board=None: spawns.append(task.id) or 1,
            max_spawn=None,
        )
        assert dict(again.routed_to_analysis) == {}
        assert spawns.count(analysis_card) == 1, "the разбор card is dispatched exactly once"
        assert spawns.count(tid) == 0


def _quota_deaths(conn, task_id: str, *, count: int = 3, outcome: str = "rate_limited",
                  base: int = 5_000) -> None:
    """Write ``count`` runs that died almost instantly with *outcome*."""
    now = int(time.time())
    for i in range(count):
        error = (
            "pid 4242 exited rate-limited (quota wall) — requeued without counting a failure"
            if outcome == "rate_limited" else "Iteration budget exhausted (240/240)"
        )
        conn.execute(
            "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
            " ended_at, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (task_id, "03-software-engineer", "rate_limited" if outcome == "rate_limited" else "failed",
             outcome, now - base + i * 10, now - base + i * 10 + 1, error),
        )
    conn.commit()


def test_a_quota_wave_is_not_an_attempt(kanban_home: Path) -> None:
    """Three provider-quota deaths mean nothing about the card's shape.

    Incident replay (``t_b90416f0``): three runs died with ``exit 75`` inside two
    seconds, no model call, no file — and the gate routed the card to a разбор with
    ``runs=3``. The разбор spent its whole run answering "external blocker".
    """
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="throttled", assignee="03-software-engineer", created_by="operator-01",
        )
        _quota_deaths(conn, tid)

        stats = kbl.lifetime_stats(conn, tid)

        assert stats["runs"] == 0, "a quota wall before the first step is not an attempt"
        assert stats["rate_limited"] == 3, "the wave must stay visible in telemetry"
        assert kbl.escalation_reason(stats) is None
        assert kbl.escalate_if_stuck(conn, tid) is None, "no разбор for a quota wave"
        card = kb.get_task(conn, tid)
        assert card is not None and card.status == "ready"
        assert _events(conn, tid, "routed_to_analysis") == []


def test_worktree_ceiling_deferrals_are_not_attempts(kanban_home: Path) -> None:
    """Incident replay (``t_03e1fd34``): three ``worktree_wait`` deferrals burned two разбор rounds.

    The host deferred the spawn at the live-worktree ceiling (``worktree_ceiling_wait``,
    ``retry_status=ready``) — the worker never started, so the card's shape is unmeasured,
    exactly the ``key_slot_wait`` class. The deferrals must not count as runs or machine
    volume, and the gate must stay silent.
    """
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="worktree ceiling victim", assignee="03-software-engineer",
            created_by="operator-01",
        )
        now = int(time.time())
        for i in range(3):
            # The dispatcher closes the deferred run with the retry status and a zero
            # duration; a non-zero duration is also written here so the machine_seconds
            # exclusion is pinned, not just the runs exclusion (0 == 0 passes either way).
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
                " ended_at, metadata) VALUES (?, ?, 'ready', 'worktree_wait', ?, ?, ?)",
                (tid, "03-software-engineer", now - 300 + i * 60, now - 300 + i * 60 + 90,
                 '{"reason": "live worktree ceiling reached"}'),
            )
        conn.commit()

        stats = kbl.lifetime_stats(conn, tid)

        assert stats["runs"] == 0, "a host deferral at the worktree ceiling is not an attempt"
        assert stats["machine_seconds"] == 0, "a deferred spawn consumed no machine volume"
        assert kbl.escalation_reason(stats) is None
        assert kbl.escalate_if_stuck(conn, tid) is None, "no разбор for capacity deferrals"
        card = kb.get_task(conn, tid)
        assert card is not None and card.status == "ready"
        assert _events(conn, tid, "routed_to_analysis") == []


def test_three_scheduled_pulses_do_not_escalate(kanban_home: Path) -> None:
    """Incident replay (``t_39581aa4``): three ``scheduled`` pulses burned the gate.

    A pulse card parks itself with ``kanban_schedule`` (``outcome='scheduled'``). That is a
    planned heartbeat, not an attempt: the card is not stuck, its work went on between
    pulses. The three parking runs must not count as runs or machine volume, and the gate
    must stay silent — while real runs (``completed`` / ``timed_out``) keep tripping it.
    """
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="pulse card", assignee="03-software-engineer",
            created_by="operator-01",
        )
        now = int(time.time())
        for i in range(3):
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
                " ended_at) VALUES (?, ?, 'scheduled', 'scheduled', ?, ?)",
                (tid, "03-software-engineer", now - 1200 + i * 400, now - 1200 + i * 400 + 520),
            )
        conn.commit()

        stats = kbl.lifetime_stats(conn, tid)

        assert stats["runs"] == 0, "a planned pulse is not an attempt"
        assert stats["machine_seconds"] == 0, "a parked pulse consumed no machine volume"
        assert stats["runs_after_analysis"] == 0
        assert kbl.escalation_reason(stats) is None
        assert kbl.escalate_if_stuck(conn, tid) is None, "no разбор for a scheduled pulse"
        card = kb.get_task(conn, tid)
        assert card is not None and card.status == "ready"
        assert _events(conn, tid, "routed_to_analysis") == []

        # The exemption is the outcome, not the count: three real runs still trip the gate.
        for i in range(3):
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at,"
                " ended_at) VALUES (?, ?, 'failed', ?, ?, ?)",
                (tid, "03-software-engineer",
                 "completed" if i == 0 else "timed_out",
                 now - 300 + i * 10, now - 300 + i * 10 + 5),
            )
        conn.commit()

        assert kbl.lifetime_stats(conn, tid)["runs"] >= kbl.RUNS_LIMIT
        escalation = kbl.escalate_if_stuck(conn, tid)
        assert escalation is not None and escalation.kind == "analysis", escalation


def test_the_same_three_deaths_as_timeouts_still_trip_the_gate(kanban_home: Path) -> None:
    """The exemption is the outcome, not the count: real work that timed out trips."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="really stuck", assignee="03-software-engineer", created_by="operator-01",
        )
        _quota_deaths(conn, tid, outcome="timed_out")

        assert kbl.lifetime_stats(conn, tid)["runs"] >= kbl.RUNS_LIMIT
        escalation = kbl.escalate_if_stuck(conn, tid)

        assert escalation is not None and escalation.kind == "analysis", escalation


def test_the_quota_count_travels_with_the_route_event(kanban_home: Path) -> None:
    """A tripped card still reports how many quota deaths it survived.

    The quota wave comes BEFORE the real attempts here, so the tripping (latest) run is the
    card's own work — provider deaths in remote history still ride along in the event, but
    they no longer GET the card to the gate by themselves (see the skip test below).
    """
    import json

    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="mixed history", assignee="03-software-engineer", created_by="operator-01",
        )
        _quota_deaths(conn, tid, count=2, base=20_000)  # first: a quota wave (remote past) …
        _incident(conn, tid)                            # … then the card's own 3 real attempts (latest run)
        stats = kbl.lifetime_stats(conn, tid)
        assert stats["runs"] == kbl.RUNS_LIMIT, "quota deaths must not inflate the count"
        assert stats["rate_limited"] == 2

        escalation = kbl.escalate_if_stuck(conn, tid)
        assert escalation is not None and escalation.analysis_card

        routed = _events(conn, tid, "routed_to_analysis")
        assert len(routed) == 1
        payload = json.loads(routed[0]["payload"])
        assert payload["stats"]["rate_limited"] == 2
        assert payload["stats"]["runs"] == kbl.RUNS_LIMIT
        analysis_of = _events(conn, escalation.analysis_card, "analysis_of")
        assert json.loads(analysis_of[0]["payload"])["rate_limited"] == 2


def test_a_provider_refusal_as_the_latest_run_skips_the_razbor(kanban_home: Path) -> None:
    """Task 2: a card whose LATEST run died on the provider is not sent to разбор.

    The 10.12 incident: 640 rate-limited runs, the разборs answered "external blocker".
    Even a card with three real attempts must not open a разбор at the exact moment its own
    last run hit the quota / lost its worker — the разбор would only hit the same wall. It is
    skipped (``analysis_skipped`` event), stays in the queue and its attempt counters are
    untouched.
    """
    import json

    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="real work then a quota wall", assignee="03-software-engineer",
            created_by="operator-01",
        )
        _incident(conn, tid)           # 3 real attempts
        _quota_deaths(conn, tid)       # then the provider quenches (latest run = rate_limited)
        runs_before = conn.execute(
            "SELECT COUNT(*) AS n FROM task_runs WHERE task_id = ?", (tid,),
        ).fetchone()["n"]

        escalation = kbl.escalate_if_stuck(conn, tid)

        assert escalation is None, "the latest run was a quota wall — no разбор while it lasts"
        card = kb.get_task(conn, tid)
        assert card is not None and card.status == "ready", "the card returns to the queue"
        # Attempt counters untouched: no new task_runs row was written by the gate.
        runs_after = conn.execute(
            "SELECT COUNT(*) AS n FROM task_runs WHERE task_id = ?", (tid,),
        ).fetchone()["n"]
        assert runs_after == runs_before

        skipped = _events(conn, tid, "analysis_skipped")
        assert len(skipped) == 1, "the skip and its reason are journaled"
        payload = json.loads(skipped[0]["payload"])
        assert payload["skip"] == "provider_refusal"
        assert payload["last_outcome"] == "rate_limited"


def test_a_worker_lost_latest_run_skips_the_razbor(kanban_home: Path) -> None:
    """Task 2, network axis: a lost worker (``interrupted``) as the latest run also skips."""
    import json

    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="lost worker", assignee="03-software-engineer", created_by="operator-01",
        )
        _incident(conn, tid)
        _quota_deaths(conn, tid, outcome="interrupted")  # worker lost = transport, not work

        assert kbl.escalate_if_stuck(conn, tid) is None
        skipped = _events(conn, tid, "analysis_skipped")
        assert json.loads(skipped[0]["payload"])["skip"] == "provider_refusal"
        assert json.loads(skipped[0]["payload"])["last_outcome"] == "interrupted"


def test_a_razbor_card_never_gets_a_child_razbor(kanban_home: Path) -> None:
    """Task 1 / AC3: a карточка-разбор is a leaf — глубина stays 1 even on real timeouts.

    The 10.12 cascade ``t_536a5c73`` → ``t_642fd0cc`` → ``t_636066cc`` grew because a разбор
    that itself timed out (real runs, not quota) was routed to an analysis of its own. The
    ``analysis_of`` event (metadata) marks it as a разбор, so it is skipped with a depth guard
    instead.
    """
    import json

    with kbc.connect() as conn:
        stuck = kb.create_task(
            conn, title="stuck", assignee="03-software-engineer", created_by="operator-01",
        )
        _incident(conn, stuck)  # it really is stuck: 3 attempts, 2 budget stops, 1 review return
        first = kbl.escalate_if_stuck(conn, stuck)
        assert first is not None and first.analysis_card
        razbor = first.analysis_card
        # The разбор itself times out on REAL work (three real attempts, not quota).
        _incident(conn, razbor)
        assert kbl.lifetime_stats(conn, razbor)["runs"] >= kbl.RUNS_LIMIT

        escalation = kbl.escalate_if_stuck(conn, razbor)

        assert escalation is None, "a разбор never gets a child разбор (глубина 1)"
        assert _events(conn, razbor, "routed_to_analysis") == []
        skipped = _events(conn, razbor, "analysis_skipped")
        assert len(skipped) == 1
        assert json.loads(skipped[0]["payload"])["skip"] == "analysis_card"


def test_the_depth_guard_also_recognizes_a_title_fallback(kanban_home: Path) -> None:
    """The prerecord name is metadata; a legacy карточка named 'Разбор застрявшей …'
    (before the ``analysis_of`` event) is still depth-capped so old rows cannot cascade."""
    import json

    with kbc.connect() as conn:
        razbor = kb.create_task(
            conn, title="Разбор застрявшей карточки t_old: legacy", assignee="01-orchestrator",
            created_by="operator-01",
        )
        _incident(conn, razbor)  # 3 real timeouts, no analysis_of event
        assert kbl._is_analysis_card(conn, razbor) is True
        assert kbl.escalate_if_stuck(conn, razbor) is None
        assert json.loads(_events(conn, razbor, "analysis_skipped")[0]["payload"])["skip"] == "analysis_card"


def test_a_quota_wall_on_the_analysis_card_does_not_spawn_a_second_analysis(
    kanban_home: Path,
) -> None:
    """The quota axis stays separate: the разбор itself is throttled, not re-analysed."""
    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="stuck once", assignee="03-software-engineer", created_by="operator-01",
        )
        _incident(conn, tid)
        first = kbl.escalate_if_stuck(conn, tid)
        assert first is not None and first.analysis_card

        # The разбор card dies three times on the provider quota without starting.
        _quota_deaths(conn, first.analysis_card)
        assert kbl.lifetime_stats(conn, first.analysis_card)["runs"] == 0
        assert kbl.escalate_if_stuck(conn, first.analysis_card) is None
        assert _events(conn, first.analysis_card, "routed_to_analysis") == []

        # And the stuck card still has exactly one analysis card gating it.
        second = kbl.escalate_if_stuck(conn, tid)
        assert second is None, "a card already behind an open разбор is not routed again"
        parents = [
            pid for pid in kb.parent_ids(conn, tid)
        ]
        assert parents == [first.analysis_card], parents


def test_the_gate_reads_its_four_knobs_from_the_kanban_section(
    kanban_home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``kanban.analysis_*`` / ``card_max_machine_hours`` override the shipped defaults."""
    from hermes_cli import kanban_card_lifetime as mod

    monkeypatch.setattr(
        mod, "_kanban_section",
        lambda: {
            "analysis_profile": "01-orchestrator",
            "analysis_max_rounds": 1,
            "analysis_max_runtime_seconds": 600,
            "card_max_machine_hours": 1,
        },
    )
    settings = mod.analysis_settings()
    assert settings.max_rounds == 1
    assert settings.max_runtime_seconds == 600
    assert settings.card_max_machine_hours == 1.0

    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="knobs", assignee="03-software-engineer",
                             created_by="operator-01")
        _incident(conn, tid)
        first = mod.escalate_if_stuck(conn, tid)
        assert first is not None and first.kind == "analysis"
        assert kb.get_task(conn, first.analysis_card).max_runtime_seconds == 600
        assert kb.claim_task(conn, first.analysis_card)
        assert kb.complete_task(conn, first.analysis_card, summary="разбор 1")
        second = mod.escalate_if_stuck(conn, tid)
        assert second is not None and second.kind == "triage", "max_rounds=1 spends on round 2"


def test_closing_the_analysis_without_a_new_run_creates_no_duplicate_razbor(
    kanban_home: Path,
) -> None:
    """Incident replay ``t_b7c09bc2``: the anchor did not move when the разбор closed.

    After the analysis card closes the stuck card is promoted back to ``ready`` with the
    SAME counters and the SAME runs. The gate must not open a second разбор on that
    unchanged evidence; it waits for at least one non-technical executor run, and only
    that new evidence earns the next round (up to ``analysis_max_rounds`` → triage).
    """
    import json

    with kbc.connect() as conn:
        tid = kb.create_task(
            conn, title="t_b7c09bc2 replay", assignee="03-software-engineer",
            created_by="operator-01",
        )
        _incident(conn, tid)

        first = kbl.escalate_if_stuck(conn, tid)
        assert first is not None and first.kind == "analysis" and first.analysis_card
        assert kb.claim_task(conn, first.analysis_card)
        assert kb.complete_task(conn, first.analysis_card, summary="РАЗБОР: без изменения")
        assert kb.get_task(conn, tid).status == "ready"

        # 0 new runs since the routing: same evidence → no duplicate разбор card.
        stats = kbl.lifetime_stats(conn, tid)
        assert stats["analysis_rounds"] == 1
        routed_at = _last_routed_at(conn, tid)
        assert kbl.lifetime_stats(conn, tid)["runs_after_analysis"] == 0
        again = kbl.escalate_if_stuck(conn, tid)
        assert again is None, "closing the разбор with no new run must not create a duplicate"
        assert len(_events(conn, tid, "routed_to_analysis")) == 1
        assert kb.get_task(conn, tid).status == "ready", "the card stays in the lane"
        skipped = _events(conn, tid, "analysis_skipped")
        assert json.loads(skipped[-1]["payload"])["skip"] == "no_new_run"
        assert len(kb.parent_ids(conn, tid)) == 1

        # A technical failure (infra death) after the routing is not new evidence either.
        _fresh_run(conn, tid, after=routed_at, outcome="rate_limited")
        assert kbl.lifetime_stats(conn, tid)["runs_after_analysis"] == 0
        assert kbl.escalate_if_stuck(conn, tid) is None
        assert len(_events(conn, tid, "routed_to_analysis")) == 1

        # One real executor run after the routing → the next round is possible.
        _fresh_run(conn, tid, after=routed_at)
        assert kbl.lifetime_stats(conn, tid)["runs_after_analysis"] == 1
        second = kbl.escalate_if_stuck(conn, tid)
        assert second is not None and second.kind == "analysis" and second.analysis_card
        assert len(_events(conn, tid, "routed_to_analysis")) == 2
        assert kbl.lifetime_stats(conn, tid)["analysis_rounds"] == 2

        # The budget is spent: after max_rounds the next trip is triage, not a разбор.
        assert kb.claim_task(conn, second.analysis_card)
        assert kb.complete_task(conn, second.analysis_card, summary="РАЗБОР: без изменения")
        _fresh_run(conn, tid, after=_last_routed_at(conn, tid))
        assert kbl.lifetime_stats(conn, tid)["analysis_rounds"] >= kbl.ANALYSIS_MAX_ROUNDS
        third = kbl.escalate_if_stuck(conn, tid)
        assert third is not None and third.kind == "triage"
        assert third.analysis_card is None
        assert kb.get_task(conn, tid).status == "triage"
