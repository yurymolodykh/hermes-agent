"""Owner delivery policy: only decisions and final deliverables reach the owner.

Two layers under test:

* the pure classifier/journal in ``gateway.owner_delivery_policy``;
* the notifier wiring — Telegram subscriptions filtered (event kinds, wake, artifacts,
  summary text) while every other platform keeps its pre-policy behaviour, and
  ``enabled: false`` restoring the old path.
"""

import asyncio
import json
from typing import Optional

import pytest

from gateway.config import Platform
from gateway.owner_delivery_policy import (
    CLASS_FINAL_ARTIFACT,
    CLASS_NEEDS_ATTENTION,
    CLASS_SESSION_REPLY,
    DECISION_QUESTION_CLIP,
    DEFAULT_ARTIFACT_EXTENSIONS,
    OwnerDeliveryConfig,
    REASON_CARD_CREATION_WRAPPER,
    classify_kanban_event,
    classify_message,
    classify_session_reply,
    comment_has_decision_marker,
    comment_is_question,
    decision_question_text,
    digest_key_for,
    digest_was_delivered,
    filter_artifacts,
    foreign_recipient,
    format_suppression_digest,
    mark_digest_delivered,
    record_delivered,
    record_suppressed,
    summarize_suppressed,
    suppression_digest,
)
from gateway.run import GatewayRunner
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


# --- pure classifier -----------------------------------------------------------------


def test_intermediate_card_completion_is_not_delivered():
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"artifacts": ["/tmp/report.md"], "summary": "step done"},
        has_open_ancestor=True,
    )
    assert category is None
    assert "intermediate" in reason


class _Task:
    def __init__(self, assignee=None, title="", status=None):
        self.assignee = assignee
        self.title = title
        self.status = status


def test_analysis_card_final_is_suppressed_when_assignee_is_operator_named():
    # AC-6: terminal/artifact notifications of operator-named analysis/operational lanes are
    # machine flow and must not reach the Telegram owner; the classifier is fail-open.
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"artifacts": ["/tmp/gateway-2026-12-15-postmortem.md"], "summary": "ИТОГ разбора"},
        has_open_ancestor=False,
        task=_Task(assignee="09-independent-reviewer"),
        suppress_terminal_assignees=("09-independent-reviewer",),
    )
    assert category is None
    assert reason == "service:analysis_card"


def test_subject_delivery_card_final_is_not_suppressed_even_with_suppress_list():
    # A subject-delivery card in a lane NOT operator-named still delivers its final — the list is
    # the whole boundary, never a blanket ban.
    category, _reason = classify_kanban_event(
        kind="completed",
        payload={"artifacts": ["/tmp/report.pdf"], "summary": "Готово"},
        has_open_ancestor=False,
        task=_Task(assignee="02-hermes-platform"),
        suppress_terminal_assignees=("09-independent-reviewer",),
    )
    assert category == "final"


def test_analysis_suppress_list_defaults_open():
    # Default (empty) suppress list suppresses nothing: pre-existing behaviour is intact.
    category, _reason = classify_kanban_event(
        kind="completed",
        payload={"artifacts": ["/tmp/report.md"], "summary": "ИТОГ"},
        has_open_ancestor=False,
        task=_Task(assignee="09-independent-reviewer"),
    )
    assert category == "final"


def test_owner_delivery_config_reads_suppress_terminal_assignees():
    cfg = OwnerDeliveryConfig.from_config({
        "owner_delivery_policy": {
            "enabled": True,
            "suppress_terminal_assignees": ["09-independent-reviewer", "06-contest-methodologist"],
        }
    })
    assert "09-independent-reviewer" in cfg.suppress_terminal_assignees


# --- AC-5: assistant card-creation wrappers stay out of the owning chat -----------------


def test_card_creation_wrapper_reply_is_suppressed():
    """The two wrappers the owner cited (16.12) are managerial noise, not delivered."""
    wrap1 = ("Body now PASS (2 AC, 2001 chars) and sanity passed. Creating the card via "
             "kanban_create (enforces the same form gate): ")
    wrap2 = ("Card t_b3fed3b1 created (ready, 02-hermes-platform, dir=/home/hermes/.hermes). "
             "Now link it as the build prerequisite of the measurement card and notify that card.")
    assert classify_session_reply(wrap1) == (None, REASON_CARD_CREATION_WRAPPER)
    assert classify_session_reply(wrap2) == (None, REASON_CARD_CREATION_WRAPPER)


def test_session_reply_with_real_content_is_never_suppressed():
    # A deliverable, a question, a long answer, or an ordinary reply passes through untouched.
    assert classify_session_reply("Итог готов: /home/hermes/report.pdf")[0] == CLASS_SESSION_REPLY
    assert classify_session_reply("Нужно решение: какой вариант оставить для финальной постановки?")[0] == CLASS_SESSION_REPLY
    assert classify_session_reply(" ".join(["содержательный ответ"] * 50))[0] == CLASS_SESSION_REPLY
    assert classify_session_reply("Карточка построена, задачи расписаны, продолжаю по плану.")[0] == CLASS_SESSION_REPLY


def test_session_reply_empty_never_suppressed():
    # This rule alone must never blank a chat: an empty reply is not wrapper noise.
    assert classify_session_reply("")[0] == CLASS_SESSION_REPLY


def test_session_reply_wrapper_journalled(tmp_path):
    """AC-5 acceptance: the wrapper is classified as suppressed and goes to the journal with
    ``event_kind=session_reply``. The Telegram-only scope is enforced by the delivery gate
    (``_send_or_edit``), not by the pure classifier; local/desktop never consults it."""
    log = tmp_path / "logs" / "delivery-policy-suppressed.log"
    record_suppressed(task_id="t_w", event_kind="session_reply", platform="telegram",
                      chat_id="chat-1", reason=REASON_CARD_CREATION_WRAPPER, path=log)
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["reason"] == REASON_CARD_CREATION_WRAPPER
    assert rows[0]["event_kind"] == "session_reply"


def test_root_completion_with_deliverable_and_source_files():
    payload = {
        "artifacts": ["/tmp/report.pdf", "/tmp/notes.md", "/tmp/data.json", "/tmp/gen.py"],
        "summary": "Готов отчёт по конкурсу",
    }
    category, reason = classify_kanban_event(
        kind="completed", payload=payload, has_open_ancestor=False,
    )
    assert category == "final"
    assert "artifact" in reason
    assert filter_artifacts(payload["artifacts"]) == ["/tmp/report.pdf", "/tmp/notes.md"]


def test_root_completion_without_artifacts_or_summary_is_silent():
    category, reason = classify_kanban_event(kind="completed", payload={}, has_open_ancestor=False)
    assert category is None
    assert reason == "service:empty_completed"


def test_root_completion_with_summary_only_is_final():
    category, _reason = classify_kanban_event(
        kind="completed", payload={"summary": "Сдано, см. доску"}, has_open_ancestor=False,
    )
    assert category == "final"


def test_source_only_artifacts_are_gated_but_a_final_mark_lets_them_through():
    """The owner's whitelist is the gate again: scripts/logs/JSON alone are not a final deliverable.

    "Итоговые артефакты (только итоговые)… без каких-то джейсонов, промежуточных скриптов на
    питоне." A handoff of source files only therefore carries no owner-facing deliverable unless
    the card marks it final. Markdown is a report format and IS a deliverable, so a lone ``.md``
    rides out on its own.
    """
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"artifacts": ["/tmp/b.py", "/tmp/c.log", "/tmp/data.json"]},
        has_open_ancestor=False,
    )
    assert category is None
    # t_c90803b1 (acc8994e9a): a handoff whose every declared file is off-list is journalled
    # with the dropped names, not the generic ``service:empty_completed`` — a silenced report
    # must stay distinguishable from an honest "there was no report".
    assert reason == "no_artifact_completion:offlist:3:b.py,c.log,data.json"

    category, reason = classify_kanban_event(
        kind="completed",
        payload={"artifacts": ["/tmp/report.md"], "final": True},
        has_open_ancestor=False,
    )
    assert category == "final"
    assert reason == "final:1_artifact(s)"


@pytest.mark.parametrize("block_kind", ["needs_input", "capability"])
def test_blocked_decision_kinds_reach_the_owner(block_kind):
    category, reason = classify_kanban_event(
        kind="blocked", payload={"kind": block_kind, "reason": "нужен доступ"},
        has_open_ancestor=False,
    )
    assert category == "decision"
    assert block_kind in reason


def test_blocked_dependency_is_service():
    category, _reason = classify_kanban_event(
        kind="blocked", payload={"kind": "dependency"}, has_open_ancestor=False,
    )
    assert category is None


def test_blocked_without_kind_is_a_decision():
    """An untyped block waits for a human: nothing auto-continues it (only ``dependency``)."""
    category, reason = classify_kanban_event(kind="blocked", payload={"reason": "нет доступа"})
    assert category == "decision"
    assert reason == "blocked:untyped"


def test_gave_up_parked_sticky_is_a_decision():
    category, reason = classify_kanban_event(
        kind="gave_up", payload={"error": "budget", "sticky": True},
    )
    assert category == "decision"
    assert reason == "gave_up:sticky_park"


