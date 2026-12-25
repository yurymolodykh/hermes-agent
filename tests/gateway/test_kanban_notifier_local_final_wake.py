"""A closed card must land in a chat that has no passive delivery path.

2026-12-05 the owner policy was extended to ``local`` (desktop) subscriptions. That
platform's adapter has a no-op ``send()`` and refuses attachments, so a completion can only
reach the chat through a wake turn. The policy read the *push* capability instead of the
*passive delivery* capability, saw ``local`` as passively served and dropped 591 completions
with zero notifications in the owner's desktop chats.

The two capabilities are different facts about a transport and that distinction is the whole
point of these tests:

* ``supports_async_delivery`` — can a background producer WAKE a turn at all? The desktop
  channel can (wakes are admitted onto the live session); the stateless API server cannot.
* ``delivers_passively`` — does ``send()`` actually reach the viewer? The desktop channel
  cannot (its send is a no-op); Telegram can.

Using the first to answer the second question is what made the 2026-12-05 fix inert.
"""

from types import SimpleNamespace

import pytest

from gateway import kanban_watchers_notifier as n
from gateway.owner_delivery_policy import (
    CLASS_FINAL_ARTIFACT,
    CLASS_NEEDS_ATTENTION,
    OwnerDeliveryConfig,
)
from gateway.session_local import LocalSessionAdapter


class _PushAdapter:
    """Telegram-like: real ``send``, wake-capable."""

    supports_async_delivery = True
    delivers_passively = True

    async def send(self, *a, **k):  # pragma: no cover - never called here
        raise AssertionError("send must not be used by this test")


class _LocalAdapter:
    """Desktop chat: wake-capable, but ``send()`` is a no-op."""

    supports_async_delivery = True
    delivers_passively = False

    async def send(self, *a, **k):  # pragma: no cover
        raise AssertionError("local send() is a no-op in the real adapter")


class _ApiServerAdapter:
    """Stateless: neither wakes a turn nor sends."""

    supports_async_delivery = False
    delivers_passively = False

    async def send(self, *a, **k):  # pragma: no cover
        raise AssertionError("api_server send() reports failure and is never used")


def _notification(*, push: bool, passive: bool, kinds, delivery_mode=None, service=()):
    evs = [
        SimpleNamespace(id=i + 1, kind=kind, payload={"summary": "готово: отчёт собран"})
        for i, kind in enumerate(kinds)
    ]

    def _category(ev):
        if ev.kind in service:
            return None  # service/diagnostic: never claimed for the owner policy at all
        return CLASS_FINAL_ARTIFACT if ev.kind == "completed" else CLASS_NEEDS_ATTENTION

    note = n._KanbanNotification.__new__(n._KanbanNotification)
    note.d = {
        "events": evs,
        "categories": {ev.id: (_category(ev), "test") for ev in evs if _category(ev)},
        "owner_policy": None,
    }
    note.categories = note.d["categories"]
    note.task_id = "t_test"
    note.task = SimpleNamespace(session_id="local-session", result="итог", assignee="01-orchestrator")
    note.title = "карточка"
    note.board_slug = "default"
    note.sub = {"task_id": "t_test", "chat_id": "local-session", "platform": "local"}
    note.platform_str = "local"
    note.runner = SimpleNamespace(session_store=None)
    if delivery_mode:
        note.sub["delivery_mode"] = delivery_mode
    note.wake_agent = True
    note.wake_handoff = None
    note.wake_review_detail = None
    note.wake_question = ""
    note.question_comment_msg = ""
    note.head = "t_test"
    note.suppressed_foreign_kinds = set()
    note.passive_final_kinds = set()
    note.policy_active = True
    note.owner_policy = OwnerDeliveryConfig(enabled=False)
    note.is_push_adapter = push
    note.delivers_passively = passive
    return note


def _set_origin(monkeypatch, platform="local", chat="local-session"):
    """Point the card's setting-chat binding at a fixed origin (the creating conversation)."""
    monkeypatch.setattr(n, "_task_origin_binding", lambda task: (platform, chat))


