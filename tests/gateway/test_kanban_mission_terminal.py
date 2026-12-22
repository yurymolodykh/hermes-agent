"""Tests for gateway.kanban_mission_terminal — the mission-terminal wake.

Covers the three acceptance criteria:
1. A closed 3-card mission resolves to ``mission_terminal``: the parent-session row is a real
   assistant wake (``deliver_wake``), the text carries all 3 ids and every artifact as an
   absolute ``::preview{file=...}`` path, and the number of paths equals the number of
   artifacts declared on the cards.
2. Negative control: a mission with one ``blocked`` card is NOT "всё готово" — the guard
   refuses to deliver and the unclosed card is listed.
3. Journaling: a ``mission_terminal`` row records the delivery outcome; no ``passive_local:final``
   row is written for it.
"""

import asyncio
import json
import os
import sqlite3

import pytest

from gateway import kanban_mission_terminal as k


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            body TEXT,
            assignee TEXT,
            status TEXT NOT NULL,
            priority INTEGER DEFAULT 0,
            created_by TEXT,
            created_at INTEGER NOT NULL,
            started_at INTEGER,
            completed_at INTEGER,
            workspace_kind TEXT NOT NULL DEFAULT 'scratch',
            session_id TEXT,
            result TEXT,
            consecutive_failures INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE task_links (
            parent_id TEXT NOT NULL,
            child_id TEXT NOT NULL,
            PRIMARY KEY (parent_id, child_id)
        );
        CREATE TABLE task_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            run_id INTEGER,
            kind TEXT NOT NULL,
            payload TEXT,
            created_at INTEGER NOT NULL
        );
        """
    )


def _add_card(conn, tid, *, status, assignee="a1", result="", artifacts=(), title="t",
              parent=None, completed_payload=True):
    conn.execute(
        "INSERT INTO tasks (id,title,status,assignee,created_at,result) VALUES (?,?,?,?,?,?)",
        (tid, title, status, assignee, 1, result),
    )
    if parent:
        conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?,?)", (parent, tid))
    if artifacts:
        payload = {"artifacts": list(artifacts)} if completed_payload else {}
        conn.execute(
            "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?,?,?,?)",
            (tid, "completed", json.dumps(payload), 2),
        )
    return tid


def _ro(conn):
    conn.execute("PRAGMA query_only = ON")
    return conn


class _PushAdapter:
    """An adapter stub with the ``supports_async_delivery`` flag ``adapter_supports_push`` reads."""

    def __init__(self, push: bool = True):
        self.supports_async_delivery = push


def _fake_source():
    """A stand-in parent ``SessionSource`` for a push-capable wake (deliver_wake is patched)."""
    return {"platform": "local", "chat_id": "sess-parent"}


def _closed_mission():
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    root = _add_card(conn, "m1", status="done", assignee="owner", result="Миссия выполнена",
                     artifacts=["/home/a/mission.pdf", "/home/a/mission.md"])
    # Without an event row for the root's own artifacts use the task event payload only for the
    # leaves; the root carries none, leaves carry theirs.
    _add_card(conn, "m1b", status="done", parent="m1", artifacts=["/home/a/child1.md"], completed_payload=True)
    _add_card(conn, "m1c", status="done", parent="m1", artifacts=["/home/a/child2.xlsx"], completed_payload=True)
    _ro(conn)
    return conn, root


def test_mission_is_terminal_closed_mission():
    conn, root = _closed_mission()
    terminal, unclosed = k.mission_is_terminal(conn, root)
    assert terminal is True
    assert unclosed == []


def test_collect_mission_composition_and_artifacts():
    conn, root = _closed_mission()
    summary = k.collect_mission(conn, root)
    assert summary["root"] == "m1"
    assert summary["terminal"] is True
    card_ids = {c["id"] for c in summary["cards"]}
    assert card_ids == {"m1", "m1b", "m1c"}
    # Every artifact declared on the cards is present as an absolute path.
    assert set(summary["artifacts"]) == {"/home/a/mission.pdf", "/home/a/mission.md",
                                        "/home/a/child1.md", "/home/a/child2.xlsx"}
    assert summary["unclosed"] == []


def test_render_mission_carries_ids_and_preview_paths():
    conn, root = _closed_mission()
    summary = k.collect_mission(conn, root)
    text = k.render_mission(summary)
    for tid in ("m1", "m1b", "m1c"):
        assert tid in text
    # Every artifact is an absolute ::preview path; the count of rendered paths equals the
    # artifact count (acceptance: число путей равно числу артефактов в tasks).
    preview_lines = [ln for ln in text.splitlines() if ln.startswith("::preview{file=")]
    paths = [ln[len('::preview{file="'):-2] for ln in preview_lines]  # strip ::preview{file=" ... "}
    assert set(paths) == set(summary["artifacts"])
    assert len(paths) == len(summary["artifacts"])


def test_negative_control_blocked_card_not_terminal():
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    _add_card(conn, "m1", status="done", assignee="owner", result="почти готово")
    _add_card(conn, "m1b", status="done", parent="m1")
    _add_card(conn, "m1c", status="blocked", parent="m1")
    _ro(conn)
    terminal, unclosed = k.mission_is_terminal(conn, "m1")
    assert terminal is False
    assert "m1c" in unclosed
    summary = k.collect_mission(conn, "m1")
    assert summary["terminal"] is False
    # The "всё готово" gate refuses.
    assert k.should_deliver_mission(summary) is False
    # The notifier would NOT route "всё готово" while a card is open.
    assert "всё готово" not in k.render_mission(summary)
    assert "Незакрытые карточки: m1c" in k.render_mission(summary)


def test_deliver_mission_terminal_wakes_assistant_and_journals(monkeypatch):
    conn, root = _closed_mission()
    calls = []

    async def fake_deliver_wake(runner, *, text, session_id, profile=None,
                               notification_category="result", metadata=None, **kw):
        calls.append({"text": text, "session_id": session_id, "metadata": metadata,
                      "category": notification_category})

    recorded = []

    def fake_record_delivered(**kw):
        recorded.append(kw)

    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered", fake_record_delivered)

    runner = object()  # a push-capable adapter (supports_async_delivery defaults True); must get a source
    reason = asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id=root, session_id="sess-parent",
        profile=None, metadata={"kanban_card_id": root},
        source=_fake_source(),
    ))

    assert reason == "mission_terminal"
    assert len(calls) == 1
    assert calls[0]["session_id"] == "sess-parent"
    # Acceptance 1: the wake (not passive) row — deliver_wake is invoked, which is what makes
    # role=assistant in the parent session (persist_kanban_passive_delivery is NOT).
    assert all(c["metadata"] is not None for c in calls)
    text = calls[0]["text"]
    for tid in ("m1", "m1b", "m1c"):
        assert tid in text
    n_preview = len([ln for ln in text.splitlines() if ln.startswith("::preview{file=")])
    summary = k.collect_mission(conn, root)
    # Default platform is ``local`` → human итог: at most ONE preview (not a preview per artifact).
    assert text == k.render_mission(summary, digest=k.DIGEST_HUMAN)
    assert n_preview <= 1
    # Acceptance 3: journal row present, reason mission_terminal, NO passive_local:final.
    assert recorded, "journal row must exist"
    assert all(r["reason"] == "mission_terminal" for r in recorded)
    assert all(r["event_kind"] == "mission_terminal" for r in recorded)
    assert not any(r["reason"] == "passive_local:final" for r in recorded)


def test_deliver_mission_terminal_falls_back_after_n_failures(monkeypatch):
    conn, root = _closed_mission()
    fails = {"n": 0}

    async def fake_deliver_wake(runner, **kw):
        fails["n"] += 1
        raise RuntimeError("no such session")

    recorded = []
    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: (recorded.append(kw), True)[1])

    runner = _PushAdapter(push=False)  # non-push: no SessionSource required; wake fails -> telegram fallback
    reason = asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id=root, session_id="sess-parent"))

    # N wake turns failed -> telegram fallback journal.
    assert reason == "mission_terminal:fallback"
    assert fails["n"] == k.FALLBACK_ATTEMPTS
    fallback_rows = [r for r in recorded if r["reason"] == "mission_terminal:fallback"]
    assert fallback_rows
    assert all(r["platform"] == "telegram" for r in fallback_rows)
    assert all(r["chat_id"] == k.FALLBACK_TELEGRAM_CHAT for r in fallback_rows)
    assert not any(r["reason"] == "passive_local:final" for r in recorded)


def test_push_adapter_with_source_wakes_no_fallback_no_valueerror(monkeypatch, tmp_path):
    """Regression (mission_terminal wake to a push-capable parent): a push-capable adapter (desktop
    local) with a supplied SessionSource must NOT raise ValueError and must NOT fall back to
    telegram — the journal reason is ``mission_terminal``, and a repeat of the same component is
    ``mission_terminal:dedup`` (the defect: source was never passed, so every mission wake dropped
    to ``mission_terminal:fallback``)."""
    conn, root = _closed_mission()
    calls = []

    async def fake_deliver_wake(runner, *, text, session_id, source=None, **kw):
        calls.append({"session_id": session_id, "source": source})

    recorded = []
    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: recorded.append(kw))

    runner = _PushAdapter(push=True)
    dedup = tmp_path / "dedup.log"
    reason = asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=dedup))
    # Delivery landed in the parent (wake called with the passed source), reason mission_terminal.
    assert reason == "mission_terminal"
    assert len(calls) == 1
    assert calls[0]["source"] == _fake_source()
    assert not any(r["reason"] == "mission_terminal:fallback" for r in recorded)
    # Repeat of the same component is dedup'ed, no second send, no fallback.
    again = asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=dedup))
    assert again == "mission_terminal:dedup"
    assert len(calls) == 1


def test_push_adapter_without_source_raises_loudly(monkeypatch):
    """Contract guard: a push-capable adapter with NO SessionSource is a programming error — it
    raises (never silently burns retries into the telegram fallback)."""
    conn, root = _closed_mission()
    recorded = []
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: recorded.append(kw))
    runner = _PushAdapter(push=True)
    with pytest.raises(ValueError):
        asyncio.run(k.deliver_mission_terminal(
            runner, db_path=conn, root_id=root, session_id="sess-parent"))
    # The loud raise must NOT have journaled a fallback that never happened.
    assert not any(r["reason"] == "mission_terminal:fallback" for r in recorded)


def test_module_read_only_probe_nonempty(tmp_path):
    """The read-only probe route: collect on the live board shape yields non-empty output."""
    conn, root = _closed_mission()
    summary = k.collect_mission(conn, root)
    out = k.render_mission(summary)
    assert out.strip() != ""
    assert "Миссия" in out


def _three_root_component():
    """A connected component with THREE roots (no open ancestor each) sharing a child.

    r1, r2, r3 have no parent (each is a mission root); each parents a shared child ``w`` so the
    undirected ``task_links`` graph is one connected component = one mission. All are closed.
    """
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    for r in ("r1", "r2", "r3"):
        _add_card(conn, r, status="done", assignee="a1", result="готово")
    # shared child connects the three roots into one component
    _add_card(conn, "w", status="done", parent="r1", artifacts=["/home/a/w.md"])
    conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?,?)", ("r2", "w"))
    conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?,?)", ("r3", "w"))
    _ro(conn)
    return conn


def test_one_component_three_roots_one_delivery(monkeypatch, tmp_path):
    """Acceptance 1 (dedup): a 3-root connected component closes -> exactly ONE mission_terminal
    delivery; the other two roots return ``mission_terminal:dedup`` and add no delivery row."""
    conn = _three_root_component()
    calls = []

    async def fake_deliver_wake(runner, *, text, session_id, **kw):
        calls.append(session_id)

    recorded = []
    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: recorded.append(kw))

    runner = _PushAdapter(push=False)  # dedup path; a non-push wake succeeds via the self-post route
    dedup = tmp_path / "dedup.log"
    reasons = []
    for root in ("r1", "r2", "r3"):
        reasons.append(asyncio.run(k.deliver_mission_terminal(
            runner, db_path=conn, root_id=root, session_id=f"sess-{root}",
            dedup_path=dedup)))
    # The component is one mission: exactly one wake, exactly one mission_terminal journal row,
    # the rest dedup'ed with no new row and no extra send.
    assert reasons == ["mission_terminal", k.REASON_DEDUP, k.REASON_DEDUP]
    assert len(calls) == 1
    terminal_rows = [r for r in recorded if r["reason"] == "mission_terminal"]
    assert len(terminal_rows) == 1, f"expected exactly one delivery row, got {len(terminal_rows)}"
    assert not any(r["reason"] == k.REASON_FALLBACK for r in recorded)
    # Durable state survived: the marker file exists and a fresh delivery (simulating a restart)
    # is still dedup'ed without sending again.
    assert dedup.is_file()
    reasons2 = asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id="r2", session_id="sess-r2-again", dedup_path=dedup))
    assert reasons2 == k.REASON_DEDUP
    assert len(calls) == 1


def test_durable_dedup_survives_restart(monkeypatch, tmp_path):
    """Durability (acceptance 1): the once-per-component marker is read from disk, so after a
    re-close the component does not re-send even when this is a different process's turn."""
    conn, _root = _closed_mission()  # root id is "m1"; only ``conn`` is used below
    calls = []

    async def fake_deliver_wake(runner, *, text, session_id, **kw):
        calls.append(session_id)

    recorded = []
    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: recorded.append(kw))

    runner = _PushAdapter(push=False)  # a non-push wake; the durable marker dedups the "restart"
    dedup = tmp_path / "dedup.log"
    # First process: delivers and records the component.
    reasons = [asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id="m1", session_id="s-1", dedup_path=dedup))]
    # "Restart": a second invocation (same durable marker on disk) must NOT re-send.
    reasons.append(asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id="m1", session_id="s-2", dedup_path=dedup)))
    assert reasons == ["mission_terminal", k.REASON_DEDUP]
    assert len(calls) == 1
    assert len([r for r in recorded if r["reason"] == "mission_terminal"]) == 1