def test_gave_up_without_sticky_is_a_failed_outcome():
    # Card t_d854b5e4: a non-sticky give-up is the breaker parking the card for a human —
    # the setting chat gets the "не выполнено" outcome, not silence.
    for payload in ({"error": "budget"}, {"error": "budget", "sticky": False}):
        category, reason = classify_kanban_event(kind="gave_up", payload=payload)
        assert category == "failed"
        assert reason == "failed:gave_up"


@pytest.mark.parametrize("kind", ["crashed", "timed_out"])
def test_terminal_failure_kinds_are_a_failed_outcome(kind):
    # Card t_d854b5e4: 17 ``service:crashed``/``service:timed_out`` suppression rows in the
    # 23.12 audit — the owner waited for an итог that never came. They are delivered now.
    category, reason = classify_kanban_event(kind=kind, payload={"error": "boom"})
    assert category == "failed"
    assert reason == f"failed:{kind}"


def test_block_loop_detected_needs_input_is_decision():
    category, _ = classify_kanban_event(
        kind="block_loop_detected",
        payload={"kind": "needs_input", "reason": "нет кредов", "recurrences": 3},
    )
    assert category == "decision"


def test_block_loop_detected_other_kind_is_service():
    category, _ = classify_kanban_event(kind="block_loop_detected", payload={"kind": "transient"})
    assert category is None


def test_status_blocked_needs_input_is_decision_but_running_is_not():
    decision, _ = classify_kanban_event(
        kind="status", payload={"status": "blocked", "kind": "needs_input"},
    )
    assert decision == "decision"
    for payload in ({"status": "running"}, {"status": "blocked", "kind": "dependency"}):
        category, _ = classify_kanban_event(kind="status", payload=payload)
        assert category is None


@pytest.mark.parametrize("kind", [
    "commented", "review_requested",
    "changes_requested", "archived", "unblocked",
])
def test_service_kinds_never_reach_the_owner(kind):
    category, reason = classify_kanban_event(kind=kind, payload={"summary": "x"}, artifacts=["/tmp/a.pdf"])
    assert category is None
    assert reason.startswith("service:")


def test_filter_artifacts_default_whitelist():
    paths = ["/x/report.pdf", "/x/a.docx", "/x/b.html", "/x/c.png", "/x/d.zip",
             "/x/s.md", "/x/s.json", "/x/s.py", "/x/s.log", "/x/s.diff", "/x/s.jsonl", "/x/s.out"]
    assert filter_artifacts(paths) == [
        "/x/report.pdf", "/x/a.docx", "/x/b.html", "/x/c.png", "/x/d.zip", "/x/s.md"]
    assert ".md" in DEFAULT_ARTIFACT_EXTENSIONS


def test_all_offlist_artifacts_with_summary_is_distinct_and_names_files():
    """A card that declared files, all off the whitelist, is a DIFFERENT event from one that
    declared nothing — and its reason names the dropped files so the loss is not silent."""
    # An explicit list WITHOUT markdown stands in for an owner config that still lacks ``.md``:
    # the classifier must then tell offlist (named) from nothing-declared, not collapse them.
    exts = (".pdf", ".docx", ".html")
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"summary": "итог", "artifacts": ["/tmp/out/sat-imagery-rf.md", "/tmp/out/sources.json"]},
        has_open_ancestor=False,
        extensions=exts,
        suppress_summary_only=True,
    )
    assert category is None
    # The dropped basenames (and their extensions, by way of the names) are in the reason.
    assert reason == "no_artifact_completion:offlist:2:sat-imagery-rf.md,sources.json"
    assert "offlist" in reason and reason != "no_artifact_completion:summary_only"


def test_all_offlist_artifacts_under_default_is_still_final_summary():
    """With ``suppress_summary_only=false`` (the shipped default) text still rides out."""
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"summary": "итог", "artifacts": ["/tmp/a.json", "/tmp/b.py"]},
        has_open_ancestor=False,
        suppress_summary_only=False,
    )
    assert category == "final"
    assert reason == "final:summary"


def test_no_artifacts_declared_is_a_distinct_reason():
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"summary": "итог"},
        has_open_ancestor=False,
        suppress_summary_only=True,
    )
    assert category is None
    assert reason == "no_artifact_completion:no_artifacts:summary_only"


def test_desktop_local_summary_only_opt_out_is_uniform():
    """Card t_ff433791: the operator opt-out is uniform across policy platforms.

    Owner rule 23.12.2026: a text handoff IS the result on every platform; the explicit
    ``suppress_summary_only`` opt-out (file-only mode) therefore suppresses summary-only
    completions on ``local`` exactly as on ``telegram`` — no platform asymmetry.
    """
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"summary": "итог оркестратора о прохождении миссии"},
        has_open_ancestor=False,
        suppress_summary_only=True,
        platform="local",
    )
    assert category is None
    assert reason == "no_artifact_completion:no_artifacts:summary_only"


def test_telegram_summary_only_is_final_by_default():
    """Card t_ff433791: telegram summary-only completion is ``final:summary`` by default.

    The shipped default is ``suppress_summary_only=false``, so a completed card with a text
    summary and no files reaches Telegram as ``final:summary`` — текст-итог равен файлу.
    """
    for platform in ("telegram", "local", ""):
        category, reason = classify_kanban_event(
            kind="completed",
            payload={"summary": "итог"},
            has_open_ancestor=False,
            suppress_summary_only=False,
            platform=platform,
        )
        assert category == "final"
        assert reason == "final:summary"


def test_telegram_summary_only_stays_suppressed_under_explicit_opt_out():
    """Telegram keeps the explicit ``suppress_summary_only=true`` opt-out (file-only mode)."""
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"summary": "итог"},
        has_open_ancestor=False,
        suppress_summary_only=True,
        platform="telegram",
    )
    assert category is None
    assert reason == "no_artifact_completion:no_artifacts:summary_only"


def test_single_markdown_report_is_final_on_default_list():
    """Acceptance #2: a card with one ``.md`` report is ``final`` on the DEFAULT list."""
    category, reason = classify_kanban_event(
        kind="completed",
        payload={"artifacts": ["/tmp/sat-imagery-rf.md"], "summary": "снимки"},
        has_open_ancestor=False,
        suppress_summary_only=True,
    )
    assert category == "final"
    assert reason == "final:1_artifact(s)"


def test_owner_delivery_config_defaults_and_rollback():
    default = OwnerDeliveryConfig.from_config({})
    assert default.enabled is True
    assert default.covers("telegram") is True
    assert default.covers("local") is False

    off = OwnerDeliveryConfig.from_config({"owner_delivery_policy": {"enabled": False}})
    assert off.covers("telegram") is False

    custom = OwnerDeliveryConfig.from_config({"owner_delivery_policy": {"platforms": ["telegram", "local"]}})
    assert custom.covers("local") is True


def test_record_suppressed_writes_jsonl_with_reason(tmp_path):
    log = tmp_path / "logs" / "delivery-policy-suppressed.log"
    ok = record_suppressed(
        task_id="t_1", event_kind="crashed", platform="telegram", chat_id="chat-1",
        reason="service:crashed", path=log, now=1_700_000_000,
    )
    assert ok is True
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert rows == [{
        "ts": "2023-11-14T22:13:20Z", "task_id": "t_1", "event_kind": "crashed",
        "platform": "telegram", "chat_id": "chat-1", "reason": "service:crashed",
    }]


def test_record_suppressed_can_name_the_dropped_files(tmp_path):
    log = tmp_path / "logs" / "delivery-policy-suppressed.log"
    record_suppressed(
        task_id="t_2", event_kind="completed", platform="telegram", chat_id="chat-1",
        reason="no_artifact_completion:offlist:2:sat-imagery-rf.md,sources.json",
        artifacts=["sat-imagery-rf.md", "sources.json"], path=log, now=1_700_000_000,
    )
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    row = rows[0]
    assert row["reason"] == "no_artifact_completion:offlist:2:sat-imagery-rf.md,sources.json"
    assert row["artifacts"] == ["sat-imagery-rf.md", "sources.json"]


# --- unified delivery journal (card t_2912af8e) ------------------------------------------


@pytest.fixture
def unified_journal(tmp_path, monkeypatch):
    """Point the unified journal at a temp file; legacy logs stay wherever the test puts them."""
    path = tmp_path / "root" / "logs" / "delivery-events.jsonl"
    monkeypatch.setattr("gateway.owner_delivery_policy.delivery_events_log_path", lambda: path)
    return path


def _unified_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_record_delivered_lands_in_unified_journal(unified_journal, tmp_path):
    legacy = tmp_path / "legacy.log"
    ok = record_delivered(
        task_id="t_u1", event_kind="completed", platform="telegram", chat_id="chat-1",
        reason="owner-mirror:delivered:1_artifact(s)", artifacts=["report.md"],
        path=legacy, now=1_700_000_000,
    )
    assert ok is True
    rows = _unified_rows(unified_journal)
    assert len(rows) == 1, "one call, one unified row"
    row = rows[0]
    assert row["ts"] == "2023-11-14T22:13:20Z"
    assert row["task_id"] == "t_u1"
    assert row["event_kind"] == "completed"
    assert row["category"] == "owner-mirror"
    assert row["platform"] == "telegram"
    assert row["chat_id"] == "chat-1"
    assert row["outcome"] == "delivered"
    assert row["reason"] == "owner-mirror:delivered:1_artifact(s)"
    assert row["artifacts"] == ["report.md"]
    assert row["notifier_profile"], "every row names its writing profile"
    # the legacy journal keeps its exact old row — existing readers are untouched
    assert json.loads(legacy.read_text(encoding="utf-8").strip()) == {
        "ts": "2023-11-14T22:13:20Z", "task_id": "t_u1", "event_kind": "completed",
        "platform": "telegram", "chat_id": "chat-1",
        "reason": "owner-mirror:delivered:1_artifact(s)", "artifacts": ["report.md"],
    }


