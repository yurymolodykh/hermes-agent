"""Mission summaries go to the chat each mission was SET in (t_cf237a1b).

Owner rule (14.12): a mission is its ROOT card (the one with no parent), and the mission's
summary fragment goes ONLY to that root's setting-chat binding (origin_platform/chat/thread)
— never a guessed live/desktop chat. Missions are grouped by setting chat, one issue per chat;
missions with no binding ('без адреса') reach the owner's Telegram in the general issue. What
must hold — and each of these is one of the card's acceptance criteria:

* each bound mission's fragment appears ONLY in its setting chat (no cross-chat leakage);
* an unbound mission appears as a 'без адреса' row in the owner's Telegram and in no desktop
  chat (the desktop leg is gone);
* the numbers in the summary equal an independent SQL query over the same window;
* a mission is a connected component, so a diamond graph counts a shared card once;
* a night tick with no board events sends nothing;
* the morning issue is sent even on a still board — the owner asked to SEE the zero;
* the night lane sends at most once per cadence and never more than 5 issues in 8 hours;
* a send that reached no channel does not consume the night's slot.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone, UTC

import pytest

from gateway import kanban_mission_summary as kms
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


# --- board fixture -----------------------------------------------------------------------


def _event(conn, task_id, kind, at_epoch, payload=None):
    conn.execute(
        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
        (task_id, None, kind, json.dumps(payload or {}), int(at_epoch)),
    )


def _set_status(conn, task_id, status, *, block_kind=None):
    conn.execute("UPDATE tasks SET status = ?, block_kind = ? WHERE id = ?", (status, block_kind, task_id))


@pytest.fixture()
def board(tmp_path, monkeypatch):
    """A temp board with two missions: a diamond (shared QA card) and a lone running card."""
    db_path = tmp_path / "mission-summary.db"
    # A worker runs inside a fenced, board-pinned environment (the dispatcher pins
    # HERMES_KANBAN_DB and marks the process a delegated child, which makes every
    # board read-only). This test owns its own board, so it must not inherit either.
    for var in ("HERMES_DELEGATED_CHILD_CONTEXT", "HERMES_KANBAN_BOARD",
                "HERMES_KANBAN_WORKSPACES_ROOT", "HERMES_KANBAN_WORKSPACE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db(db_path)
    conn = kbc.connect(db_path)
    try:
        root_a = kb.create_task(conn, title="Миссия A: сборка реестра", assignee="w1")
        child_1 = kb.create_task(conn, title="A1: собрать источник", assignee="w1", parents=[root_a])
        child_2 = kb.create_task(conn, title="A2: нормализовать", assignee="w2", parents=[root_a])
        # The diamond: one QA card under two parents. A root-walk would count it twice.
        qa = kb.create_task(conn, title="QA: сверить реестр", assignee="w3", parents=[child_1, child_2])
        root_b = kb.create_task(conn, title="Миссия B: аудит нагрузки", assignee="w4")
        blocked_b = kb.create_task(conn, title="B1: снять замеры", assignee="w4", parents=[root_b])
        _set_status(conn, root_a, "running")
        _set_status(conn, child_1, "done")
        _set_status(conn, child_2, "running")
        _set_status(conn, qa, "review")
        _set_status(conn, root_b, "running")
        _set_status(conn, blocked_b, "blocked", block_kind="needs_input")
        conn.execute(
            "UPDATE tasks SET created_at = ? WHERE id = ?", (1_700_000_000, root_a))
        conn.execute(
            "UPDATE tasks SET created_at = ? WHERE id = ?", (1_700_000_500, root_b))
        conn.commit()
        yield {"db": db_path, "conn": conn, "root_a": root_a, "child_1": child_1,
               "child_2": child_2, "qa": qa, "root_b": root_b, "blocked_b": blocked_b}
    finally:
        conn.close()


NIGHT_MOMENT = datetime.fromisoformat("2026-12-11T23:00:00")
WINDOW_START = int(datetime.fromisoformat("2026-12-11T21:00:00").timestamp())
WINDOW_END = int(NIGHT_MOMENT.timestamp())


def _seed_window_events(board):
    """Two completions and one block inside the window, one completion outside it."""
    conn = board["conn"]
    _event(conn, board["child_1"], "completed", WINDOW_START + 60, {"summary": "готово"})
    _event(conn, board["root_a"], "commented", WINDOW_START + 120, {"text": "идём"})
    _event(conn, board["blocked_b"], "blocked", WINDOW_START + 180,
           {"kind": "needs_input", "reason": "нужен доступ к стенду", "detail": "нет учётки"})
    _event(conn, board["child_1"], "completed", WINDOW_START - 500, {"summary": "вне окна"})
    _event(conn, board["qa"], "heartbeat", WINDOW_START + 200)  # liveness is not a board move
    conn.commit()


def _summary(board, **kwargs):
    return kms.collect_summary(board["db"], window_start=WINDOW_START, window_end=WINDOW_END, **kwargs)


def _by_title(summary, needle):
    return next(m for m in summary["missions"] if needle in m["title"])


# --- the board read ----------------------------------------------------------------------


def test_a_mission_is_a_component_so_a_shared_card_is_counted_once(board):
    """Diamond graph: the QA card under two parents belongs to exactly one mission."""
    summary = _summary(board)
    assert summary["missions_total"] == 2
    mission_a = _by_title(summary, "Миссия A")
    assert mission_a["cards"] == 4  # root + two children + the shared QA card, once
    assert sum(m["cards"] for m in summary["missions"]) == 6  # nothing double-counted


def test_per_mission_numbers_match_an_independent_sql_query(board):
    """The card's first acceptance criterion: no number may disagree with plain SQL."""
    _seed_window_events(board)
    summary = _summary(board)
    conn = sqlite3.connect(f"file:{board['db']}?mode=ro", uri=True)
    try:
        rows = conn.execute(kms.VERIFICATION_SQL,
                            {"window_start": WINDOW_START, "window_end": WINDOW_END}).fetchall()
    finally:
        conn.close()
    assert len(rows) == summary["missions_total"]
    for row in rows:
        mission = _by_title(summary, next(
            m["title"] for m in summary["missions"] if m["mission"] == row[0]))
        assert (mission["cards"], mission["in_work"], mission["queued"], mission["blocked"],
                mission["awaiting_owner"], mission["completed"], mission["events"]) == tuple(row[1:])
    assert summary["totals"]["completed"] == sum(r[6] for r in rows)
    assert summary["events_in_window"] == sum(r[7] for r in rows)


