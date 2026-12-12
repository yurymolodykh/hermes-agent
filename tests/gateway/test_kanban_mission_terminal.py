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

    runner = object()  # deliver_wake is monkeypatched; the runner is only passed through.
    reason = asyncio.run(k.deliver_mission_terminal(
        runner, db_path=conn, root_id=root, session_id="sess-parent",
        profile=None, metadata={"kanban_card_id": root},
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
    assert n_preview == len(summary["artifacts"]) == 4  # paths == artifacts count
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
                        lambda **kw: recorded.append(kw))

    runner = object()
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


def test_module_read_only_probe_nonempty(tmp_path):
    """The read-only probe route: collect on the live board shape yields non-empty output."""
    conn, root = _closed_mission()
    summary = k.collect_mission(conn, root)
    out = k.render_mission(summary)
    assert out.strip() != ""
    assert "Миссия" in out