def test_record_suppressed_lands_in_unified_journal(unified_journal, tmp_path):
    record_suppressed(
        task_id="t_u2", event_kind="commented", platform="telegram", chat_id="chat-2",
        reason="service:commented", path=tmp_path / "legacy.log", now=1_700_000_000,
    )
    row = _unified_rows(unified_journal)[0]
    assert row["outcome"] == "suppressed"
    assert row["category"] == "service"
    assert row["reason"] == "service:commented"


def test_unified_journal_maps_fail_reason_to_failed(unified_journal, tmp_path):
    """A mission-terminal fail row must not be journalled as a delivery that arrived."""
    record_delivered(
        task_id="t_u3", event_kind="mission_terminal", platform="telegram", chat_id="chat-3",
        reason="mission_terminal:fail", outcome="wake refused",
        path=tmp_path / "legacy.log", now=1_700_000_000,
    )
    row = _unified_rows(unified_journal)[0]
    assert row["outcome"] == "failed"
    assert row["detail"] == "wake refused"


def test_unified_journal_one_row_per_call(unified_journal, tmp_path):
    for i in range(3):
        record_suppressed(task_id=f"t_x{i}", event_kind="completed", platform="telegram",
                          chat_id="c", reason="service:crashed", path=tmp_path / "l.log")
    assert len(_unified_rows(unified_journal)) == 3


def test_unified_journal_failure_never_breaks_delivery(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr("gateway.owner_delivery_policy.delivery_events_log_path",
                        lambda: blocker / "logs" / "delivery-events.jsonl")
    legacy = tmp_path / "legacy.log"
    assert record_suppressed(task_id="t_u4", event_kind="crashed", platform="telegram",
                             chat_id="c", reason="service:crashed", path=legacy) is True
    assert legacy.exists(), "an unwritable unified journal must not lose the legacy row"


def test_unified_journal_names_the_writing_profile(tmp_path, monkeypatch):
    root = tmp_path / ".hermes"
    profile_home = root / "profiles" / "alpha"
    profile_home.mkdir(parents=True)
    (root / "config.yaml").write_text("kanban: {}\n", encoding="utf-8")  # marks a real hermes root
    monkeypatch.setenv("HERMES_HOME", str(profile_home))
    unified = root / "logs" / "delivery-events.jsonl"
    monkeypatch.setattr("gateway.owner_delivery_policy.delivery_events_log_path", lambda: unified)
    record_suppressed(task_id="t_u5", event_kind="crashed", platform="telegram",
                      chat_id="c", reason="service:crashed", path=tmp_path / "l.log")
    assert _unified_rows(unified)[0]["notifier_profile"] == "alpha"


def test_suppression_digest_reports_count_platform_cards_and_extensions(tmp_path):
    log = tmp_path / "logs" / "delivery-policy-suppressed.log"
    base = 1_700_000_000
    record_suppressed(task_id="t_a", event_kind="completed", platform="telegram", chat_id="c",
                      reason="no_artifact_completion:offlist:2:a.md,b.json",
                      artifacts=["a.md", "b.json"], path=log, now=base)
    record_suppressed(task_id="t_b", event_kind="completed", platform="local", chat_id="c",
                      reason="no_artifact_completion:offlist:1:c.py",
                      artifacts=["c.py"], path=log, now=base + 60)
    data = suppression_digest(hours=24, path=log, now=base + 3600)
    assert data["count"] == 2
    assert [r["task_id"] for r in data["rows"]] == ["t_a", "t_b"]
    assert {r["platform"] for r in data["rows"]} == {"telegram", "local"}
    assert ".py" in data["extensions"]
    text = format_suppression_digest(data)
    assert "2" in text and "t_a" in text and "t_b" in text
    assert "a.md" in text and "b.json" in text and "c.py" in text
    assert "расширения отброшенных файлов" in text


def test_suppression_digest_empty_day_renders_to_nothing(tmp_path):
    log = tmp_path / "logs" / "delivery-policy-suppressed.log"
    record_suppressed(task_id="t_a", event_kind="completed", platform="telegram", chat_id="c",
                      reason="service:crashed", path=log, now=1_700_000_000)
    data = suppression_digest(hours=1, path=log, now=1_700_000_000 + 7200)
    assert data["count"] == 0
    assert format_suppression_digest(data) == "", "a quiet day is the good outcome: no line"


# --- notifier wiring -----------------------------------------------------------------


class RecordingAdapter:
    def __init__(self):
        self.sent = []
        self.handled = []
        self.documents = []
        # Mirrors ``gateway.wake.adapter_delivers_passively``'s default; tests flip it to
        # False to model the desktop ``local`` channel whose send() is a no-op.
        self.delivers_passively = True

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text, "metadata": metadata or {}})

    async def handle_message(self, event):
        self.handled.append(event)
        event._gateway_accepted = True

    def extract_local_files(self, text):
        return [], text

    def supports_async_delivery(self):
        return True

    async def send_document(self, chat_id, file_path, metadata=None, caption=None):
        self.documents.append(file_path)


RecordingAdapter.supports_async_delivery = True


async def _run_one_notifier_tick(monkeypatch, runner, policy):
    """One tick with the owner policy injected (config is otherwise read from disk)."""
    from gateway import kanban_watchers_notifier as notifier

    monkeypatch.setattr(notifier, "_owner_delivery_config", lambda: policy)
    real_sleep = asyncio.sleep

    async def fake_sleep(delay):
        if delay == 5:
            return
        runner._running = False
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await runner._kanban_notifier_watcher(interval=1)
    # Collection runs in a worker thread; give its thread nothing to finish but mark done.
    await real_sleep(0)


def _make_runner(adapter, platform=Platform.TELEGRAM):
    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {platform: adapter}
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()
    return runner


def _policy(enabled=True, platforms=("telegram",)):
    return OwnerDeliveryConfig(enabled=enabled, platforms=tuple(platforms))


def _sub(task_id, platform, chat_id="chat-1", mode="notify+wake"):
    conn = kbc.connect()
    try:
        kbn.add_notify_sub(
            conn, task_id=task_id, platform=platform, chat_id=chat_id, delivery_mode=mode,
        )
        # The setting-chat binding IS the delivery address (owner rule 14.12.2026):
        # a card created from a chat carries it from the creation context; tests
        # stamp it from the card's own subscription.
        conn.execute(
            "UPDATE tasks SET origin_platform = ?, origin_chat_id = ? WHERE id = ?",
            (platform, chat_id, task_id),
        )
        conn.commit()
    finally:
        conn.close()


def _completed_task(summary="Готово", artifacts=None, *, parent_open=False, platform="telegram",
                    assignee="worker"):
    """A card whose ``completed`` event is on the journal.

    The event is appended directly: dependency gating refuses to complete a card that
    still has an open parent, but the notifier's input is the journal, and a handoff can
    land on a card whose parent was reopened afterwards — exactly the intermediate case
    the policy must stay quiet about.
    """
    conn = kbc.connect()
    try:
        if parent_open:
            parent = kb.create_task(conn, title="parent card", assignee="worker")
        tid = kb.create_task(conn, title="child card", assignee=assignee)
        if parent_open:
            kb.link_tasks(conn, parent_id=parent, child_id=tid)
        _sub(tid, platform)
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (tid,))
        payload = {"summary": summary} if summary else {}
        if artifacts:
            payload["artifacts"] = list(artifacts)
        kb._append_event(conn, tid, "completed", payload)
        return tid
    finally:
        conn.close()


def _blocked_task(kind: Optional[str] = "needs_input", *, platform="telegram", reason="нужен пароль"):
    """A blocked card + its journalled event; ``kind=None`` is the legacy untyped block."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="blocked card", assignee="worker")
        _sub(tid, platform)
        conn.execute("UPDATE tasks SET status = 'blocked', block_kind = ? WHERE id = ?", (kind, tid))
        payload = {"reason": reason}
        if kind:
            payload["kind"] = kind
        kb._append_event(conn, tid, "blocked", payload)
        return tid
    finally:
        conn.close()


def _suppression_rows(tmp_path):
    log = tmp_path / "home" / "logs" / "delivery-policy-suppressed.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _delivery_rows(tmp_path):
    log = tmp_path / "home" / "logs" / "delivery-journal.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def run_tick(tmp_path, monkeypatch):
    """Run one notifier tick against a temp board + temp log dir, returning the suppression rows."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "board.db"))
    monkeypatch.setattr(
        "hermes_constants.get_hermes_home", lambda: home, raising=False,
    )
    kb.init_db()

    def runner_tick(adapter, policy, platform=Platform.TELEGRAM):
        runner = _make_runner(adapter, platform)
        asyncio.run(_run_one_notifier_tick(monkeypatch, runner, policy))
        return runner

    runner_tick.rows = lambda: _suppression_rows(tmp_path)  # type: ignore[attr-defined]
    return runner_tick