def test_final_completion_is_passive_on_a_chat_with_no_passive_delivery():
    """A final deliverable must NOT wake a chat whose send() is a no-op (desktop local): it is
    recorded as a passive display row instead, so it appears without a turn. This is the core of
    the 'обсуждаем диск, гермес отвечает про чужую карточку' fix."""
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.build_wake_text()
    assert "completed" not in note.wake_kinds
    assert "completed" in note.passive_final_kinds
    assert note.passive_session_key == "local-session"


def test_final_completion_is_passive_on_a_non_push_chat():
    note = _notification(push=False, passive=False, kinds=["completed"])
    note.build_wake_text()
    assert "completed" not in note.wake_kinds
    assert "completed" in note.passive_final_kinds


def test_final_completion_still_stays_passive_on_a_passive_chat():
    note = _notification(push=True, passive=True, kinds=["completed"])
    note.build_wake_text()
    assert "completed" not in note.wake_kinds
    # A passive channel delivers via send(), so nothing is queued for a passive display row.
    assert "completed" not in note.passive_final_kinds


def test_service_events_never_wake_a_chat_without_passive_delivery():
    note = _notification(push=True, passive=False, kinds=["crashed", "timed_out", "gave_up"],
                         service=["crashed", "timed_out", "gave_up"])
    note.build_wake_text()
    assert note.wake_kinds == set()


def test_a_decision_wakes_a_chat_that_created_the_card(monkeypatch):
    """A blocked card created in THIS desktop chat still wakes a turn for it."""
    _set_origin(monkeypatch, platform="local", chat="local-session")
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.build_wake_text()
    assert "blocked" in note.wake_kinds
    assert "blocked" not in note.passive_final_kinds


def test_a_decision_does_not_wake_a_chat_that_did_not_create_the_card(monkeypatch):
    """A blocked card created in ANOTHER desktop chat must not wake this live conversation."""
    _set_origin(monkeypatch, platform="local", chat="other-chat")
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.build_wake_text()
    assert "blocked" not in note.wake_kinds
    # The dropped decision is accounted as SUPPRESSED, never mistaken for a delivery.
    assert "blocked" in note.suppressed_foreign_kinds


def test_a_decision_does_not_wake_on_an_unresolvable_origin(monkeypatch):
    """A card whose creating session this gateway cannot resolve (a foreign worker's) must not
    wake the live conversation either — fail-closed, so no foreign card runs a turn here."""
    _set_origin(monkeypatch, platform="", chat="")
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.build_wake_text()
    assert "blocked" not in note.wake_kinds


def test_a_decision_does_not_wake_when_the_card_no_longer_needs_attention(monkeypatch):
    """A blocked/needs-input decision must not wake if, at delivery time, the card has moved out
    of the attention state (closed, resumed). This is the 08.12 complaint: three blocked cards
    woke the owner's chat AFTER they were already closed. The skip is accounted, not silent."""
    _set_origin(monkeypatch, platform="local", chat="local-session")
    monkeypatch.setattr(n._KanbanNotification, "_current_card_status", lambda self: "done")
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.build_wake_text()
    assert "blocked" not in note.wake_kinds
    assert "blocked" in note.stale_decision_kinds
    assert "blocked" not in note.passive_final_kinds


def test_a_decision_still_wakes_when_the_card_is_still_blocked(monkeypatch):
    """The stale gate must not suppress a decision the owner can still act on: a card still in a
    needs-attention status keeps waking its creating conversation."""
    _set_origin(monkeypatch, platform="local", chat="local-session")
    monkeypatch.setattr(n._KanbanNotification, "_current_card_status", lambda self: "blocked")
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.build_wake_text()
    assert "blocked" in note.wake_kinds
    assert "blocked" not in note.stale_decision_kinds


def test_a_decision_not_stale_when_current_status_is_unreadable(monkeypatch):
    """Unknown current status is treated as 'no evidence': the decision is delivered, never
    suppressed against an unreadable board — the same fail-open rule as the closed-card stale gate."""
    _set_origin(monkeypatch, platform="local", chat="local-session")
    monkeypatch.setattr(n._KanbanNotification, "_current_card_status", lambda self: None)
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.build_wake_text()
    assert "blocked" in note.wake_kinds
    assert "blocked" not in note.stale_decision_kinds