def test_render_mission_groups_by_assignee():
    """Readability (acceptance 2): cards render grouped by исполнитель, ids keep their assignee."""
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    _add_card(conn, "m1", status="done", assignee="alice", result="готово")
    _add_card(conn, "b1", status="done", assignee="bob", parent="m1", artifacts=["/x/b.md"])
    _ro(conn)
    summary = k.collect_mission(conn, "m1")
    lines = k.render_mission(summary).splitlines()
    cards = [ln for ln in lines if ln.startswith("  ")]
    # Both cards present, each tagged with its own assignee.
    assert cards == ["  m1 · done · alice — готово", "  b1 · done · bob"]


def test_many_artifacts_truncated_to_file(tmp_path):
    """Readability (acceptance 3): a component with >30 artifacts keeps <=30 paths inline and
    writes the full list to a separate file whose path rides in the message; the file exists."""
    conn = sqlite3.connect(":memory:")
    _schema(conn)
    arts = [f"/data/art-{i:03d}.md" for i in range(k.MAX_INLINE_ARTIFACTS + 7)]
    _add_card(conn, "m1", status="done", assignee="a1", result="готово",
              artifacts=arts)
    _ro(conn)
    summary = k.collect_mission(conn, "m1")
    assert len(summary["artifacts"]) > k.MAX_INLINE_ARTIFACTS
    out = k.render_mission(summary, artifacts_path=tmp_path / "artifacts")
    preview_lines = [ln for ln in out.splitlines() if ln.startswith("::preview{file=")]
    assert len(preview_lines) == k.MAX_INLINE_ARTIFACTS, "only the first 30 paths stay inline"
    # The full-list file path is named in the message and physically exists (acceptance: test -f).
    full = [ln.split("полный перечень: ", 1)[1].strip() for ln in out.splitlines()
            if "полный перечень: " in ln]
    assert full, "message must name the full artifact-list file"
    assert os.path.isfile(full[0]), f"full artifact list file must exist: {full[0]}"
    with open(full[0], encoding="utf-8") as fh:
        written = [ln for ln in fh.read().splitlines() if ln]
    assert written == arts, "the file holds EVERY artifact path, in order"