def test_intermediate_completed_under_open_parent_is_suppressed_and_journalled(run_tick, tmp_path):
    tid = _completed_task(artifacts=["/tmp/report.md"], parent_open=True)
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())

    assert adapter.sent == [], "an intermediate card's completion must not message the owner"
    assert adapter.handled == [], "and must not wake the creator's session"
    rows = run_tick.rows()
    assert [r["event_kind"] for r in rows] == ["completed"]
    assert rows[0]["task_id"] == tid
    assert rows[0]["platform"] == "telegram"
    assert rows[0]["chat_id"] == "chat-1"
    assert rows[0]["reason"] == "service:intermediate_card"


def test_final_completion_sends_summary_passively_without_wake(run_tick, tmp_path):
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    notes = tmp_path / "notes.json"
    notes.write_text("{}", encoding="utf-8")
    tid = _completed_task(summary="Отчёт по конкурсу готов", artifacts=[str(pdf), str(notes)])
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())

    assert len(adapter.sent) == 1
    text = adapter.sent[0]["text"]
    assert tid in text
    assert "Отчёт по конкурсу готов" in text, "a final ping must carry the task summary, not just ✅"
    assert adapter.handled == [], "a final deliverable is passive: no wake turn"
    # The whitelist is the gate on Telegram again: the PDF rides out, the unmarked `.json` note
    # does not — and its suppression is journalled, naming the dropped file, rather than silent.
    assert adapter.documents == [str(pdf)]
    rows = run_tick.rows()
    assert [r["reason"] for r in rows] == ["service:extension:.json"]
    assert rows[0]["artifacts"] == ["notes.json"], "the suppression row names the dropped file"


def test_completed_without_summary_or_artifacts_sends_nothing(run_tick):
    _completed_task(summary="", artifacts=None)
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.sent == []
    assert [r["reason"] for r in run_tick.rows()] == ["service:empty_completed"]


def test_telegram_summary_only_completion_is_delivered_as_final(run_tick):
    """Card t_ff433791: completed with a text summary and no artifacts reaches Telegram.

    Default policy (``suppress_summary_only_completion=false``) → the notifier sends the
    summary text on telegram; the suppression journal stays empty.
    """
    tid = _completed_task(summary="Итог: отчёт собран, файлов нет")
    adapter = RecordingAdapter()
    run_tick(adapter, OwnerDeliveryConfig(enabled=True, platforms=("telegram",)))

    assert len(adapter.sent) == 1, "summary-only completion must ride out on telegram"
    assert tid in adapter.sent[0]["text"]
    assert "Итог: отчёт собран, файлов нет" in adapter.sent[0]["text"]
    assert adapter.handled == [], "a final summary is passive: no wake turn"
    assert run_tick.rows() == [], "a delivered summary is not a suppression"


def test_telegram_completion_with_artifacts_is_unchanged(run_tick, tmp_path):
    """With artifacts the delivery is exactly as before: attachments ride, summary passive."""
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    tid = _completed_task(summary="Отчёт готов", artifacts=[str(pdf)])
    adapter = RecordingAdapter()
    run_tick(adapter, OwnerDeliveryConfig(enabled=True, platforms=("telegram",)))

    assert len(adapter.sent) == 1
    assert tid in adapter.sent[0]["text"]
    assert adapter.documents == [str(pdf)]
    assert adapter.handled == []
    assert run_tick.rows() == []


def test_telegram_empty_completed_stays_suppressed(run_tick):
    """A completed event with neither summary nor artifacts is still ``service:empty_completed``."""
    _completed_task(summary="", artifacts=None)
    adapter = RecordingAdapter()
    run_tick(adapter, OwnerDeliveryConfig(enabled=True, platforms=("telegram",)))
    assert adapter.sent == []
    assert [r["reason"] for r in run_tick.rows()] == ["service:empty_completed"]


def test_shipped_policy_default_never_suppresses_summary_only():
    """Card t_ff433791: the shipped default is false — a new install never goes silent."""
    from hermes_cli.config_defaults_kanban import owner_delivery_policy_default

    shipped = owner_delivery_policy_default()
    assert shipped["suppress_summary_only_completion"] is False
    cfg = OwnerDeliveryConfig.from_config({"owner_delivery_policy": shipped})
    assert cfg.suppress_summary_only_completion is False


def test_telegram_analysis_card_summary_only_is_still_suppressed(run_tick):
    """Analysis-lane exception (suppress_terminal_assignees) is intact for summary-only cards."""
    _completed_task(summary="ИТОГ разбора", artifacts=None, assignee="09-independent-reviewer")
    adapter = RecordingAdapter()
    policy = OwnerDeliveryConfig(
        enabled=True,
        platforms=("telegram",),
        suppress_terminal_assignees=("09-independent-reviewer",),
    )
    run_tick(adapter, policy)
    assert adapter.sent == []
    assert [r["reason"] for r in run_tick.rows()] == ["service:analysis_card"]


def test_all_offlist_completion_is_journalled_with_named_files_and_digest(run_tick, tmp_path):
    """Acceptance #1/#4 on the REAL notifier path: a card whose completed handoff declares
    files, every one off the whitelist, with ``suppress_summary_only`` on.

    This is the exact shape of the t_fac4066c loss. The classifier drops it as ``offlist``,
    and the suppression row must carry BOTH the named reason AND the structured ``artifacts``
    list, so the owner digest can name the files and their extensions instead of a bare number.
    """
    report = tmp_path / "sat-imagery-rf.md"
    report.write_text("# Снимки\n", encoding="utf-8")
    sources = tmp_path / "sources.json"
    sources.write_text("[]", encoding="utf-8")
    tid = _completed_task(
        summary="Лучшие публично бесплатные снимки по РФ",
        artifacts=[str(report), str(sources)],
    )
    adapter = RecordingAdapter()
    # Narrow whitelist WITHOUT markdown plus file-only delivery reproduces the loss condition.
    policy = OwnerDeliveryConfig(
        platforms=("telegram",),
        artifact_extensions=(".pdf", ".docx"),
        suppress_summary_only_completion=True,
    )
    run_tick(adapter, policy)

    assert adapter.sent == [], "file-only delivery must not surface a summary-only completion"
    rows = run_tick.rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["task_id"] == tid
    # reason names the dropped files AND the structured field carries them for the digest.
    assert row["reason"] == "no_artifact_completion:offlist:2:sat-imagery-rf.md,sources.json"
    assert sorted(row["artifacts"]) == ["sat-imagery-rf.md", "sources.json"]

    # The digest over this real journal row names files + their extensions, not a bare count.
    import gateway.owner_delivery_policy as odp
    log = tmp_path / "home" / "logs" / "delivery-policy-suppressed.log"
    # The digest window is relative to the rows' real timestamps (the notifier writes them
    # at wall-clock time), so the digest must be taken at "now", not a fixed future instant.
    import time as _time
    data = odp.suppression_digest(hours=24, path=log, now=_time.time() + 60)
    assert data["count"] == 1
    text = odp.format_suppression_digest(data)
    assert "sat-imagery-rf.md" in text and "sources.json" in text, "digest names the hidden files"
    assert ".md" in data["extensions"] and ".json" in data["extensions"]


def test_service_artifacts_are_suppressed_and_journalled(run_tick, tmp_path):
    """Acceptance: a card's ``.py``/``.json``/``.sh``/``.log``/``.diff``/``.slice`` stays on the board."""
    script = tmp_path / "fix_bug.py"
    script.write_text("print('done')\n", encoding="utf-8")
    data = tmp_path / "result.json"
    data.write_text("{}", encoding="utf-8")
    shell = tmp_path / "run.sh"
    shell.write_text("#!/bin/sh\n", encoding="utf-8")
    log = tmp_path / "build.log"
    log.write_text("ok\n", encoding="utf-8")
    diff = tmp_path / "change.diff"
    diff.write_text("--- a\n+++ b\n", encoding="utf-8")
    slice_ = tmp_path / "chunk.slice"
    slice_.write_text("x", encoding="utf-8")
    tid = _completed_task(
        summary="Скрипт-фикс готов",
        artifacts=[str(script), str(data), str(shell), str(log), str(diff), str(slice_)],
    )
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())

    assert adapter.documents == [], "no service file may reach the owner's chat"
    assert len(adapter.sent) == 1, "the text summary still goes — the card's closing stays visible"
    assert tid in adapter.sent[0]["text"]
    reasons = sorted(r["reason"] for r in run_tick.rows())
    assert reasons == sorted(
        f"service:extension:{ext}" for ext in (".py", ".json", ".sh", ".log", ".diff", ".slice")
    )
    assert {r["task_id"] for r in run_tick.rows()} == {tid}
    assert {r["platform"] for r in run_tick.rows()} == {"telegram"}
    assert _delivery_rows(tmp_path) == [], "nothing was delivered past the gate, so no offlist row"


def test_deliverable_extension_is_delivered(run_tick, tmp_path):
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    docx = tmp_path / "report.docx"
    docx.write_bytes(b"PK\x03\x04")
    _completed_task(summary="Готово", artifacts=[str(pdf), str(docx)])
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert sorted(adapter.documents) == sorted([str(pdf), str(docx)])
    assert run_tick.rows() == [], "whitelisted files are not suppressed"