def test_a_foreign_final_still_lands_passively_but_never_wakes(monkeypatch):
    """A completed card of ANOTHER chat still shows passively (text visible in the app) but never
    runs a turn in this live conversation."""
    _set_origin(monkeypatch, platform="local", chat="other-chat")
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.build_wake_text()
    assert "completed" not in note.wake_kinds
    assert "completed" in note.passive_final_kinds


def test_passive_final_text_carries_the_result_summary():
    """Regression for t_154b3c1b §1: a passive desktop row for a completed card must show the
    card's result, not just "[kanban] Task X status changed". The 16.12 defect journalled the row
    as delivered while the chat showed no итог. The summary comes from the final event's payload
    (falling back to ``task.result``)."""
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.d["events"][0].payload = {"summary": "готово: отчёт собран"}
    note.build_wake_text()
    text = note._passive_final_text()
    assert "готово: отчёт собран" in text
    # No turn is run for a passive final, but the chat must still see the substance.
    assert "completed" not in note.wake_kinds
    assert "completed" in note.passive_final_kinds


def test_passive_final_text_falls_back_to_task_result():
    """A completed event without a payload summary (legacy row) must fall back to the card's own
    stored result so the setting chat still sees the итог."""
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.d["events"][0].payload = {}  # no payload summary → task.result ("итог")
    note.build_wake_text()
    text = note._passive_final_text()
    assert "итог" in text


def test_passive_final_text_lists_artifact_names():
    """The passive row must name the delivered artifacts, so a result with files is not shown as a
    bare status line."""
    from pathlib import Path
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.d["events"][0].payload = {
        "summary": "готово",
        "artifacts": [str(Path("/tmp/report-2026.pdf")), str(Path("/tmp/report-2026.pdf"))],
    }
    note.build_wake_text()
    text = note._passive_final_text()
    assert "готово" in text
    assert "report-2026.pdf" in text


def test_passive_final_text_local_adds_absolute_path_directive():
    """A desktop ``local`` chat has no file transport (``attaches_files=False``): the passive
    final row must carry the closed card's final artifacts as absolute-path directives the desktop
    renders — ``::preview{file=\"…\"}`` for preview-compatible extensions, ``MEDIA:<abs>`` for the
    rest — not just basenames, so the result's file reaches the chat too (delivery-desktop-files)."""
    from pathlib import Path
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.d["events"][0].payload = {
        "summary": "готово",
        "artifacts": [str(Path("/tmp/report-2026.pdf")), str(Path("/tmp/data.zip"))],
    }
    note.platform_str = "local"
    note.build_wake_text()
    text = note._passive_final_text()
    assert '::preview{file="/tmp/report-2026.pdf"}' in text
    assert "MEDIA:/tmp/data.zip" in text
    assert "/tmp/report-2026.pdf" in text


def test_passive_final_text_telegram_route_keeps_basenames_only():
    """The Telegram route must be untouched: a non-local channel still gets the historical
    basename line and NO desktop-only absolute-path directive."""
    from pathlib import Path
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.d["events"][0].payload = {
        "summary": "готово",
        "artifacts": [str(Path("/tmp/report-2026.pdf"))],
    }
    note.platform_str = "telegram"
    note.build_wake_text()
    text = note._passive_final_text()
    assert "report-2026.pdf" in text
    assert "MEDIA:" not in text
    assert "::preview" not in text


def test_passive_final_text_local_drops_non_final_work_files():
    """Only FINAL artifacts ride out as DIRECTIVES (whitelisted extensions ∪ final-marked), the
    same selection ``_policy_artifact_payload`` applies — a re-runnable work file never becomes a
    'file of the result' card (the basename line keeps its historical all-artifacts content)."""
    from pathlib import Path
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.d["events"][0].payload = {
        "summary": "готово",
        "artifacts": [str(Path("/tmp/report-2026.pdf")), str(Path("/tmp/scratch/probe.py"))],
    }
    note.platform_str = "local"
    note.build_wake_text()
    text = note._passive_final_text()
    assert '::preview{file="/tmp/report-2026.pdf"}' in text
    assert "::preview{file=\"/tmp/scratch/probe.py\"}" not in text
    assert "MEDIA:/tmp/scratch/probe.py" not in text