# --- t_1d4fff59: a failed wake must durably persist into the parent session, not just Telegram ---


class _RecordingStore:
    def __init__(self):
        self.rows = []

    def append_to_transcript(self, session_id, message):
        self.rows.append((session_id, message))


class _FakeRunner:
    """A GatewayRunner stand-in: carries a ``session_store`` (used by persist_kanban_passive_delivery)."""

    def __init__(self, store=None):
        self.session_store = store if store is not None else _RecordingStore()


class _BrokenStore:
    def append_to_transcript(self, session_id, message):
        raise RuntimeError("storage_unavailable")


class _WakeErr(Exception):
    pass


def _failing_wake(monkeypatch):
    async def fake_deliver_wake(_adapter, **kw):
        raise _WakeErr("storage_unavailable")
    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)


def test_failed_wake_persists_history_and_journals_persisted(monkeypatch, tmp_path):
    """A closed mission whose wake fails is durably recorded INTO the parent session's history
    (the closing stays in its own session) and journals ``mission_terminal:persisted`` — even
    with no live route (the durable transcript row is what survives a closed window)."""
    conn, root = _closed_mission()
    recorded = []
    _failing_wake(monkeypatch)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: (recorded.append(kw), True)[1])
    runner = _FakeRunner()
    summary = k.collect_mission(conn, root)
    reason = asyncio.run(k.deliver_mission_terminal(
        object(), db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=tmp_path / "dedup.log", runner=runner))

    assert reason == "mission_terminal:persisted"
    # The full wake text (stamp + reports + artifacts) is in the parent session's history.
    assert len(runner.session_store.rows) == 1
    sess, message = runner.session_store.rows[0]
    assert sess == "sess-parent"
    # Default platform is ``local`` → the durable history row carries the HUMAN итог.
    assert message["content"] == k.render_mission(summary, digest=k.DIGEST_HUMAN)
    for tid in ("m1", "m1b", "m1c"):
        assert tid in message["content"]
    assert "mission.pdf" in message["content"]
    # It is a passive display row: never queued to the turn FIFO. Its kind is the VISIBLE Kanban
    # notice (t_549a3d6d), not the silent machinery row it used to be.
    assert message["role"] == "user"
    from gateway.wake import KANBAN_PASSIVE_DISPLAY_KIND
    assert message["display_kind"] == KANBAN_PASSIVE_DISPLAY_KIND
    # Journal row names the session, reason persisted.
    assert any(r["reason"] == "mission_terminal:persisted" for r in recorded)
    assert any(r["chat_id"] == "sess-parent" for r in recorded
               if r["reason"] == "mission_terminal:persisted")
    assert not any(r["reason"] == "mission_terminal:fail" for r in recorded)
    # Dedup is set: a repeat of the same component is dedup'ed without a second history row.
    again = asyncio.run(k.deliver_mission_terminal(
        object(), db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=tmp_path / "dedup.log", runner=runner))
    assert again == k.REASON_DEDUP
    assert len(runner.session_store.rows) == 1
    assert len([r for r in recorded if r["reason"] == "mission_terminal:persisted"]) == 1