def test_explicit_final_mark_delivers_an_offlist_extension(run_tick, tmp_path):
    """A final ``.md`` report must not be lost to a list that exists to silence scripts."""
    report = tmp_path / "REPORT.md"
    report.write_text("# Итог\n", encoding="utf-8")
    script = tmp_path / "helper.py"
    script.write_text("print(1)\n", encoding="utf-8")
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="final md card", assignee="worker")
        _sub(tid, "telegram")
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (tid,))
        kb._append_event(conn, tid, "completed", {
            "summary": "Отчёт готов",
            "artifacts": [str(report), str(script)],
            "final_artifacts": [str(report)],
        })
    finally:
        conn.close()

    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.documents == [str(report)], "the marked final file rides out"
    assert [r["reason"] for r in run_tick.rows()] == ["service:extension:.py"]


def test_payload_final_true_delivers_every_artifact(run_tick, tmp_path):
    report = tmp_path / "REPORT.md"
    report.write_text("# Итог\n", encoding="utf-8")
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="whole-final card", assignee="worker")
        _sub(tid, "telegram")
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (tid,))
        kb._append_event(conn, tid, "completed", {
            "summary": "Отчёт готов", "artifacts": [str(report)], "final": True,
        })
    finally:
        conn.close()

    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.documents == [str(report)]
    assert run_tick.rows() == []


def test_no_artifact_survives_the_gate_but_the_text_still_goes(run_tick, tmp_path):
    """Acceptance #4: an empty artifact set after the gate must not silence the closing."""
    script = tmp_path / "only.py"
    script.write_text("print(1)\n", encoding="utf-8")
    tid = _completed_task(summary="Итог: смотри доску", artifacts=[str(script)])
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1, "the text summary is the closing event — always delivered"
    assert tid in adapter.sent[0]["text"]
    assert adapter.documents == []
    assert [r["reason"] for r in run_tick.rows()] == ["service:extension:.py"]


def test_blocked_needs_input_is_delivered_with_reason_and_wakes_once(run_tick, monkeypatch):
    tid = _blocked_task("needs_input", reason="нужен доступ к хранилищу")
    adapter = RecordingAdapter()
    wakes = []

    from gateway import kanban_watchers_notifier as notifier
    real_wake = notifier._KanbanNotification.wake

    async def counting_wake(self):
        wakes.append(self.task_id)
        return await real_wake(self)

    monkeypatch.setattr(notifier._KanbanNotification, "wake", counting_wake)
    run_tick(adapter, _policy())

    assert len(adapter.sent) == 1
    assert tid in adapter.sent[0]["text"]
    assert "нужен доступ к хранилищу" in adapter.sent[0]["text"], "the owner must see the question"
    assert wakes == [tid], "a decision wakes the creator exactly once"
    assert run_tick.rows() == []


def test_blocked_dependency_is_suppressed(run_tick):
    _blocked_task("dependency")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.sent == []
    assert adapter.handled == []
    assert [r["reason"] for r in run_tick.rows()] == ["service:blocked:dependency"]


def test_blocked_untyped_is_delivered_and_wakes(run_tick):
    """A legacy untyped block cannot move without the owner, so it must reach him."""
    tid = _blocked_task(None, reason="ждёт решения владельца")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1
    assert tid in adapter.sent[0]["text"]
    assert "ждёт решения владельца" in adapter.sent[0]["text"]
    assert len(adapter.handled) == 1, "a decision hands the turn back to the creator"
    assert run_tick.rows() == [], "a decision is delivered, not journalled as suppressed"


def test_sticky_gave_up_is_delivered_and_wakes(run_tick):
    """A sticky park is held for an operator: nobody resumes it automatically."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="parked card", assignee="worker")
        _sub(tid, "telegram")
        conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = ?", (tid,))
        kb._append_event(
            conn, tid, "gave_up",
            {"error": "бюджет итераций исчерпан", "failures": 3, "sticky": True},
        )
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1
    assert tid in adapter.sent[0]["text"]
    assert len(adapter.handled) == 1, "the owner has to unstick it: wake the creator"
    assert run_tick.rows() == []


def test_non_sticky_gave_up_is_delivered_without_wake(run_tick):
    """A non-``sticky`` give-up is a terminal failure: the setting chat gets the
    "не выполнено" ping with the payload reason; the creator is not woken (card t_d854b5e4)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="flaky card", assignee="worker")
        _sub(tid, "telegram")
        kb._append_event(conn, tid, "gave_up", {"error": "boom", "failures": 3})
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1, "the parked card must message the owner"
    assert tid in adapter.sent[0]["text"]
    assert "boom" in adapter.sent[0]["text"], "the ping carries the payload reason"
    assert adapter.handled == [], "a failure ping is passive: no creator turn"
    assert run_tick.rows() == [], "nothing suppressed: the failure was delivered"


@pytest.mark.parametrize("kind", ["crashed", "timed_out", "gave_up"])
def test_terminal_failure_events_are_delivered(run_tick, kind):
    """Regression (card t_d854b5e4): a terminal failure reaches the setting chat as a
    "не выполнено" outcome with the payload reason — never the suppression journal."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="flaky card", assignee="worker")
        _sub(tid, "telegram")
        kb._append_event(conn, tid, kind, {"error": "boom", "failures": 2, "limit_seconds": 60})
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1, f"a {kind} must reach the setting chat, not the suppression journal"
    assert tid in adapter.sent[0]["text"]
    assert "boom" in adapter.sent[0]["text"], "the ping carries the payload reason"
    assert adapter.handled == [], "a failure ping never wakes the creator"
    assert run_tick.rows() == [], "nothing suppressed: the failure was delivered"


@pytest.mark.parametrize("kind,payload", [
    ("archived", {}),
    ("unblocked", {}),
    ("status", {"status": "running"}),
    ("commented", {"author": "worker", "preview": "hi"}),
])
def test_adjacent_service_events_stay_suppressed(run_tick, kind, payload):
    """Regression (card t_d854b5e4): the new failed class must not leak — the neighbouring
    suppressed service events keep their suppression and journal row."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="quiet card", assignee="worker")
        _sub(tid, "telegram")
        kb._append_event(conn, tid, kind, payload)
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.sent == [], f"a {kind} must stay off the owner's chat"
    assert [r["event_kind"] for r in run_tick.rows()] == [kind]


def test_local_terminal_failure_is_a_passive_row(run_tick, monkeypatch):
    """Desktop local (send() is a no-op): the "не выполнено" line is recorded as a passive
    display row — t_684f9995 crashed into silence in a local setting chat (card t_d854b5e4)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="desktop flake", assignee="worker")
        _sub(tid, "local")
        kb._append_event(conn, tid, "crashed", {"exit_kind": "exited", "exit_code": 1})
    finally:
        conn.close()
    persisted = []

    async def fake_persist(runner, text, session_id, notify_category="result"):
        persisted.append({"text": text, "session_id": session_id})

    monkeypatch.setattr("gateway.wake.persist_kanban_passive_delivery", fake_persist)
    adapter = RecordingAdapter()
    adapter.delivers_passively = False
    run_tick(adapter, _policy(platforms=("telegram", "local")), platform=Platform.LOCAL)
    assert len(persisted) == 1, "the failure line must be recorded as a passive display row"
    assert tid in persisted[0]["text"]
    assert "exit 1" in persisted[0]["text"], "the ping carries the exit facts from the payload"
    assert adapter.handled == [], "a failure row never spends a turn"


def test_commented_and_review_requested_are_suppressed(run_tick):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="review card", assignee="worker")
        _sub(tid, "telegram")
        kb.add_comment(conn, tid, author="worker", body="готово, смотрите")
        kb._append_event(conn, tid, "review_requested", {"summary": "PR ready"})
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.sent == []
    assert adapter.handled == []
    assert sorted(r["event_kind"] for r in run_tick.rows()) == ["commented", "review_requested"]


# --- desktop / non-covered platforms keep the old behaviour ---------------------------


@pytest.mark.parametrize("platform,enum", [("local", Platform.LOCAL), ("api_server", Platform.API_SERVER)])
def test_local_platform_completion_delivers_as_before(run_tick, platform, enum):
    md = "/tmp/notes.md"
    _completed_task(artifacts=[md], parent_open=True, platform=platform)
    adapter = RecordingAdapter()

    delivered = {}
    real = GatewayRunner._deliver_kanban_artifacts

    async def spy(self, *, adapter, chat_id, metadata, event_payload, task, relation_task=None, event_kind=""):
        delivered["payload"] = event_payload
        delivered["task"] = task
        return await real(self, adapter=adapter, chat_id=chat_id, metadata=metadata,
                          event_payload=event_payload, task=task,
                          relation_task=relation_task, event_kind=event_kind)

    GatewayRunner._deliver_kanban_artifacts = spy
    try:
        run_tick(adapter, _policy(), platform=enum)
    finally:
        GatewayRunner._deliver_kanban_artifacts = real

    assert len(adapter.sent) == 1, "desktop/local must still get the ping"
    assert len(adapter.handled) == 1, "and still be woken"
    assert delivered["payload"]["artifacts"] == [md], "no extension filter off Telegram"
    assert delivered["task"] is not None
    assert run_tick.rows() == [], "nothing suppressed for a non-covered platform"


def test_analysis_lane_suppressed_on_telegram_only_not_local(run_tick):
    """D8: policy platforms [telegram, local] + suppress_terminal_assignees.

    AC-6 (analysis-lane terminal suppression) is Telegram-only: the desktop ``local``
    chat must still receive the completion of a 09-independent-reviewer card, while the
    same event on Telegram is suppressed as ``service:analysis_card``.
    """
    policy = OwnerDeliveryConfig(
        enabled=True, platforms=("telegram", "local"),
        suppress_terminal_assignees=("09-independent-reviewer", "15-sre-qa"),
    )
    _completed_task(summary="ИТОГ разбора", artifacts=["/tmp/postmortem.md"], platform="local",
                    assignee="09-independent-reviewer")
    local_adapter = RecordingAdapter()
    run_tick(local_adapter, policy, platform=Platform.LOCAL)
    assert len(local_adapter.sent) == 1, "local must still receive the terminal analysis-lane card"
    assert run_tick.rows() == [], "AC-6 suppression is Telegram-only"

    _completed_task(summary="ИТОГ разбора", artifacts=["/tmp/postmortem.md"], platform="telegram",
                    assignee="09-independent-reviewer")
    tg_adapter = RecordingAdapter()
    run_tick(tg_adapter, policy, platform=Platform.TELEGRAM)
    assert tg_adapter.sent == [], "on Telegram the analysis-lane card is suppressed"
    assert [r["reason"] for r in run_tick.rows()] == ["service:analysis_card"]


@pytest.mark.parametrize("kind", ["crashed", "commented", "review_requested"])
@pytest.mark.parametrize("platform,enum", [("local", Platform.LOCAL), ("api_server", Platform.API_SERVER)])
def test_local_platform_service_events_still_deliver(run_tick, kind, platform, enum):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="desktop card", assignee="worker")
        _sub(tid, platform)
        kb._append_event(conn, tid, kind, {"summary": "x", "author": "w", "preview": "p"})
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy(), platform=enum)
    assert len(adapter.sent) == 1
    assert run_tick.rows() == []


@pytest.mark.parametrize("platform,enum", [("local", Platform.LOCAL), ("api_server", Platform.API_SERVER)])
def test_local_platform_review_requested_still_wakes(run_tick, platform, enum):
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="desktop review", assignee="worker")
        _sub(tid, platform)
        kb._append_event(conn, tid, "review_requested", {"summary": "PR ready"})
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy(), platform=enum)
    assert len(adapter.handled) == 1, "wake is not narrowed off Telegram"


def test_enabled_false_restores_previous_behaviour(run_tick):
    """One-line rollback: ``enabled: false`` delivers every TERMINAL kind again."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="rolled back", assignee="worker")
        _sub(tid, "telegram")
        kb._append_event(conn, tid, "crashed", {"error": "boom"})
        kb._append_event(conn, tid, "commented", {"author": "w", "preview": "p"})
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy(enabled=False))

    assert len(adapter.sent) == 2, "without the policy both events are pinged as before"
    assert run_tick.rows() == []


