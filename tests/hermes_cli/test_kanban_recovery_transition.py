"""The standard recovery entry (``hermes kanban unblock --recover-block``) runs
``block_triage.recover.run_transition`` behind ``kanban.recovery_transition``.

These tests drive the real CLI handler (``kanban_cli.kanban_command``) on an
isolated board and prove the six control scenarios go through the board instead
of the model-only script: АВ-1 (clarification + one claim), АВ-2 (dependency
gate), АВ-3 (one incident ID across a repeat), АВ-4 (one owner request, no
claim), АВ-5 (local work without a route), ПР-1 (refusal leaves state intact),
plus the flag-off equivalence (old path) and the local delivery receiver.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import kanban as kanban_cli
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    (home / "profiles" / "worker").mkdir(parents=True)
    (home / "profiles" / "worker" / "config.yaml").write_text("model: synthetic\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _set_flag(monkeypatch: pytest.MonkeyPatch, value: bool) -> None:
    from hermes_cli import kanban_recovery_transition as krt

    monkeypatch.setattr(krt, "enabled", lambda: value)


def _cli_unblock(task_id: str, event_id: int, evidence: str | None = None) -> int:
    args = argparse.Namespace(
        kanban_action="unblock", task_ids=[task_id], recover_block=event_id,
        repair_evidence=evidence, reason=None, board=None,
    )
    return kanban_cli.kanban_command(args)


_TITLE_SEQ = iter(range(1, 10_000))


def _blocked_card(conn, reason: str, kind: str = "transient", assignee: str = "worker") -> tuple[str, int]:
    # Unique title per card: create_task dedupes a live card by identical title.
    tid = kb.create_task(
        conn, title=f"synthetic recovery card {next(_TITLE_SEQ)}", assignee=assignee,
    )
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    assert kb.claim_task(conn, tid, claimer="worker") is not None
    assert kb.block_task(conn, tid, reason=reason, kind=kind) is True
    events = [e for e in kb.list_events(conn, tid) if e.kind == "blocked"]
    return tid, events[-1].id


def _decisions(conn, tid: str) -> list[dict]:
    return [e.payload for e in kb.list_events(conn, tid) if e.kind == "recovery_decision"]


def test_ab1_clarification_then_one_claim_and_repeat_noop(kanban_home, monkeypatch, capsys):
    """АВ-1: an operator-supplied source gives one clarification, one claim, then repeat_noop."""
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        tid, ev = _blocked_card(conn, "не хватает поля: version", kind="needs_input")
        assert _cli_unblock(tid, ev, "src://missed-field") == 0
        assert kb.get_task(conn, tid).status == "ready"
        assert kb.claim_task(conn, tid, claimer="worker") is not None
        runs_after_claim = len(kb.list_runs(conn, tid))
        rows = _decisions(conn, tid)
        assert rows[0]["modelled_action"] == "claim"
        assert rows[0]["action"] == "resumed"
        assert rows[0]["evidence_locator"] == "src://missed-field"
        assert rows[0]["clarification_ref"] == "src://missed-field"

        # The same event again (card is already released): no second attempt.
        assert _cli_unblock(tid, ev, "src://missed-field") == 0
        rows = _decisions(conn, tid)
        assert [r["modelled_action"] for r in rows][-1] == "repeat_noop"
        assert len(kb.list_runs(conn, tid)) == runs_after_claim


def test_ab2_dependency_gate_blocks_claim_until_parent_is_done(kanban_home, monkeypatch):
    """АВ-2: an open parent keeps the card parked; closing it releases the claim."""
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        parent = kb.create_task(conn, title="parent", assignee="worker")
        tid = kb.create_task(conn, title="child", assignee="worker", parents=[parent])
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
        assert kb.block_task(conn, tid, reason="ждёт родителя", kind="dependency") is True
        ev = [e for e in kb.list_events(conn, tid) if e.kind == "dependency_wait"][-1].id
        assert kb.get_task(conn, tid).status == "todo"
        assert kb.claim_task(conn, tid, claimer="worker") is None  # parent gate holds

        assert _cli_unblock(tid, ev, "src://parent-result") == 0
        first = _decisions(conn, tid)[-1]
        assert first["modelled_action"] == "wait_parent"
        assert first["action"] == "unchanged"
        assert kb.get_task(conn, tid).status == "todo"

        kb.complete_task(conn, parent, summary="parent done")
        assert _cli_unblock(tid, ev, "src://parent-result") == 0
        assert kb.get_task(conn, tid).status in {"ready", "todo"}
        last = _decisions(conn, tid)[-1]
        assert last["modelled_action"] in {"claim", "retry_assignee", "clarify"}
        assert last["action"] == "resumed"


def test_ab3_repeat_keeps_one_incident_id(kanban_home, monkeypatch):
    """АВ-3: a repeat of the same event is journaled with the SAME incident ID (repeat_noop)."""
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        tid, ev = _blocked_card(conn, "connection reset synthetic")
        assert _cli_unblock(tid, ev, "src://confirmed-repair") == 0
        first = _decisions(conn, tid)[-1]
        assert first["modelled_action"] == "retry_assignee"
        assert first["action"] == "resumed"
        assert first["incident"].startswith("INC-")

        # Same event again, same input: one incident, no new attempt.
        assert _cli_unblock(tid, ev, "src://confirmed-repair") == 0
        rows = _decisions(conn, tid)
        assert rows[-1]["modelled_action"] == "repeat_noop"
        assert rows[-1]["incident"] == first["incident"]
        assert {r["incident"] for r in rows} == {first["incident"]}
        assert len(rows) == 2


def test_ab4_one_owner_request_without_claim(kanban_home, monkeypatch):
    """АВ-4: without an admitted source no card is claimed; the model asks once."""
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        tid, ev = _blocked_card(conn, "нет данных для выбора", kind="needs_input")
        # No --repair-evidence: the source locator is not admitted.
        assert _cli_unblock(tid, ev) == 0
        assert kb.get_task(conn, tid).status == "blocked"
        rows = _decisions(conn, tid)
        assert rows[-1]["modelled_action"] == "ask_owner"
        assert rows[-1]["action"] == "unchanged"
        # A second evaluation of the same episode never sends a second request.
        assert _cli_unblock(tid, ev) == 0
        rows = _decisions(conn, tid)
        assert rows[-1]["modelled_action"] in {"ask_owner_skip", "repeat_noop"}


def test_ab5_no_route_keeps_work_local_without_delivery(kanban_home, monkeypatch):
    """АВ-5: a card whose assignee has no route is never claimed; work stays local."""
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        tid, ev = _blocked_card(conn, "обработать без маршрута", kind="capability",
                                assignee="delivery-worker")
        assert _cli_unblock(tid, ev, "src://y") == 0
        assert kb.get_task(conn, tid).status == "blocked"
        rows = _decisions(conn, tid)
        assert rows[-1]["cause"] == "нет маршрута доставки"
        assert rows[-1]["modelled_action"] == "interne_work"
        assert rows[-1]["action"] == "unchanged"
        assert len(kb.list_runs(conn, tid)) == 1


def test_pr1_forbidden_actor_leaves_state_unchanged(kanban_home, monkeypatch):
    """Workers cannot invoke the orchestrator-only standard recovery entry."""
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        tid, ev = _blocked_card(conn, "действие над защищённым объектом", kind="capability")
        before = (kb.get_task(conn, tid), kb.list_events(conn, tid), kb.list_runs(conn, tid))
        monkeypatch.setenv("HERMES_KANBAN_TASK", tid)
        assert _cli_unblock(tid, ev, "src://protected") != 0
        after = (kb.get_task(conn, tid), kb.list_events(conn, tid), kb.list_runs(conn, tid))
        assert before == after


def test_confirmation_after_missing_evidence_releases_shared_failure_once(kanban_home, monkeypatch):
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        other, other_ev = _blocked_card(conn, "connection reset synthetic")
        assert _cli_unblock(other, other_ev, "src://repair") == 0
        tid, ev = _blocked_card(conn, "connection reset synthetic")
        initial_runs = len(kb.list_runs(conn, tid))
        assert _cli_unblock(tid, ev) == 0
        assert kb.get_task(conn, tid).status == "blocked"
        assert _cli_unblock(tid, ev, "src://repair") == 0
        assert kb.get_task(conn, tid).status == "ready"
        assert _decisions(conn, tid)[-1]["modelled_action"] == "probe"
        assert _decisions(conn, tid)[-1]["action"] == "resumed"
        assert kb.claim_task(conn, tid, claimer="worker") is not None
        assert kb.complete_task(conn, tid, summary="accepted")
        assert _cli_unblock(tid, ev, "src://repair") == 0
        assert len(kb.list_runs(conn, tid)) == initial_runs + 1
        assert _decisions(conn, tid)[-1]["modelled_action"] == "repeat_noop"


def test_ab_old_path_and_new_path_differ_on_the_repeat(kanban_home, monkeypatch):
    """A/B on a fresh card each: the old path drops the repeat, the new path journals it.

    Both paths are driven through the same standard entry on a fresh board card
    blocked with the resolved cause ``connection reset synthetic``. The old path
    (flag off, ``recovery_decision``) accepts the first event and then refuses
    the re-evaluated repeat as ``stale_block`` with no journal row; the new path
    (flag on, ``run_transition``) journals ``retry_assignee`` then ``repeat_noop``
    with the SAME incident ID and leaves the attempt count unchanged.
    """
    outcomes = {}
    for label, flag in (("old", False), ("new", True)):
        _set_flag(monkeypatch, flag)
        with kbc.connect_closing() as conn:
            tid, ev = _blocked_card(conn, "connection reset synthetic")
            assert _cli_unblock(tid, ev, "src://confirmed-repair") == 0
            first = _decisions(conn, tid)[-1]
            # repeat: re-block the same cause, evaluate the same resolved cause again
            with kb.write_txn(conn):
                conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
            assert kb.claim_task(conn, tid, claimer="worker") is not None
            kb.block_task(conn, tid, reason="connection reset synthetic", kind="transient")
            ev2 = [e for e in kb.list_events(conn, tid)
                   if e.kind in {"blocked", "block_loop_detected"}][-1].id
            rc2 = _cli_unblock(tid, ev2, "src://confirmed-repair")
            outcomes[label] = {
                "first_incident": first["incident"],
                "first_modelled": first.get("modelled_action"),
                "repeat_rc": rc2,
                "repeat_actions": [r.get("modelled_action") for r in _decisions(conn, tid)],
                "repeat_incidents": {r["incident"] for r in _decisions(conn, tid)},
                "runs": len(kb.list_runs(conn, tid)),
            }

    assert outcomes["old"]["first_modelled"] is None          # no model action recorded
    assert outcomes["old"]["repeat_rc"] == 1                  # repeat refused
    assert outcomes["old"]["repeat_actions"] == [None]        # nothing journalled for it
    assert outcomes["new"]["first_modelled"] == "retry_assignee"
    assert outcomes["new"]["repeat_rc"] == 0                  # repeat accepted, as a no-op
    assert outcomes["new"]["repeat_actions"] == ["retry_assignee", "repeat_noop"]
    # One incident ID across the episode and its repeat (АВ-3).
    assert outcomes["new"]["repeat_incidents"] == {outcomes["new"]["first_incident"]}
    assert outcomes["new"]["first_incident"] == outcomes["old"]["first_incident"]


def test_local_receiver_completes_end_to_end_chain_without_network(kanban_home, monkeypatch):
    """A completed child publishes its artifact path; local does not attach a copy."""
    from gateway.kanban_watchers import GatewayKanbanWatchersMixin
    from gateway.session_events import SessionEvents
    from gateway.session_local import LocalSessionAdapter

    monkeypatch.setenv("HERMES_MEDIA_DELIVERY_STRICT", "0")
    stream = SessionEvents()
    epoch, cursor = stream.watermark()
    chat = "local-receiver-1"
    adapter = LocalSessionAdapter(SimpleNamespace(sessions={chat: SimpleNamespace(event_stream=stream)}))
    journal = kanban_home / "logs" / "notify-delivery.jsonl"
    _set_flag(monkeypatch, True)
    with kbc.connect_closing() as conn:
        parent = kb.create_task(conn, title="parent", assignee="worker")
        tid = kb.create_task(conn, title="child", assignee="worker", parents=[parent])
        readiness_before = {"parent": kb.get_task(conn, parent).status,
                            "child": kb.get_task(conn, tid).status}
        print("LOCAL_READY_BEFORE=" + json.dumps(readiness_before, sort_keys=True))
        assert readiness_before["parent"] != "done" and readiness_before["child"] == "todo"
        assert kb.complete_task(conn, parent, summary="parent complete")
        kb.recompute_ready(conn)
        readiness_after = {"parent": kb.get_task(conn, parent).status,
                           "child": kb.get_task(conn, tid).status}
        print("LOCAL_READY_AFTER=" + json.dumps(readiness_after, sort_keys=True))
        assert readiness_after == {"parent": "done", "child": "ready"}
        assert kb.claim_task(conn, tid, claimer="worker") is not None
        assert kb.block_task(conn, tid, reason="connection reset synthetic", kind="transient")
        ev = [e for e in kb.list_events(conn, tid) if e.kind == "blocked"][-1].id
        kbn.add_notify_sub(conn, task_id=tid, platform="local", chat_id=chat)
        assert _cli_unblock(tid, ev, "src://confirmed-repair") == 0
        assert kb.claim_task(conn, tid, claimer="worker") is not None
        artifact = kanban_home / "result.txt"
        artifact.write_text("synthetic accepted artifact\n")
        source_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
        assert kb.request_review(conn, tid, summary="ready for independent review", reviewer="reviewer")
        assert kb.get_task(conn, tid).status == "review"
        def snapshot():
            return {
                "status": kb.get_task(conn, tid).status,
                "events": [{"id": e.id, "kind": e.kind, "payload": e.payload}
                           for e in kb.list_events(conn, tid)],
                "stream": stream.since(epoch, cursor)["events"],
                "journal": [json.loads(line) for line in journal.read_text().splitlines()]
                           if journal.exists() else [],
                "journal_exists": journal.exists(),
            }

        before = snapshot()
        print("LOCAL_SNAPSHOT_BEFORE=" + json.dumps(before, ensure_ascii=False, sort_keys=True))
        assert before["status"] == "review"
        assert any(e["kind"] == "claimed" for e in before["events"])
        assert not any(e["kind"] == "completed" for e in before["events"])
        assert not before["stream"] and not before["journal_exists"]
        implementation_run = kb.get_task(conn, tid).current_run_id
        review_claim = kb.claim_review_task(conn, tid, claimer="reviewer")
        assert review_claim is not None and review_claim.claim_lock == "reviewer"
        assert review_claim.current_run_id != implementation_run
        assert kb.complete_task(conn, tid, summary="review accepted",
                                metadata={"verdict": "accepted", "artifacts": [str(artifact)]})
        _, events = kbn.unseen_events_for_sub(conn, task_id=tid, platform="local", chat_id=chat,
                                             kinds=["completed"])
        assert [e.kind for e in events] == ["completed"]
        files_before_delivery = {p for p in kanban_home.rglob("*") if p.is_file() and p.name == artifact.name}
        outcome = asyncio.run(GatewayKanbanWatchersMixin()._deliver_kanban_artifacts(
            adapter=adapter, chat_id=chat, metadata={}, event_payload=events[0].payload,
            task=kb.get_task(conn, tid), event_kind="completed"))
        frames = stream.since(epoch, cursor)["events"]
        assert len(frames) == 1 and frames[0]["type"] == "message.interim"
        text = frames[0]["payload"]["text"]
        assert "ИТОГ · ПРОВЕРЕНО" in text
        assert "БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ" not in text
        published = text.split('::preview{file="', 1)[1].split('"}', 1)[0]
        assert Path(published) == artifact
        assert {p for p in kanban_home.rglob("*") if p.is_file() and p.name == artifact.name} == files_before_delivery
        assert Path(published).is_file()
        assert hashlib.sha256(Path(published).read_bytes()).hexdigest() == source_hash
        assert outcome.startswith("unconfirmed:1/1")
        receipt = json.loads(journal.read_text().splitlines()[-1])
        assert receipt["task_id"] == tid and receipt["event_kind"] == "completed"
        assert receipt["platform"] == "local" and receipt["verdict"] == "failed"
        assert receipt["reason"] == "attachment-unsupported:1"
        after = snapshot()
        print("LOCAL_SNAPSHOT_AFTER=" + json.dumps(after, ensure_ascii=False, sort_keys=True))
        assert after["status"] == "done"
        assert [e["kind"] for e in after["events"]].count("completed") == 1
        assert after["journal_exists"] and after["journal"][-1] == receipt
        assert after["stream"] == frames
        print(f"LOCAL_PROBE path={published} sha256={source_hash} outcome={outcome} receipt={receipt}")