def test_only_events_in_the_window_count_and_heartbeats_are_not_events(board):
    _seed_window_events(board)
    summary = _summary(board)
    # child_1's out-of-window completion and the QA heartbeat are both excluded.
    assert summary["events_in_window"] == 3
    assert _by_title(summary, "Миссия A")["completed"] == 1


def test_blocked_card_reports_one_reason_line_and_only_decision_kinds_await_the_owner(board):
    _seed_window_events(board)
    summary = _summary(board)
    mission_b = _by_title(summary, "Миссия B")
    assert mission_b["blocked"] == 1
    assert mission_b["awaiting_owner"] == 1
    row = summary["awaiting"][0]
    assert row["task_id"] == board["blocked_b"]
    assert "нет учётки" in row["reason"]

    conn = board["conn"]
    _set_status(conn, board["blocked_b"], "blocked", block_kind="transient")
    conn.commit()
    again = _summary(board)
    assert again["totals"]["blocked"] == 1
    assert again["totals"]["awaiting_owner"] == 0


# --- the rhythm --------------------------------------------------------------------------


SETTINGS = kms.MissionSummarySettings()


def _dt(text):
    return datetime.fromisoformat(text)


def test_night_lane_sends_once_per_cadence_and_never_more_than_five_in_eight_hours():
    """Acceptance: ≤5 issues over the 8-hour night window, one per two hours."""
    from datetime import timedelta

    state: dict = {}
    sent = []
    moment = _dt("2026-12-11T21:00:00")
    last = _dt("2026-12-12T05:00:00")
    while moment <= last:
        plan = kms.plan_tick(moment.timestamp(), state, SETTINGS, now_dt=moment)
        if plan.kind:
            sent.append(moment.isoformat())
            state = {"last_sent_epoch": plan.window_end,
                     "night_date": kms.night_date(moment, SETTINGS),
                     "night_sends": len(sent)}
        moment += timedelta(minutes=5)
    assert len(sent) <= 5, f"night rhythm broke: {sent}"
    assert len(sent) >= 4, f"cadence too sparse to be a rhythm: {sent}"