def test_failed_wake_persisted_history_no_turn_no_fifo(monkeypatch, tmp_path):
    """Requirement 3: a FAILED wake that persists publishes a live interim frame AFTER the durable
    write (order), never starts an agent turn, and puts nothing in the turn queue."""
    conn, root = _closed_mission()
    recorded = []
    order = []
    published = []

    async def fake_deliver_wake(_adapter, **kw):
        order.append("wake")
        raise _WakeErr("no live route")

    def fake_publish(session_id, ev_type, payload):
        order.append("publish")
        published.append((session_id, ev_type, payload))

    store = _RecordingStore()
    orig_append = store.append_to_transcript

    def append_and_order(session_id, message):
        order.append("durable")
        orig_append(session_id, message)

    store.append_to_transcript = append_and_order
    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: (recorded.append(kw), True)[1])
    monkeypatch.setattr("gateway.session_plugin_rpc.publish_session_event", fake_publish)
    runner = _FakeRunner(store)

    reason = asyncio.run(k.deliver_mission_terminal(
        object(), db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=tmp_path / "dedup.log", runner=runner))

    assert reason == "mission_terminal:persisted"
    # Durable write happened BEFORE the live publish (order is load-bearing).
    assert "durable" in order and "publish" in order
    assert order.index("durable") < order.index("publish")
    # The published interim frame matches the durable row's correlation id and text.
    assert published and published[0][1] == "message.interim"
    assert published[0][2]["text"] == store.rows[0][1]["content"]
    assert published[0][2]["message_uid"] == store.rows[0][1]["display_metadata"]["message_uid"]
    # No agent turn / no FIFO: the transcript row is a passive display row, never 'user' turn.
    from gateway.wake import KANBAN_PASSIVE_DISPLAY_KIND
    assert store.rows[0][1]["display_kind"] == KANBAN_PASSIVE_DISPLAY_KIND