def test_enabled_false_still_wakes_for_completed(run_tick):
    _completed_task(artifacts=["/tmp/report.md"])
    adapter = RecordingAdapter()
    run_tick(adapter, _policy(enabled=False))
    assert len(adapter.sent) == 1
    assert len(adapter.handled) == 1, "the old wake path is untouched when the policy is off"


def test_platforms_list_does_not_affect_other_platforms(run_tick):
    """``platforms: [telegram]`` alone decides the scope — local stays untouched."""
    _completed_task(artifacts=["/tmp/report.md"], parent_open=True, platform="local")
    _completed_task(artifacts=["/tmp/report.md"], parent_open=True, platform="telegram")

    local_adapter = RecordingAdapter()
    run_tick(local_adapter, _policy(), platform=Platform.LOCAL)
    assert len(local_adapter.sent) == 1, "local delivered even though the policy is on for telegram"
    assert run_tick.rows() == [], "a local tick journals nothing"

    telegram_adapter = RecordingAdapter()
    run_tick(telegram_adapter, _policy())
    assert telegram_adapter.sent == [], "the telegram card is held back by the policy"
    assert {r["platform"] for r in run_tick.rows()} == {"telegram"}


def test_both_adapters_in_one_runner_are_scoped_by_subscription_platform(run_tick, monkeypatch):
    """A runner serving every channel must still gate per subscription, not per process."""
    _completed_task(artifacts=["/tmp/notes.md"], parent_open=True, platform="local")
    _completed_task(artifacts=["/tmp/notes.md"], parent_open=True, platform="telegram")

    local_adapter, telegram_adapter = RecordingAdapter(), RecordingAdapter()
    runner = _make_runner(local_adapter, Platform.LOCAL)
    runner.adapters = {Platform.LOCAL: local_adapter, Platform.TELEGRAM: telegram_adapter}  # type: ignore[assignment]
    asyncio.run(_run_one_notifier_tick(monkeypatch, runner, _policy()))

    assert len(local_adapter.sent) == 1, "the desktop subscription keeps its ping"
    assert telegram_adapter.sent == [], "the telegram subscription stays silent"
    assert {r["platform"] for r in run_tick.rows()} == {"telegram"}


# --- cron half of the classifier -----------------------------------------------------
#
# The cron lane has the same two allowed classes as a card: an alert or a deliverable.
# Everything else is a routine digest and stays in cron/output/. These tests pin the
# ORDER (alert > hard failure > question > dedupe > artifact > digest) because a digest
# heuristic or a dedupe key eating a real alarm is the failure this lane must not have.


def _cron(text, *, is_digest=False, digest_key=None, already=None):
    return classify_message(
        source="cron", text=text, is_digest=is_digest,
        digest_key=digest_key, already_delivered=already,
    )


def test_cron_unchanged_monitor_report_is_a_routine_digest():
    category, reason = _cron("Здоровье RAG: changed: false, soft: [], hard: []")
    assert category is None
    assert reason == "routine_digest"


def test_cron_report_admitting_no_action_is_a_routine_digest():
    category, reason = _cron("Проверил корпус, ничего не изменил. Следующая проверка в 03:30.")
    assert category is None
    assert reason == "routine_digest"


def test_cron_digest_flag_alone_suppresses_a_neutral_report():
    category, _ = _cron("Корпус: 12 958 документов, граф пересобран за 4 мин", is_digest=True)
    assert category is None


def test_cron_nonempty_hard_list_is_attention_even_with_unchanged_markers():
    category, reason = _cron("changed: false; hard: [G3 index missing]; soft: []")
    assert category == CLASS_NEEDS_ATTENTION
    assert reason == "cron:hard_failure"


def test_cron_alert_wins_over_dedupe():
    marker = digest_key_for("job1", "⚠ RAG: индекс недоступен")
    category, _reason = _cron("⚠ RAG: индекс недоступен", digest_key=marker, already=True)
    assert category == CLASS_NEEDS_ATTENTION


def test_cron_question_is_attention_not_digest():
    category, reason = _cron("Нашёл два кандидата в дубли, какой вариант оставить?")
    assert category == CLASS_NEEDS_ATTENTION
    assert reason == "cron:question"


def test_cron_artifact_report_is_delivered():
    category, reason = _cron("Отчёт готов: /var/reports/rag-health-2026-11-30.pdf")
    assert category == CLASS_FINAL_ARTIFACT
    assert reason == "cron:artifact"


def test_cron_repeat_of_a_delivered_report_is_a_duplicate_even_with_a_file():
    text = "Отчёт готов: /var/reports/rag-health.pdf"
    key = digest_key_for("job1", text)
    category, reason = _cron(text, digest_key=key, already=True)
    assert category is None
    assert reason.startswith("duplicate:")


def test_cron_short_substantive_report_without_artifact_is_suppressed():
    category, reason = _cron("Проверил журналы, всё в порядке.")
    assert category is None
    assert reason == "routine_digest:report_without_artifact"


def test_cron_empty_report_is_suppressed():
    category, reason = _cron("   ")
    assert category is None
    assert reason == "routine_digest:empty"


# --- digest ledger + suppression summary ---------------------------------------------


def test_digest_ledger_remembers_only_what_was_booked(tmp_path):
    ledger = tmp_path / "cron-digest-seen.json"
    text = "Здоровье RAG: changed: false"
    key = digest_key_for("job1", text)
    assert digest_was_delivered(key, path=ledger) is False
    assert mark_digest_delivered(key, path=ledger, now=1_700_000_000) is True
    assert digest_was_delivered(key, path=ledger) is True
    # Whitespace is normalised: the same report with different line breaks is the same digest.
    assert digest_was_delivered(digest_key_for("job1", "Здоровье RAG:\n  changed: false"), path=ledger)
    # A different job id or different content is a different key.
    assert digest_was_delivered(digest_key_for("job2", text), path=ledger) is False
    assert digest_was_delivered(digest_key_for("job1", text + " now"), path=ledger) is False


def test_digest_ledger_is_bounded(tmp_path):
    ledger = tmp_path / "cron-digest-seen.json"
    for i in range(8):
        mark_digest_delivered(f"job1:key{i}", path=ledger, now=1_700_000_000 + i, keep=3)
    rows = json.loads(ledger.read_text(encoding="utf-8"))
    assert len(rows) == 3
    assert "job1:key7" in rows, "the newest entry survives the prune"
    assert "job1:key0" not in rows