def test_a_night_tick_with_no_events_sends_nothing(board, monkeypatch, tmp_path):
    """Silence must not become noise — and it must still be journalled as silence."""
    monkeypatch.setattr(kms, "board_db_path", lambda: board["db"])
    monkeypatch.setattr(kms, "state_path", lambda home=None: tmp_path / "ledger.json")
    journal = []
    monkeypatch.setattr(kms, "_journal", lambda verdict, **kw: journal.append((verdict, kw)))
    sent = []

    async def _no_send(runner, text, **kwargs):
        sent.append(text)
        return []

    monkeypatch.setattr(kms, "deliver_summary", _no_send)
    moment = _dt("2026-12-11T23:00:00")
    verdict = asyncio.run(kms.run_mission_summary_tick(
        object(), now_dt=moment,
        settings=kms.MissionSummarySettings(night_start="21:00", night_end="09:00")))
    assert verdict == "skipped:no-events"
    assert sent == []
    assert journal and journal[0][0] == "suppressed"
    assert "no-events" in journal[0][1]["reason"]
    assert not (tmp_path / "ledger.json").exists()  # nothing was consumed


def test_a_night_tick_with_events_sends_and_advances_the_ledger(board, monkeypatch, tmp_path):
    _seed_window_events(board)
    monkeypatch.setattr(kms, "board_db_path", lambda: board["db"])
    monkeypatch.setattr(kms, "state_path", lambda home=None: tmp_path / "ledger.json")
    monkeypatch.setattr(kms, "_journal", lambda verdict, **kw: None)
    sent = []

    async def _capture(runner, issues, *, kind, profile=None):
        for issue in issues:
            # On this unbound board every mission is ''без адреса'', so the only issue is
            # the owner general one — which the group rendered for us already.
            assert issue["address"] is None
            sent.append(kms.render_summary(
                issue["summary"], kind=kind, issue_no=issue.get("issue_no", 0)))
        return [{"platform": "telegram", "chat_id": "125805788", "ok": True, "detail": "123 chars"}]

    monkeypatch.setattr(kms, "deliver_summary", _capture)
    moment = _dt("2026-12-11T23:00:00")
    verdict = asyncio.run(kms.run_mission_summary_tick(
        object(), now_dt=moment,
        settings=kms.MissionSummarySettings(night_start="21:00", night_end="09:00")))
    assert verdict.startswith("sent:night")
    assert len(sent) == 1
    assert "Миссия A" in sent[0] and "Миссия B" in sent[0]
    ledger = kms.read_state(tmp_path / "ledger.json")
    assert ledger["night_sends"] == 1


def test_the_morning_issue_is_sent_even_on_a_still_board(board, monkeypatch, tmp_path):
    """The zero is information: the morning issue says the board stood still."""
    monkeypatch.setattr(kms, "board_db_path", lambda: board["db"])
    monkeypatch.setattr(kms, "state_path", lambda home=None: tmp_path / "ledger.json")
    monkeypatch.setattr(kms, "_journal", lambda verdict, **kw: None)
    sent = []

    async def _capture(runner, issues, *, kind, profile=None):
        for issue in issues:
            assert issue["address"] is None
            sent.append(kms.render_summary(
                issue["summary"], kind=kind, issue_no=issue.get("issue_no", 0)))
        return [{"platform": "telegram", "chat_id": "125805788", "ok": True, "detail": "123 chars"}]

    monkeypatch.setattr(kms, "deliver_summary", _capture)
    settings = kms.MissionSummarySettings(night_start="21:00", night_end="09:00")
    moment = _dt("2026-12-12T09:01:00")
    verdict = asyncio.run(kms.run_mission_summary_tick(object(), now_dt=moment, settings=settings))
    assert verdict.startswith("sent:morning")
    assert "ни одного события" in sent[0]

    # Once per day: the next tick of the same morning stays quiet.
    verdict2 = asyncio.run(kms.run_mission_summary_tick(
        object(), now_dt=_dt("2026-12-12T09:06:00"), settings=settings))
    assert verdict2 == "morning already sent"
    assert len(sent) == 1