def test_passive_final_text_local_absolute_directive_for_a_non_owner_chat():
    """t_bd1428df: the absolute-path file guarantee holds for a NON-OWNER user's
    desktop chat, not only the owner's — the passive final row of a card closed
    for another user's local session (their personal profile subscribed, another
    profile's worker assigned) must carry the artifact as an absolute-path
    directive the desktop renders, so the file of the result reaches their chat."""
    from pathlib import Path
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.d["events"][0].payload = {
        "summary": "готово: отчёт собран",
        "artifacts": [str(Path("/home/ksenia/reports/otchet.pdf"))],
    }
    note.platform_str = "local"
    note.sub = {"task_id": "t_test", "chat_id": "local-ksenia-session",
                "platform": "local", "notifier_profile": "01-ksenia-kozlovskaya"}
    note.task = SimpleNamespace(session_id="local-ksenia-session", result="итог",
                                assignee="03-software-engineer")
    note.build_wake_text()
    text = note._passive_final_text()
    assert "completed" in note.passive_final_kinds
    assert '::preview{file="/home/ksenia/reports/otchet.pdf"}' in text


def test_live_local_adapter_declares_no_passive_delivery():
    """The real desktop adapter is the case that made the fix inert — assert on the class.

    Removing ``delivers_passively = False`` from ``LocalSessionAdapter`` turns this red: the
    collector would again read ``local`` as passively served and drop every completion.
    """
    from gateway.wake import adapter_delivers_passively, adapter_supports_push

    adapter = LocalSessionAdapter.__new__(LocalSessionAdapter)
    assert adapter_delivers_passively(adapter) is False
    # It must keep waking: the push flag is a different fact, and this adapter has no self-post
    # fallback (no bind host/key), so flipping it would break every local wake.
    assert adapter_supports_push(adapter) is True


def test_live_api_server_adapter_declares_no_passive_delivery():
    from gateway.platforms.api_server import APIServerAdapter
    from gateway.wake import adapter_supports_push

    assert APIServerAdapter.delivers_passively is False
    assert APIServerAdapter.supports_async_delivery is False
    assert adapter_supports_push(APIServerAdapter.__new__(APIServerAdapter)) is False


@pytest.mark.parametrize(
    ("platform", "adapters", "expected"),
    [
        ("local", {"local": _LocalAdapter()}, False),
        ("telegram", {"telegram": _PushAdapter()}, True),
        ("api_server", {"api_server": _ApiServerAdapter()}, False),
        ("unknown-chat", {}, True),
    ],
)
def test_passive_delivery_is_decided_by_the_adapter(platform, adapters, expected):
    fake = SimpleNamespace(runner=SimpleNamespace(adapters=adapters, _profile_adapters={}))
    assert n._Collector._platform_supports_passive_delivery(fake, platform) is expected


def test_passive_delivery_reads_the_capability_not_the_platform_name():
    """A renaming/reskin must not change the answer: only the adapter's declaration counts."""
    fake = SimpleNamespace(
        runner=SimpleNamespace(adapters={"weird-desktop-name": _LocalAdapter()}, _profile_adapters={})
    )
    assert n._Collector._platform_supports_passive_delivery(fake, "weird-desktop-name") is False


# --- question-comments on a channel whose send() is a no-op (t_778057f5) ----------------

_QUESTION = (
    "Нужно ваше решение: продолжить публикацию отчёта в текущем виде или дождаться "
    "проверки фактов редактором, что займёт ещё два рабочих дня?"
)


def _question_note(*, passive: bool, kind: str = "commented", service=(), preview=_QUESTION):
    note = _notification(push=True, passive=passive, kinds=[kind], service=service)
    note.d["events"][0].payload = {"author": "worker", "preview": preview}
    return note


def test_question_comment_lands_passively_on_local(monkeypatch):
    """A question-comment on desktop local (send() is a no-op) becomes a visible passive row,
    NOT a silent drop and NOT a wake turn."""
    _set_origin(monkeypatch)
    note = _question_note(passive=False)
    note.build_wake_text()
    assert "commented" not in note.wake_kinds
    assert "commented" in note.passive_question_kinds
    assert note.passive_session_key == "local-session"


def test_plain_comment_never_lands_passively_or_wakes(monkeypatch):
    _set_origin(monkeypatch)
    note = _question_note(passive=False, service=("commented",), preview="готово, смотрите")
    note.build_wake_text()
    assert "commented" not in note.wake_kinds
    assert "commented" not in note.passive_question_kinds