def test_summarize_suppressed_counts_by_reason_class_and_chat(tmp_path):
    log = tmp_path / "delivery-policy-suppressed.log"
    now = 1_700_000_000
    rows = [
        ("routine_digest", "telegram", "chat-1", now - 60),
        ("routine_digest:report_without_artifact", "telegram", "chat-1", now - 120),
        ("duplicate:job1:abc", "telegram", "chat-2", now - 180),
        ("foreign_user:telegram:chat-9", "telegram", "chat-2", now - 240),
        ("routine_digest", "telegram", "chat-1", now - 48 * 3600),  # outside the window
    ]
    for reason, platform, chat, ts in rows:
        record_suppressed(task_id="t", event_kind="cron_report", platform=platform,
                          chat_id=chat, reason=reason, path=log, now=ts)
    summary = summarize_suppressed(hours=24, path=log, now=now)
    assert summary["total"] == 4
    assert summary["by_reason"]["routine_digest"] == 2
    assert summary["by_reason"]["duplicate"] == 1
    assert summary["by_reason"]["foreign_user"] == 1
    assert summary["by_chat"]["telegram:chat-1"] == 2
    assert summary["by_chat"]["telegram:chat-2"] == 2


# --- foreign chat --------------------------------------------------------------------


def test_foreign_recipient_is_same_platform_another_chat_only():
    assert foreign_recipient(
        origin_platform="telegram", origin_chat_id="chat-A",
        target_platform="telegram", target_chat_id="chat-B",
    )
    assert not foreign_recipient(
        origin_platform="telegram", origin_chat_id="chat-A",
        target_platform="telegram", target_chat_id="chat-A",
    )
    # A desktop/CLI session's card has no messaging origin: its artifacts must reach whoever
    # subscribed, on ANY chat of any platform (boundary t_01ca29df).
    assert not foreign_recipient(
        origin_platform="", origin_chat_id="",
        target_platform="telegram", target_chat_id="chat-B",
    )
    assert not foreign_recipient(
        origin_platform="local", origin_chat_id="desk-1",
        target_platform="telegram", target_chat_id="chat-B",
    )
    assert not foreign_recipient(
        origin_platform="telegram", origin_chat_id="chat-A",
        target_platform="slack", target_chat_id="chat-B",
    )


def _foreign_origin(tid, platform, chat_id):
    """Rebind the card's setting-chat binding (the delivery address, owner rule
    14.12.2026) — the only way a card can point at another chat."""
    conn = kbc.connect()
    try:
        conn.execute(
            "UPDATE tasks SET origin_platform = ?, origin_chat_id = ? WHERE id = ?",
            (platform, chat_id, tid),
        )
        conn.commit()
    finally:
        conn.close()


def test_event_from_another_chat_is_suppressed_as_foreign_user(run_tick, tmp_path, monkeypatch):
    tid = _completed_task(artifacts=["/tmp/report.pdf"], platform="telegram")
    _foreign_origin(tid, "telegram", "chat-OTHER")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())

    assert adapter.sent == [], "a card born in another chat must not report into this one"
    assert adapter.documents == []
    rows = run_tick.rows()
    assert [(r["task_id"], r["reason"]) for r in rows] == [(tid, "foreign_user:telegram:chat-OTHER")]


def test_desktop_origin_card_is_not_delivered_to_telegram_without_author_address(run_tick, tmp_path):
    """Boundary t_01ca29df SUPERSEDED by the explicit origin-binding rule (c540f43520,
    owner rule 14.12.2026): a cross-platform subscription does not establish identity on
    its own. A card bound to the desktop chat reaches a Telegram subscriber only when that
    chat is an explicitly registered address of the card's creator; without a registry
    stamp nothing is delivered and every event is journalled.
    """
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    page = tmp_path / "report.html"
    page.write_text("<html></html>", encoding="utf-8")
    tid = _completed_task(summary="Отчёт готов", artifacts=[str(pdf), str(page)], platform="telegram")
    _foreign_origin(tid, "local", "desk-1")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())

    assert adapter.sent == [], "a desktop-bound card has no proven Telegram recipient here"
    assert adapter.documents == []
    rows = run_tick.rows()
    assert rows and {r["reason"] for r in rows} == {"адресат не определён"}


def test_same_chat_origin_is_not_foreign(run_tick, monkeypatch):
    tid = _completed_task(summary="Готово", artifacts=["/tmp/report.pdf"], platform="telegram")
    _foreign_origin(tid, "telegram", "chat-1")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1
    assert run_tick.rows() == []


def test_unbound_card_is_journalled_no_origin_chat_and_never_delivered(run_tick):
    """Критерий 3 (t_76779c24): карточка без привязки постановки не имеет законного
    адресата — событие уходит в журнал с ``no-origin-chat`` и ни в один чат не
    доставляется (правило владельца 14.12.2026; эвристика «свежий живой чат» убрана)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="card without an address", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform="telegram", chat_id="chat-1")
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (tid,))
        kb._append_event(conn, tid, "completed", {"summary": "Готово"})
        conn.commit()
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.sent == [], "an unbound card must not report into any chat"
    assert adapter.documents == []
    rows = run_tick.rows()
    assert [(r["task_id"], r["reason"]) for r in rows] == [(tid, "no-origin-chat")]


# --- a question requiring a decision reaches the setting chat (t_778057f5) ------------

# > 160 chars: the historical status-clip length. The whole question must arrive, not a clip.
_LONG_QUESTION = (
    "Прежде чем продолжить, нужно ваше решение по архивации отчётов: вариант A — ежедневный "
    "снимок на Nextcloud с ретеншеном девяносто дней; вариант B — еженедельный архив tar.gz "
    "в объектное хранилище с версионированием; вариант C — ручная выгрузка по запросу. "
    "Какой вариант принимаем?"
)


def test_question_comment_is_a_decision_plain_comment_is_not():
    category, reason = classify_kanban_event(kind="commented", payload={"preview": _LONG_QUESTION})
    assert (category, reason) == ("decision", "commented:question")
    assert classify_kanban_event(kind="commented", payload={"preview": "готово, смотрите"}) == (
        None, "service:commented")
    assert comment_is_question({"body": "Какой вариант?"}) is True
    assert comment_is_question({"body": "готово"}) is False


def test_decision_question_text_field_priority_and_cap():
    assert decision_question_text({"question": "A?", "reason": "B?", "preview": "C?"}) == "A?"
    assert decision_question_text({"reason": "B?", "preview": "C?"}) == "B?"
    assert decision_question_text({"preview": "C?"}) == "C?"
    assert decision_question_text({}) == ""
    assert len(decision_question_text({"question": "д" * (DECISION_QUESTION_CLIP + 500)})) == DECISION_QUESTION_CLIP


def test_question_comment_reaches_telegram_in_full_and_is_not_suppressed(run_tick):
    """Комментарий-вопрос не подавляется молча (service:commented) и доходит целиком (>160)."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="question card", assignee="worker")
        _sub(tid, "telegram")
        kb.add_comment(conn, tid, author="worker", body=_LONG_QUESTION)
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1, "the question-comment must be delivered"
    assert _LONG_QUESTION in adapter.sent[0]["text"], "the full question travels, not a 160-char clip"
    assert adapter.handled == [], "a question-comment is a passive decision: no wake turn"
    assert run_tick.rows() == [], "nothing about a question may vanish into the suppression journal"


def test_blocked_question_over_160_chars_arrives_in_full(run_tick):
    """Блокировочный вопрос длиннее 160 знаков доходит целиком (decision clip 1200)."""
    _blocked_task(reason=_LONG_QUESTION)
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1
    assert _LONG_QUESTION in adapter.sent[0]["text"]
    assert run_tick.rows() == []


def test_question_comment_reaches_local_platform_unchanged(run_tick):
    """local (десктоп) не покрыт политикой — вопрос и там не должен подавляться."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="desktop question", assignee="worker")
        _sub(tid, "local")
        kb.add_comment(conn, tid, author="worker", body=_LONG_QUESTION)
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy(), platform=Platform.LOCAL)
    assert len(adapter.sent) == 1
    assert _LONG_QUESTION in adapter.sent[0]["text"]
    assert run_tick.rows() == []


def test_question_reaches_a_non_owner_telegram_user(run_tick):
    """У decision-полосы нет owner-гейта: вопрос доходит в чат постановки любого пользователя."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="user card", assignee="worker")
        _sub(tid, "telegram", chat_id="user-900-not-owner")
        kb.add_comment(conn, tid, author="worker", body=_LONG_QUESTION)
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1
    assert _LONG_QUESTION in adapter.sent[0]["text"]
    assert run_tick.rows() == []


def test_comment_preview_carries_a_full_question(run_tick):
    """The stored preview bound must not be where a question gets truncated."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="preview bound", assignee="worker")
        kb.add_comment(conn, tid, author="worker", body=_LONG_QUESTION)
        events = kb.list_events(conn, tid)
    finally:
        conn.close()
    commented = [e for e in events if e.kind == "commented"]
    assert commented and (commented[-1].payload or {})["preview"] == _LONG_QUESTION


# --- imperative decision request without "?" (t_d7fd3cb0) -------------------------------

# No "?" anywhere — the exact shape the 23.12 orchestrator audit found suppressed as
# ``service:commented``: a worker asks the owner to confirm a choice, in the imperative.
_IMPERATIVE_DECISION = (
    "Нужно ваше решение по архивации отчётов: вариант A — ежедневный снимок на Nextcloud "
    "с ретеншеном девяносто дней, вариант B — еженедельный архив tar.gz. Подтвердите "
    "выбор, и я продолжу."
)


def _commented_task(body, *, status=None, platform="telegram"):
    """A card with a journalled ``commented`` event; optional explicit card status."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="decision comment card", assignee="worker")
        _sub(tid, platform)
        if status:
            conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))
        kb.add_comment(conn, tid, author="worker", body=body)
        conn.commit()
        return tid
    finally:
        conn.close()