def test_failed_wake_persisted_and_telegram_both_available(monkeypatch, tmp_path):
    """Requirement 4 (history OK × Telegram OK): both channels work, journal shows persisted, the
    event is not lost, the tick does not raise."""
    conn, root = _closed_mission()
    recorded = []
    _failing_wake(monkeypatch)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: (recorded.append(kw), True)[1])
    runner = _FakeRunner()
    reason = asyncio.run(k.deliver_mission_terminal(
        object(), db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=tmp_path / "dedup.log", runner=runner))
    assert reason == "mission_terminal:persisted"
    assert len(runner.session_store.rows) == 1
    assert any(r["reason"] == "mission_terminal:persisted" for r in recorded)


def test_failed_wake_history_broken_telegram_ok_falls_back(monkeypatch, tmp_path):
    """Requirement 4 (history NOT available × Telegram OK): a broken history write must NOT cancel
    the telegram copy — the outcome is ``mission_terminal:fallback`` and the event still leaves."""
    conn, root = _closed_mission()
    recorded = []
    _failing_wake(monkeypatch)
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        lambda **kw: (recorded.append(kw), True)[1])
    runner = _FakeRunner(_BrokenStore())
    reason = asyncio.run(k.deliver_mission_terminal(
        object(), db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=tmp_path / "dedup.log", runner=runner))
    assert reason == "mission_terminal:fallback"
    assert any(r["reason"] == "mission_terminal:fallback" for r in recorded)
    assert not any(r["reason"] == "mission_terminal:fail" for r in recorded)