def test_a_send_that_reached_no_channel_does_not_consume_the_nights_slot(board, monkeypatch, tmp_path):
    _seed_window_events(board)
    monkeypatch.setattr(kms, "board_db_path", lambda: board["db"])
    monkeypatch.setattr(kms, "state_path", lambda home=None: tmp_path / "ledger.json")
    monkeypatch.setattr(kms, "_journal", lambda verdict, **kw: None)

    async def _all_fail(runner, issues, *, kind, profile=None):
        return [{"platform": "telegram", "chat_id": "x", "ok": False, "detail": "no-adapter"}]

    monkeypatch.setattr(kms, "deliver_summary", _all_fail)
    moment = _dt("2026-12-11T23:00:00")
    verdict = asyncio.run(kms.run_mission_summary_tick(object(), now_dt=moment, settings=SETTINGS))
    assert verdict == "failed:no-leg"
    assert kms.read_state(tmp_path / "ledger.json") == {}


# --- the owner's delivery profile under multiplex (t_f633b7a8) ----------------------------


def test_the_tick_scopes_both_legs_to_the_profile_that_owns_the_owner_chat(board, monkeypatch, tmp_path):
    """Live defect: ``telegram=no-adapter`` + ``local=no-desktop-chat`` on a multiplexing host.

    The launch profile owns no bot and no owner chat; the bot's profile does. The tick must resolve
    that profile and hand it to ``deliver_summary``, otherwise every morning issue dies on both legs
    while the notifier in the same process reaches the same chat.
    """
    _seed_window_events(board)
    monkeypatch.setattr(kms, "board_db_path", lambda: board["db"])
    monkeypatch.setattr(kms, "state_path", lambda home=None: tmp_path / "ledger.json")
    monkeypatch.setattr(kms, "_journal", lambda verdict, **kw: None)
    monkeypatch.setattr(kms, "owner_delivery_profile", lambda runner: "01-orchestrator")
    seen = {}

    async def _capture(runner, issues, *, kind, profile=None):
        seen["profile"] = profile
        return [{"platform": "telegram", "chat_id": "125805788", "ok": True, "detail": "1 chars"}]

    monkeypatch.setattr(kms, "deliver_summary", _capture)
    moment = _dt("2026-12-11T23:00:00")
    verdict = asyncio.run(kms.run_mission_summary_tick(object(), now_dt=moment, settings=SETTINGS))
    assert verdict.startswith("sent:night")
    assert seen["profile"] == "01-orchestrator"


def test_owner_delivery_profile_is_none_when_no_served_home_names_the_owner(monkeypatch):
    class _NoHomes:
        pass

    assert kms.owner_delivery_profile(_NoHomes()) is None


def test_daytime_ticks_stay_silent():
    """The summary is a night-and-morning report; midday belongs to the live chats."""
    # Just after the night window the morning issue is still owed (the gateway may have
    # been down all night); well past the grace window the board is reported live instead.
    owed = kms.plan_tick(_dt("2026-12-12T10:00:00").timestamp(), {}, SETTINGS,
                         now_dt=_dt("2026-12-12T10:00:00"))
    assert owed.kind == "morning"
    silent = kms.plan_tick(_dt("2026-12-12T18:00:00").timestamp(), {}, SETTINGS,
                           now_dt=_dt("2026-12-12T18:00:00"))
    assert silent.kind == ""