@pytest.mark.parametrize("status", ["blocked", "triage", "review"])
def test_imperative_decision_comment_on_awaiting_card_is_a_decision(status):
    """Императивный запрос решения без «?» на карточке, ожидающей человека — вопрос-решение."""
    category, reason = classify_kanban_event(
        kind="commented",
        payload={"preview": _IMPERATIVE_DECISION},
        task=_Task(assignee="worker", status=status),
    )
    assert (category, reason) == ("decision", "commented:question")


def test_imperative_marker_on_running_card_is_a_candidate_not_a_decision():
    """Тот же текст на running-карточке не доставляется, но различим в журнале."""
    category, reason = classify_kanban_event(
        kind="commented",
        payload={"preview": _IMPERATIVE_DECISION},
        task=_Task(assignee="worker", status="running"),
    )
    assert category is None
    assert reason == "candidate:question"


def test_plain_comment_on_awaiting_card_stays_service_commented():
    """Обычный комментарий на blocked-карточке — прежнее ``service:commented``."""
    category, reason = classify_kanban_event(
        kind="commented",
        payload={"preview": "работаю дальше, жду результаты тестов"},
        task=_Task(assignee="worker", status="blocked"),
    )
    assert (category, reason) == (None, "service:commented")


def test_explicit_question_field_is_recognised_without_mark_or_status():
    """Явный признак ``question`` в payload доверяется без «?» и без статуса карточки."""
    assert comment_is_question({"question": "Подтвердите вариант А"}) is True
    category, reason = classify_kanban_event(
        kind="commented",
        payload={"question": "Подтвердите вариант А"},
        task=_Task(assignee="worker", status="running"),
    )
    assert (category, reason) == ("decision", "commented:question")


def test_comment_has_decision_marker_matches_the_list():
    assert comment_has_decision_marker({"preview": "Подтвердите выбор варианта"}) is True
    assert comment_has_decision_marker({"preview": "Как поступим дальше"}) is True
    assert comment_has_decision_marker({"preview": "Разрешите продолжить"}) is True
    assert comment_has_decision_marker({"preview": "Согласны ли вы с планом"}) is True
    assert comment_has_decision_marker({"preview": "готово, смотрите"}) is False


def test_imperative_decision_comment_on_blocked_card_reaches_telegram(run_tick):
    """Императивный вопрос без «?» на blocked-карточке доставляется в telegram целиком."""
    tid = _commented_task(_IMPERATIVE_DECISION, status="blocked")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert len(adapter.sent) == 1, "an imperative decision request without '?' must be delivered"
    assert tid in adapter.sent[0]["text"]
    assert _IMPERATIVE_DECISION in adapter.sent[0]["text"]
    assert adapter.handled == [], "a question-comment is a passive decision: no wake turn"
    assert run_tick.rows() == [], "a recognised question leaves no suppression row"


def test_imperative_decision_comment_reaches_local_platform(run_tick):
    """local (десктоп) не покрыт политикой — императивный вопрос и там не подавляется."""
    tid = _commented_task(_IMPERATIVE_DECISION, status="blocked", platform="local")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy(), platform=Platform.LOCAL)
    assert len(adapter.sent) == 1
    assert tid in adapter.sent[0]["text"]
    assert _IMPERATIVE_DECISION in adapter.sent[0]["text"]
    assert run_tick.rows() == []


def test_plain_comment_on_blocked_card_stays_suppressed(run_tick):
    """Обычный комментарий на blocked-карточке — прежнее ``service:commented`` в журнале."""
    _commented_task("работаю дальше, жду результаты тестов", status="blocked")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.sent == []
    assert [r["reason"] for r in run_tick.rows()] == ["service:commented"]


def test_marker_on_running_card_is_journalled_as_candidate_question(run_tick):
    """Кандидат-вопрос — различимая запись ``candidate:question``, а не общее ``service:commented``."""
    tid = _commented_task(_IMPERATIVE_DECISION, status="running")
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert adapter.sent == [], "a marker on a card that awaits nothing stays suppressed"
    rows = run_tick.rows()
    assert [(r["task_id"], r["reason"]) for r in rows] == [(tid, "candidate:question")]


# --- unread-badge category on the passive desktop lane (finding H-1, card t_f42434f2) ----


def _mission_closure_task(*, platform="local", mode="notify"):
    """A mission root whose whole component closed; the root's ``completed`` event is journalled.

    The connected component (root + child, both ``done``) is what makes the notifier compute a
    ``mission_root`` summary: a lone card close is that card's final, not a mission closure.
    """
    conn = kbc.connect()
    try:
        root = kb.create_task(conn, title="mission root", assignee="worker")
        child = kb.create_task(conn, title="mission child", assignee="worker")
        kb.link_tasks(conn, parent_id=root, child_id=child)
        conn.execute("UPDATE tasks SET status = 'done' WHERE id IN (?, ?)", (root, child))
        _sub(root, platform, mode=mode)
        kb._append_event(conn, root, "completed", {"summary": "Миссия завершена"})
        return root
    finally:
        conn.close()


def _capture_passive_rows(monkeypatch):
    """Capture ``persist_kanban_passive_delivery`` calls (the notifier imports it per call)."""
    persisted = []

    async def fake_persist(runner, text, session_id, notify_category="result"):
        persisted.append({"text": text, "session_id": session_id, "category": notify_category})

    monkeypatch.setattr("gateway.wake.persist_kanban_passive_delivery", fake_persist)
    return persisted


def test_mission_closure_on_notify_only_desktop_is_result(run_tick, monkeypatch):
    """H-1 (owner rule 24.12): «миссия завершена» on a notify-only desktop subscription must
    raise the unread badge — the passive row carries ``notification_category='result'``.

    Regression: ``wake_diagnostic`` was ``all([]) = True`` for a batch with no wake kinds (a
    notify-only sub never has any), so the passive mission-closure row was stamped
    ``diagnostic`` and the badge stayed down.
    """
    tid = _mission_closure_task(mode="notify")
    persisted = _capture_passive_rows(monkeypatch)
    adapter = RecordingAdapter()
    adapter.delivers_passively = False
    run_tick(adapter, _policy(platforms=("telegram", "local")), platform=Platform.LOCAL)
    assert len(persisted) == 1, "the mission close must land as a passive display row"
    assert tid in persisted[0]["text"]
    assert persisted[0]["category"] == "result", (
        "a mission closure is a result: the badge rule must not depend on wake_diagnostic"
    )


def test_routine_completion_on_notify_wake_desktop_stays_diagnostic(run_tick, monkeypatch):
    """A lone card close is NOT a mission closure: the passive row stays ``diagnostic`` (no
    badge) on both subscription modes — the owner rule keeps the badge for decisions and
    mission closes only."""
    tid = _completed_task(summary="Карточка готова", platform="local")
    persisted = _capture_passive_rows(monkeypatch)
    adapter = RecordingAdapter()
    adapter.delivers_passively = False
    run_tick(adapter, _policy(platforms=("telegram", "local")), platform=Platform.LOCAL)
    assert len(persisted) == 1
    assert tid in persisted[0]["text"]
    assert persisted[0]["category"] == "diagnostic", (
        "a routine card close must not raise the unread badge"
    )


def test_mission_closure_on_notify_wake_wakes_with_result_category(run_tick, monkeypatch):
    """On notify+wake the mission closure routes through ``mission_terminal`` (a real wake) and
    that wake carries the ``result`` category — the badge rule holds on both subscription modes."""
    tid = _mission_closure_task(mode="notify+wake")
    wakes = []

    async def fake_deliver_wake(adapter, *, text, session_id="", source=None,
                                notification_category="result", **kw):
        wakes.append({"text": text, "session_id": session_id, "category": notification_category})

    monkeypatch.setattr("gateway.wake.deliver_wake", fake_deliver_wake)
    persisted = _capture_passive_rows(monkeypatch)
    adapter = RecordingAdapter()
    adapter.delivers_passively = False
    run_tick(adapter, _policy(platforms=("telegram", "local")), platform=Platform.LOCAL)
    assert len(wakes) == 1, "a mission closure on notify+wake is a wake, not a passive row"
    assert tid in wakes[0]["text"]
    assert wakes[0]["category"] == "result"
    assert persisted == [], "the mission route never writes a passive final row for its root"


def test_terminal_failure_on_notify_only_desktop_stays_diagnostic(run_tick, monkeypatch):
    """A terminal failure is infrastructure attention: its passive row stays ``diagnostic`` even
    though a notify-only batch has no wake kinds at all — the category is stated explicitly,
    never derived from the (now non-vacuous) ``wake_diagnostic``."""
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="desktop flake", assignee="worker")
        _sub(tid, "local", mode="notify")
        kb._append_event(conn, tid, "crashed", {"exit_kind": "exited", "exit_code": 1})
    finally:
        conn.close()
    persisted = _capture_passive_rows(monkeypatch)
    adapter = RecordingAdapter()
    adapter.delivers_passively = False
    run_tick(adapter, _policy(platforms=("telegram", "local")), platform=Platform.LOCAL)
    assert len(persisted) == 1, "the failure line must be recorded as a passive display row"
    assert tid in persisted[0]["text"]
    assert persisted[0]["category"] == "diagnostic", "a failure never raises the unread badge"