def test_failed_wake_history_and_telegram_both_fail(monkeypatch, tmp_path):
    """Requirement 4 (history NOT available × Telegram NOT available): journal ``mission_terminal:fail``
    with the reason — never a silent loss, never a raise into the tick."""
    conn, root = _closed_mission()
    recorded = []
    _failing_wake(monkeypatch)

    class _JournalNever:
        def _record(self, **kw):
            recorded.append(kw)
            return False
    monkeypatch.setattr("gateway.owner_delivery_policy.record_delivered",
                        _JournalNever()._record)
    runner = _FakeRunner(_BrokenStore())

    reason = asyncio.run(k.deliver_mission_terminal(
        object(), db_path=conn, root_id=root, session_id="sess-parent",
        source=_fake_source(), dedup_path=tmp_path / "dedup.log", runner=runner))
    assert reason == "mission_terminal:fail"
    # The fail row carries the reason — the event is not silently lost; the component is NOT marked
    # delivered, so a later close can try again.
    fail_rows = [r for r in recorded if r["reason"] == "mission_terminal:fail"]
    assert fail_rows and all(r.get("outcome") for r in fail_rows)


# --- t_295b0b5a: human mission итог for the desktop ``local`` channel + status folding -----------


def _spec_like_summary() -> dict:
    """A summary shaped like the real t_a8e0d86f data: 14 cards, 18 artifact paths with the
    measured service residue (2 copies of one HTML, a build .py, 5 QA-reports, 7 screenshots,
    plus the business finals) — so the human итог acceptance probe has the real shape."""
    arts = [
        # business finals (2-3 business files incl. a duplicate HTML copy + executive summary)
        "/home/hermes/.../09-web/vleo-eco-synthesis/vleo-full-analysis.html",
        "/home/hermes/github-downloads/vleo_economics/out/rgz-2026-12-vleo-eco/vleo-full-analysis.html",  # duplicate of the same final
        "/home/hermes/.../09-web/vleo-eco-synthesis/vleo-full-analysis.pdf",
        "/home/hermes/.../09-web/vleo-eco-synthesis/executive-summary.md",
        "/home/hermes/.../09-web/vleo-eco-synthesis/executive-summary.html",
        # service residue to exclude
        "/home/hermes/.../09-web/vleo-eco-synthesis/build_exec_new.py",
        "/home/hermes/.../qa/report-1.md",
        "/home/hermes/.../qa/report-2.md",
        "/home/hermes/.../qa/report-3.md",
        "/home/hermes/.../qa/report-4.md",
        "/home/hermes/.../qa/report-5.md",
        "/home/hermes/.../screenshots/shot-1.png",
        "/home/hermes/.../screenshots/shot-2.png",
        "/home/hermes/.../screenshots/shot-3.png",
        "/home/hermes/.../screenshots/shot-4.png",
        "/home/hermes/.../screenshots/shot-5.png",
        "/home/hermes/.../screenshots/shot-6.png",
        "/home/hermes/.../screenshots/shot-7.png",
    ]
    cards = []
    for i in range(14):
        cards.append({"id": f"t_{i:02d}", "assignee": f"{7:02d}-document-producer", "status": "done",
                      "verdict": f"Полный итог подготовлен и приложен. Отчёт: /r/{i}.md" if i < 6
                                 else "Миссия подготовлена: отчёт и справка сданы"})
    return {"root": "t_00", "terminal": True, "cards": cards, "artifacts": arts, "unclosed": []}