def test_morning_window_rolls_back_to_the_night_that_just_ended(board):
    """t_16c32351 (independent review): a morning issue used today's ``night_start`` as the
    window start — which, just after ``night_end``, is in the FUTURE relative to ``window_end``,
    so the overnight window was EMPTY and every morning summary claimed "0 событий / доска
    стояла" even after a busy night. The morning must cover the night that just ended, i.e. roll
    back to yesterday's ``night_start`` (and keep ``window_start <= window_end``).
    """
    _seed_window_events(board)
    settings = kms.MissionSummarySettings(night_start="21:00", night_end="09:00")
    moment = _dt("2026-12-12T09:04:16")  # 09:04 MSK: past night_end 09:00, inside the morning grace
    plan = kms.plan_tick(moment.timestamp(), {}, settings, now_dt=moment)
    assert plan.kind == "morning"
    # The window is a real, non-empty range: prev night_start (21:00 yesterday) <= window_end (now).
    assert plan.window_start <= plan.window_end
    assert plan.window_start == int(datetime.fromisoformat("2026-12-11T21:00:00").timestamp())
    # The overnight events land inside it, so the issue is NOT the false "доска стояла".
    summary = kms.collect_summary(board["db"], window_start=plan.window_start,
                                  window_end=plan.window_end)
    assert summary["events_in_window"] >= 3  # completed + commented + blocked (heartbeat excluded)
    assert summary["totals"]["completed"] >= 1
    assert summary["missions_total"] == 2  # missions_total is a live status count, not window-gated


# --- the shared desktop address ----------------------------------------------------------


def test_owner_live_chat_reads_the_freshest_live_local_session(tmp_path, monkeypatch):
    """The notifier and the summary must address ONE desktop chat — one lookup, not two."""
    import sys
    import types

    from gateway import wake

    # The multiplex profile list lives in gateway.run, which is far too heavy to import
    # for a chat-address unit test; the lookup must degrade to the subscribing profile.
    stub = types.ModuleType("gateway.run")

    def _homes(_config):
        raise RuntimeError("multiplex list unavailable here")

    stub._multiplex_profile_homes = _homes
    monkeypatch.setitem(sys.modules, "gateway.run", stub)

    home = tmp_path / "default"
    home.mkdir()
    db = home / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE sessions (id TEXT, source TEXT, ended_at INTEGER, archived INTEGER,"
                 " chat_type TEXT, last_activity_at INTEGER)")
    conn.executemany(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?)",
        [("local-stale", "local", None, 0, "dm", 100),
         ("gui-live", "gui", None, 0, "dm", 300),
         ("tg-live", "telegram", None, 0, "dm", 400),
         ("local-closed", "local", 500, 0, "dm", 500)],
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda *a, **k: home)
    assert wake.owner_live_chat(object(), "") == "gui-live"


# --- the owner-attention rule (t_6f31303a) -------------------------------------------------
#
# The 14.12 complaint: the morning issue landed in a chat the AGENT had just worked in
# (the "freshest live" rule) while the owner was reading another chat. Freshness of agent
# activity is not the owner's attention; the rule now ranks attention first.


def _owner_chat_home(tmp_path, monkeypatch, sessions, messages):
    """A profile home whose state.db carries ``sessions`` (+``last_read_at``) and messages."""
    import sys
    import types

    from gateway import wake

    stub = types.ModuleType("gateway.run")

    def _homes(_config):
        raise RuntimeError("multiplex list unavailable here")

    # The stub module exists only inside this test; a plain assignment is the honest form.
    stub._multiplex_profile_homes = _homes
    monkeypatch.setitem(sys.modules, "gateway.run", stub)
    home = tmp_path / "default"
    home.mkdir()
    conn = sqlite3.connect(home / "state.db")
    conn.execute("CREATE TABLE sessions (id TEXT, source TEXT, ended_at REAL, archived INTEGER,"
                 " chat_type TEXT, last_activity_at REAL, last_read_at REAL)")
    conn.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)", sessions)
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,"
                 " role TEXT NOT NULL, display_kind TEXT, timestamp REAL NOT NULL,"
                 " active INTEGER NOT NULL DEFAULT 1, _compressed_summary INTEGER NOT NULL DEFAULT 0)")
    conn.executemany("INSERT INTO messages (session_id, role, display_kind, timestamp) VALUES (?,?,?,?)",
                     messages)
    conn.commit()
    conn.close()
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda *a, **k: home)
    return wake