def test_question_comment_is_not_passive_on_a_passive_channel(monkeypatch):
    """Telegram-like channels deliver the question via the ordinary ping — no passive row."""
    _set_origin(monkeypatch)
    note = _question_note(passive=True)
    note.build_wake_text()
    assert note.passive_question_kinds == set()


def test_decision_wake_text_carries_the_full_question(monkeypatch):
    """The desktop wake must show the QUESTION the owner has to answer, not just 'blocked'."""
    _set_origin(monkeypatch)
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.d["events"][0].payload = {"kind": "needs_input", "reason": _QUESTION}
    note.format_event(note.d["events"][0])
    note.build_wake_text()
    assert "blocked" in note.wake_kinds
    assert _QUESTION in note.synth, "the wake text must carry the whole question"


# --- unread badge category of a passive desktop row (t_5b528be2) -------------------------
#
# Owner rule 24.12.2026: the unread badge fires for a decision and a mission closure only.
# A notify-only desktop subscription (delivery_mode='notify', wake_agent=False) routes the
# mission closure through the passive-display path; before this fix the wake-scoped
# ``wake_diagnostic`` flag was computed over an EMPTY wake set (all([]) is True) and
# stamped the row ``diagnostic``, so the mission closure never raised the badge.


class _LocalPassiveAdapter:
    """Desktop chat: push-capable, but ``send()`` is a no-op (no passive delivery).

    Mirrors ``LocalSessionAdapter``: ``send()`` returns None and reaches no viewer, so
    the final result can only arrive as a passive display row.
    """

    supports_async_delivery = True
    delivers_passively = False

    def __init__(self):
        self.sent = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})


def _mission_tick(tmp_path, monkeypatch, *, mission: bool, mode: str = "notify"):
    """One notifier tick over a local subscription; returns the persisted passive rows."""
    import asyncio

    from gateway.config import Platform
    from gateway.run import GatewayRunner
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "board.db"))
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home, raising=False)
    kb.init_db()

    conn = kbc.connect()
    try:
        root = kb.create_task(conn, title="миссия", assignee="worker")
        if mission:
            child = kb.create_task(conn, title="дочерняя", assignee="worker")
            conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (root, child))
        kbn.add_notify_sub(conn, task_id=root, platform="local", chat_id="local-session",
                           delivery_mode=mode)
        conn.execute("UPDATE tasks SET origin_platform='local', origin_chat_id='local-session' "
                     "WHERE id = ?", (root,))
        conn.commit()
        assert kb.complete_task(conn, root, summary="итог миссии")
        if mission:
            assert kb.complete_task(conn, child, summary="итог дочерней")
    finally:
        conn.close()

    persisted = []

    async def fake_persist(runner, text, session_id, notify_category="result"):
        persisted.append({"text": text, "session_id": session_id, "notify_category": notify_category})

    monkeypatch.setattr("gateway.wake.persist_kanban_passive_delivery", fake_persist)

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {Platform.LOCAL: _LocalPassiveAdapter()}
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()

    real_sleep = asyncio.sleep

    async def fake_sleep(delay):
        if delay == 5:
            return
        runner._running = False
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(runner._kanban_notifier_watcher(interval=1))
    asyncio.run(real_sleep(0))
    return persisted


def test_mission_closure_on_notify_only_desktop_stamps_result_category(tmp_path, monkeypatch):
    """Owner rule 24.12: closing the MISSION raises the unread badge, even on a notify-only
    desktop subscription (wake_agent False routes it through the passive row)."""
    persisted = _mission_tick(tmp_path, monkeypatch, mission=True)
    assert len(persisted) == 1, f"the mission closure must land as one passive row: {persisted}"
    assert persisted[0]["notify_category"] == "result"
    assert "итог миссии" in persisted[0]["text"] or "миссия" in persisted[0]["text"]


def test_routine_card_closure_on_notify_only_desktop_stays_diagnostic(tmp_path, monkeypatch):
    """Control: a routine single-card closure keeps the badge silent (diagnostic)."""
    persisted = _mission_tick(tmp_path, monkeypatch, mission=False)
    assert len(persisted) == 1, f"the closure must land as one passive row: {persisted}"
    assert persisted[0]["notify_category"] == "diagnostic"