def test_mission_digest_mode_defaults():
    # Desktop ``local`` defaults to human; everything else (telegram) stays legacy; an explicit
    # config value wins.
    assert k.mission_digest_mode("local") == k.DIGEST_HUMAN
    assert k.mission_digest_mode("telegram") == k.DIGEST_LEGACY
    assert k.mission_digest_mode("local", config_value="legacy") == k.DIGEST_LEGACY
    assert k.mission_digest_mode("telegram", config_value="human") == k.DIGEST_HUMAN


def test_select_business_artifacts_excludes_service_and_dupes():
    business = k.select_business_artifacts(_spec_like_summary()["artifacts"])
    # QA/screenshots/build-.py are excluded; the duplicate HTML collapses to one canonical copy.
    joined = "\n".join(business).lower()
    assert "/qa/" not in joined
    assert "/screenshots/" not in joined
    assert not any(p.endswith(".py") for p in business)
    # The duplicate HTML final (same basename in two dirs) collapses to exactly one canonical copy.
    dup = [p for p in business if p.endswith("vleo-full-analysis.html")]
    assert len(dup) == 1, f"duplicate final must collapse to one: {dup}"
    # Business finals survive: итоговый документ and executive summary are present.
    names = {p.split("/")[-1] for p in business}
    assert "vleo-full-analysis.html" in names
    assert "executive-summary.md" in names