def test_owner_chat_follows_the_owner_not_the_agent_activity(tmp_path, monkeypatch):
    """The card's acceptance test: the agent worked in one chat a second ago, the owner
    spoke in another one 10 minutes ago — the OWNER's chat wins."""
    now = 1_765_000_000.0
    wake = _owner_chat_home(
        tmp_path, monkeypatch,
        sessions=[("local-agent-hot", "local", None, 0, "dm", now, None),
                  ("local-owner-chat", "local", None, 0, "dm", now - 600, None)],
        messages=[("local-agent-hot", "user", None, now - 120),
                  ("local-agent-hot", "assistant", None, now - 60),
                  ("local-owner-chat", "user", None, now - 600)],
    )
    assert wake.owner_live_chat(object(), "") == "local-owner-chat"


def test_the_summaries_own_delivery_does_not_pin_the_chat(tmp_path, monkeypatch):
    """A passive delivery row rides role='user' — counting it would pin every later
    delivery to the chat the last one wrote into; machinery rows must not count."""
    now = 1_765_000_000.0
    wake = _owner_chat_home(
        tmp_path, monkeypatch,
        sessions=[("local-owner-chat", "local", None, 0, "dm", now - 300, None),
                  ("local-quiet", "local", None, 0, "dm", now - 900, None)],
        messages=[("local-owner-chat", "user", None, now - 300),
                  ("local-owner-chat", "user", "internal_notification", now - 10),
                  ("local-quiet", "user", None, now - 900)],
    )
    assert wake.owner_live_chat(object(), "") == "local-owner-chat"


def test_owner_chat_falls_to_the_last_opened_session(tmp_path, monkeypatch):
    """No chat ends on a human message (the agent answered everywhere): the session the
    owner OPENED last (newest read watermark) wins over the freshest activity."""
    now = 1_765_000_000.0
    wake = _owner_chat_home(
        tmp_path, monkeypatch,
        sessions=[("local-agent-hot", "local", None, 0, "dm", now, now - 50),
                  ("local-owner-read", "local", None, 0, "dm", now - 300, now - 10)],
        messages=[("local-agent-hot", "user", None, now - 200),
                  ("local-agent-hot", "assistant", None, now - 60),
                  ("local-owner-read", "user", None, now - 400),
                  ("local-owner-read", "assistant", None, now - 300)],
    )
    assert wake.owner_live_chat(object(), "") == "local-owner-read"


def test_owner_chat_reports_no_owner_chat_when_nothing_is_live(tmp_path, monkeypatch):
    """No live local session at all → ``""`` so the leg journals ``no-owner-chat``
    instead of passing a random chat off as a delivery to the owner."""
    now = 1_765_000_000.0
    wake = _owner_chat_home(
        tmp_path, monkeypatch,
        sessions=[("local-closed", "local", 5.0, 0, "dm", now, now),
                  ("local-archived", "local", None, 1, "dm", now, now)],
        messages=[],
    )
    assert wake.owner_live_chat(object(), "") == ""


def test_email_a_mission_is_grouped_to_its_setting_chat_and_unbound_to_the_owner(board, monkeypatch):
    """The card's core rule (14.12): a mission's fragment goes ONLY where it was set.

    Mission A (root A) is bound to telegram chat ``111``; Mission B (root B) is bound to a
    DIFFERENT chat ``222``. ``group_issues`` must put them in two separate issues addressed to
    ``111`` and ``222`` — never merged into one, never dropped into the owner general. A third
    card with no origin binding lands in the owner general issue as ''без адреса''.
    """
    conn = board["conn"]
    # Rebind the two mission roots to two different setting chats.
    for tid, chat in ((board["root_a"], "111"), (board["root_b"], "222")):
        conn.execute(
            "UPDATE tasks SET origin_platform='telegram', origin_chat_id=?, origin_thread_id=NULL"
            " WHERE id=?", (chat, tid))
    # A third, unbound mission: a lone running card with no origin.
    root_c = kb.create_task(conn, title="Миссия C: вне привязки", assignee="w5")
    _set_status(conn, root_c, "running")
    conn.commit()

    summary = _summary(board)
    issues = kms.group_issues(summary)
    by_address = {tuple(sorted(issue["address"].items())) if issue["address"] else None: issue
                  for issue in issues}
    assert set(by_address) == {
        None,
        (("chat_id", "111"), ("platform", "telegram"), ("thread_id", None)),
        (("chat_id", "222"), ("platform", "telegram"), ("thread_id", None)),
    }
    owner_issue = by_address[None]
    assert [m["mission"] for m in owner_issue["missions"]] == [root_c]
    assert all(m["origin"] is None for m in owner_issue["missions"])
    # The owner general issue renders the unbound mission under 'без адреса'.
    owner_text = kms.render_summary(owner_issue["summary"], kind="night")
    assert "Без адреса" in owner_text and "Миссия C" in owner_text
    # A bound chat's issue carries ONLY that chat's missions.
    chat_111 = by_address[(("chat_id", "111"), ("platform", "telegram"), ("thread_id", None))]
    chat_text = kms.render_chat_issue(chat_111["summary"], chat_111, kind="night")
    assert "Миссия A" in chat_text
    assert "Миссия B" not in chat_text and "Миссия C" not in chat_text