def test_render_mission_human_acceptance_shape(tmp_path):
    """Acceptance 1: the ``local`` итог is ≤2500 chars, ≤1 ``::preview``, has no qa/screenshots/.py
    or duplicate final, and names the full-digest file that physically holds 14 cards + all paths."""
    summary = _spec_like_summary()
    out = k.render_mission(summary, artifacts_path=tmp_path / "dir", digest=k.DIGEST_HUMAN)
    assert len(out) <= 2500, f"human итог too long: {len(out)}"
    n_preview = out.count("::preview{file=")
    assert n_preview <= 1
    # The criterion is about *paths*: the file list must not carry qa/screenshots/.py paths.
    fileblock = out.split("Файлы:", 1)[1].split("Полный дайджест:", 1)[0] if "Файлы:" in out else ""
    assert "/qa/" not in fileblock
    assert "/screenshots/" not in fileblock
    assert not any(ln.strip().endswith(".py") for ln in fileblock.splitlines())
    # Full digest file: named in the message, physically exists, holds 14 card lines + all 18 paths.
    digest_path = [ln.split("Полный дайджест: ", 1)[1].strip() for ln in out.splitlines()
                  if ln.startswith("Полный дайджест: ")]
    assert digest_path, "message must name the full-digest file"
    with open(digest_path[0], encoding="utf-8") as fh:
        text = fh.read()
    card_lines = [ln for ln in text.splitlines() if " :: " in ln]
    assert len(card_lines) == 14
    for path in summary["artifacts"]:
        assert path in text, f"full digest must keep every path: {path}"


def test_render_mission_legacy_keeps_one_preview_per_artifact():
    """Acceptance 3: legacy keeps the historical one-``::preview``-per-artifact wall."""
    summary = _spec_like_summary()
    out = k.render_mission(summary, digest=k.DIGEST_LEGACY)
    n_preview = out.count("::preview{file=")
    assert n_preview == len(summary["artifacts"])


def test_fold_status_events_one_line_not_n():
    """Acceptance 4: N status-change events across a mission fold into ONE summary line, not N."""
    line = k.fold_status_events(_spec_like_summary()["cards"])
    assert line.startswith("Этап закрыт: 14 карточек — ")
    # The counts by исполнитель profile prefix sum to the number of cards.
    counts_part = line.split("— ", 1)[1]
    assert "07: " in counts_part
    total = sum(int(seg.split(": ")[1]) for seg in counts_part.split(", "))
    assert total == 14
    import re as _re
    assert _re.fullmatch(r"Этап закрыт: 14 карточек — (07: \d+(, 07: \d+)*)", line)
    # A mission with nothing closed folds to nothing (no line).
    assert k.fold_status_events([{"id": "x", "status": "running"}]) == ""


def test_mission_digest_config_reader_never_raises_and_respects_value(monkeypatch):
    """The digest switch reads ``kanban.mission_terminal.digest``; an unreadable config keeps the
    platform default."""
    import gateway.kanban_mission_terminal as _km
    monkeypatch.setattr("hermes_cli.config.load_config",
                        lambda: {"kanban": {"mission_terminal": {"digest": "legacy"}}})
    assert _km._digest_config_value() == "legacy"
    monkeypatch.setattr("hermes_cli.config.load_config", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert _km._digest_config_value() is None