def test_deliver_summary_sends_each_bound_issue_to_its_own_chat_and_no_desktop(monkeypatch):
    """One issue per setting chat, sent to THAT chat; the owner general goes only to Telegram."""
    import types

    sent = []

    class _Adapter:
        async def send(self, chat_id, content, metadata=None):
            sent.append((chat_id, content, metadata))
            return types.SimpleNamespace(success=True)

    runner = types.SimpleNamespace(adapters={})
    from gateway import kanban_owner_mirror as kom
    monkeypatch.setattr(
        kom, "_telegram_adapter",
        lambda runner, profile=None: _Adapter())
    monkeypatch.setattr(kms, "_owner_telegram_chats", lambda: ["OWNER_TG"])

    issues = [
        {"address": {"platform": "telegram", "chat_id": "111", "thread_id": None},
         "missions": [{"title": "Миссия A", "in_work": 1, "queued": 0, "completed": 0,
                       "blocked": 0, "events": 0, "awaiting": []}],
         "summary": {"window_start": 0, "window_end": 1, "events_in_window": 0,
                     "missions_total": 2, "missions_omitted": 0,
                     "missions": [{"origin": {"platform": "telegram", "chat_id": "111",
                                             "thread_id": None}, "title": "Миссия A",
                                  "in_work": 1, "queued": 0, "completed": 0, "blocked": 0,
                                  "events": 0, "awaiting": []}],
                     "awaiting": [],
                     "totals": {"in_work": 1, "queued": 0, "completed": 0, "blocked": 0}}},
        {"address": None,
         "missions": [{"title": "Миссия C", "in_work": 1, "queued": 0, "completed": 0,
                       "blocked": 0, "events": 0, "awaiting": []}],
         "summary": {"window_start": 0, "window_end": 1, "events_in_window": 0,
                     "missions_total": 2, "missions_omitted": 0,
                     "missions": [{"origin": None, "title": "Миссия C",
                                  "in_work": 1, "queued": 0, "completed": 0, "blocked": 0,
                                  "events": 0, "awaiting": []}],
                     "awaiting": [],
                     "totals": {"in_work": 1, "queued": 0, "completed": 0, "blocked": 0}}},
    ]
    legs = asyncio.run(kms.deliver_summary(runner, issues, kind="night"))
    bound = [s for s in sent if s[0] == "111"]
    owner = [s for s in sent if s[0] == "OWNER_TG"]
    assert len(bound) == 1 and "Миссия A" in bound[0][1]
    assert len(owner) == 1 and "Без адреса" in owner[0][1] and "Миссия C" in owner[0][1]
    # No desktop chat is ever written (the desktop leg is removed by the 14.12 rule).
    assert not [s for s in legs if s["platform"] == "local"]
    assert "local" not in {l["platform"] for l in legs}


def test_a_legacy_iso_text_event_row_still_counts_in_the_window(board):
    """``task_events.created_at`` is not type-uniform on a long-lived board (the live board
    carries ISO-text rows among its integers) and SQLite orders numbers before strings, so
    a bare numeric window would silently drop them and under-report the night."""
    iso = datetime.fromtimestamp(WINDOW_START + 300, UTC).replace(tzinfo=None).isoformat()
    board["conn"].execute(
        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
        (board["root_a"], None, "commented", json.dumps({"text": "legacy row"}), iso))
    board["conn"].commit()
    assert _by_title(_summary(board), "Миссия A")["events"] >= 1
