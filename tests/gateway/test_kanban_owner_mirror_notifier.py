"""End-to-end: a desktop-born card's ``completed`` delivery mirrors its file to the owner's Telegram.

The unit tests in ``test_kanban_owner_mirror.py`` pin the mirror's own decisions. This file
drives the REAL notifier path (``_notifier_collect`` → ``_KanbanNotification.deliver``) the way
the bug was produced: a card whose only subscription is the desktop (``local``) channel, whose
adapter cannot attach files. What must hold:

* the file reaches the owner's Telegram chat, with a ``[Telegram]`` line in the log and a
  ``delivered`` row in ``delivery-journal.log`` (acceptance criterion 1);
* a card with a Telegram subscription gets exactly ONE copy — the subscription's own tick
  sends it, the mirror stays out of the way (criterion 2);
* a transport failure leaves a row naming the cause (criterion 3).
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest

from gateway import kanban_owner_mirror as mirror
from gateway.config import GatewayConfig, Platform
from gateway.kanban_watchers_notifier import _KanbanNotification, _notifier_collect
from gateway.run import GatewayRunner
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


class DesktopAdapter:
    """The desktop channel: chat messages only, no native attachment transport."""

    def __init__(self):
        self.sent = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    def extract_local_files(self, text):
        return [], text


class TelegramAdapter:
    """A real Telegram-shaped transport: records the attachments it was asked to send."""

    def __init__(self, fail=False):
        self.sent = []
        self.documents = []
        self.fail = fail

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        if self.fail:
            from gateway.platforms.base import SendResult

            return SendResult(success=False, error="bot was blocked by the user")
        self.documents.append({"chat_id": chat_id, "path": file_path, "caption": caption})

    async def send_multiple_images(self, chat_id, images, metadata=None, human_delay=0.0):
        from gateway.platforms.base import SendResult

        for url, _caption in images:
            self.documents.append({"chat_id": chat_id, "path": url})
        return SendResult(success=True, message_id="1")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(home / "kanban.db"))
    (home / "logs").mkdir(parents=True)
    kb.init_db()
    return home


class _SessionStore:
    """Minimal stand-in for the production runner's session store: the passive final row
    (t_616dbde6) is appended here; a real GatewayRunner always has one."""

    def __init__(self):
        self.rows = []

    def append_to_transcript(self, session_id, message):
        self.rows.append((session_id, message))


def _runner(*, desktop=None, telegram=None):
    r = GatewayRunner.__new__(GatewayRunner)
    r.session_store = _SessionStore()
    r.adapters = {}
    if desktop is not None:
        r.adapters[Platform.LOCAL] = desktop
    if telegram is not None:
        r.adapters[Platform.TELEGRAM] = telegram
    r._profile_adapters = {}
    r._primary_profile_name = "default"
    r._kanban_notifier_profile = "default"
    r._kanban_dispatcher_lock_handle = object()
    r._kanban_sub_fail_counts = {}
    r.config = GatewayConfig(multiplex_profiles=False, profile_routes=[])
    return r


def _card(sub_platform: str, chat_id: str, artifact: Path, notifier_profile: str = "") -> str:
    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="Инфографика СНО", assignee="02-hermes-platform")
        kbn.add_notify_sub(conn, task_id=task_id, platform=sub_platform, chat_id=chat_id,
                           notifier_profile=notifier_profile or None)
        kb.complete_task(conn, task_id, summary="готово", metadata={"artifacts": [str(artifact)]})
    return task_id


def _tick(runner, notifier_profile="default"):
    rows = _notifier_collect(runner, kb, notifier_profile=notifier_profile, gc_due=False, gc_retention_days=30)

    for row in rows:
        asyncio.run(_KanbanNotification(runner, row, platform_cls=Platform, sub_fail_counts={}).deliver())
    return rows


def _patch_owner(monkeypatch, chat_id: str = "125805788"):
    """Owner identity + the deduplication fact, without touching a real ACL/dashboard file.

    The mirror reads ``owner_telegram_chat_ids`` (identity) and
    ``owner_telegram_subscription_chats`` (does the OWNER already have a telegram sub on this
    card?) — both are patched so the test exercises the seam, not the users file.
    """
    monkeypatch.setattr(mirror, "owner_telegram_chat_ids", lambda: [chat_id] if chat_id else [])
    monkeypatch.setattr(mirror, "owner_subject", lambda: "")


def _rows(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_desktop_card_delivers_the_file_to_the_owner_telegram(home, monkeypatch, caplog):
    artifact = home / "card.html"
    artifact.write_text("<html>СНО</html>", encoding="utf-8")
    task_id = _card("local", "local-f80f324f", artifact)

    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    _patch_owner(monkeypatch)

    with caplog.at_level(logging.INFO, logger="gateway.kanban_owner_mirror"):
        rows = _tick(_runner(desktop=desktop, telegram=telegram))

    assert [r["task"].id for r in rows] == [task_id], "the local subscription must still be served"
    assert desktop.sent, "the card's own channel still gets its notification"
    assert [d["path"] for d in telegram.documents] == [str(artifact)], "the file itself must arrive"
    assert telegram.documents[0]["chat_id"] == "125805788"
    assert "Итоговый артефакт карточки" in telegram.documents[0]["caption"]
    assert "[Telegram]" in caplog.text

    delivery = _rows(home / "logs" / "delivery-journal.log")
    assert any(r["task_id"] == task_id and r["platform"] == "telegram"
               and r["reason"].startswith("owner-mirror:delivered") for r in delivery)
    notify = _rows(home / "logs" / "notify-delivery.jsonl")
    assert any(r["task_id"] == task_id and r["verdict"] == "delivered"
               and r["reason"].startswith("owner-mirror:delivered") for r in notify)


def test_a_desktop_local_session_adapter_still_mirrors_its_html_to_the_owner_telegram(home, monkeypatch):
    """DEFECT D1, the real transport: a ``platform=local`` subscription served by the ACTUAL
    ``LocalSessionAdapter`` reports a text notice as ``success=True``. ``adapter_can_attach_files``
    used to answer by method override, so the notifier recorded ``delivered`` and the mirror
    returned ``None`` silently — the owner never saw the file. A notice-only channel must report
    ``unconfirmed`` so the mirror fires ``send_document`` on the Telegram adapter."""
    from gateway.session_local import LocalSessionAdapter

    artifact = home / "card.html"
    artifact.write_text("<html>СНО</html>", encoding="utf-8")
    task_id = _card("local", "local-f80f324f", artifact)

    _patch_owner(monkeypatch)

    desktop = LocalSessionAdapter(type("_Authority", (), {"sessions": {}})())
    telegram = TelegramAdapter()

    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [d["path"] for d in telegram.documents] == [str(artifact)], (
        "a desktop (local) subscription must mirror its artifact to the owner's Telegram, not go "
        "silent via a text notice that reports success")
    assert telegram.documents[0]["chat_id"] == "125805788"
    assert any(r["task_id"] == task_id and r["reason"].startswith("owner-mirror:delivered")
              for r in _rows(home / "logs" / "delivery-journal.log"))


def test_a_telegram_card_gets_exactly_one_copy(home, monkeypatch):
    artifact = home / "card.html"
    artifact.write_text("<html>x</html>", encoding="utf-8")
    _card("telegram", "125805788", artifact)

    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    _patch_owner(monkeypatch)

    _tick(_runner(desktop=desktop, telegram=telegram))

    assert len(telegram.documents) == 1, "the subscription delivers once; the mirror must not repeat it"
    reasons = [r["reason"] for r in _rows(home / "logs" / "notify-delivery.jsonl")
               if r["task_id"] and r["platform"] == "telegram"]
    assert not any(r.startswith("owner-mirror:delivered") for r in reasons)


def test_a_failed_mirror_lands_in_the_journal_with_its_reason(home, monkeypatch):
    artifact = home / "card.html"
    artifact.write_text("<html>x</html>", encoding="utf-8")
    task_id = _card("local", "local-f80f324f", artifact)

    _patch_owner(monkeypatch)

    _tick(_runner(desktop=DesktopAdapter(), telegram=TelegramAdapter(fail=True)))

    rows = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == task_id]
    failed = [r for r in rows if r["verdict"] == "failed" and r["reason"].startswith("owner-mirror:failed")]
    assert failed, "a lost copy must never be silent"
    assert "bot was blocked by the user" in failed[0]["reason"]
    assert any("owner-mirror:failed" in r["reason"]
               for r in _rows(home / "logs" / "delivery-journal.log"))


def test_the_mirror_never_sends_more_than_the_source_channel_was_given(home, monkeypatch):
    """Acceptance criterion 4: the mirror inherits the policy's artifact set, it does not widen it.

    The payload the notifier hands the mirror is the one the delivery policy already shaped, so a
    file withheld from the source channel cannot ride out on the owner's copy. Pinning the
    payload the mirror actually receives is what keeps a future narrowing (the service-extension
    rule) authoritative instead of the mirror becoming a second, more permissive path.
    """
    artifact = home / "card.html"
    artifact.write_text("<html>x</html>", encoding="utf-8")
    _card("local", "local-f80f324f", artifact)

    from gateway import owner_delivery_policy as odp
    from gateway import kanban_watchers_notifier as kwn

    # The policy governs this channel and withholds one file from the deliverable set.
    monkeypatch.setattr(odp.OwnerDeliveryConfig, "covers", lambda self, platform: True)
    monkeypatch.setattr(kwn, "_policy_artifact_payload",
                        lambda task_id, platform, chat_id, payload, ext: {"artifacts": [str(artifact)]})

    seen = {}

    async def _fake_mirror(**kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(mirror, "mirror_final_artifacts", _fake_mirror)

    _tick(_runner(desktop=DesktopAdapter(), telegram=TelegramAdapter()))

    assert seen["event_payload"] == {"artifacts": [str(artifact)]}, (
        "the mirror must be handed the policy-shaped set, never the raw event payload")
    assert seen["source_profile"] is None, (
        "a subscription without a notifier_profile resolves on the primary map (None), not a guess")
    assert "source_profile" in seen, (
        "the mirror resolves the transport on the card's own subscription profile, "
        "so the notifier must hand it `kanban_notify_subs.notifier_profile`")


def test_a_desktop_card_does_not_ship_service_files_to_the_owner_telegram(home, monkeypatch):
    """The DEFECT of t_c608971e criterion 4: the mirror bypassed the owner's extension rule.

    A card born in the desktop (``local``) session is not a platform the delivery policy covers,
    so the notifier never narrowed its payload — ``policy_active`` is ``False`` and
    ``_policy_artifact_payload`` is skipped. The mirror, which always sends to Telegram, then took
    the payload as-is and shipped the card's intermediate ``.py``/``.json`` files to the owner's
    personal chat, past the standing rule "only final artifacts, no JSONs, no intermediate python".

    The gate therefore belongs to the mirror's DESTINATION platform: the same whitelist is applied
    there, and every withheld file is journalled as ``service:extension:<ext>`` so the narrowing
    is never silent.
    """
    report = home / "report.html"
    report.write_text("<html>СНО</html>", encoding="utf-8")
    script = home / "tool.py"
    script.write_text("print(1)\n", encoding="utf-8")
    data = home / "data.json"
    data.write_text("{}\n", encoding="utf-8")
    task_id = _card_multi("local", "local-f80f324f", [report, script, data])

    desktop, telegram = AttachingDesktopAdapter(success=False), TelegramAdapter()
    _patch_owner(monkeypatch)

    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [Path(d["path"]).name for d in telegram.documents] == ["report.html"], (
        "only the deliverable may reach the owner's Telegram; service files must stay on the board")
    suppressed = [r for r in _rows(home / "logs" / "delivery-policy-suppressed.log")
                  if r["task_id"] == task_id]
    reasons = sorted(r["reason"] for r in suppressed)
    assert reasons == ["service:extension:.json", "service:extension:.py"], (
        f"each withheld service file must be journalled, got {reasons}")
    assert all(r["platform"] == "telegram" for r in suppressed)
    assert not any(r["reason"].startswith("owner-mirror:delivered:3")
                   for r in _rows(home / "logs" / "delivery-journal.log"))


def _card_multi(sub_platform: str, chat_id: str, artifacts: list[Path]) -> str:
    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="Инфографика СНО", assignee="02-hermes-platform")
        kbn.add_notify_sub(conn, task_id=task_id, platform=sub_platform, chat_id=chat_id,
                           notifier_profile=None)
        kb.complete_task(conn, task_id, summary="готово",
                         metadata={"artifacts": [str(p) for p in artifacts]})
    return task_id


def test_a_desktop_card_marked_final_keeps_its_offlist_report(home, monkeypatch):
    """The escape hatch survives the new gate: a card that declares ``final: true`` wins."""
    report = home / "report.md"
    report.write_text("# отчёт\n", encoding="utf-8")

    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="Отчёт", assignee="02-hermes-platform")
        kbn.add_notify_sub(conn, task_id=task_id, platform="local", chat_id="local-1",
                           notifier_profile=None)
        kb.complete_task(conn, task_id, summary="готово",
                         metadata={"artifacts": [str(report)], "final": True})

    desktop, telegram = AttachingDesktopAdapter(success=False), TelegramAdapter()
    _patch_owner(monkeypatch)

    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [Path(d["path"]).name for d in telegram.documents] == ["report.md"]


def test_a_desktop_card_on_a_multiplex_host_reaches_the_owner_telegram(home, monkeypatch, caplog):
    """The live shape: the gateway runs as the default profile with multiplex serving the bots.

    ``runner.adapters`` (the primary map) is empty because the default profile holds no bot token;
    the owner's bot lives in ``_profile_adapters["01-orchestrator"]`` and the card's subscription
    names that profile. The mirror must resolve the transport THERE — this is the regression that
    left every desktop-born card with ``owner-mirror:skipped:telegram-adapter-unavailable``.
    """
    artifact = home / "card.html"
    artifact.write_text("<html>СНО</html>", encoding="utf-8")
    task_id = _card("local", "local-f80f324f", artifact, notifier_profile="01-orchestrator")

    desktop, telegram = DesktopAdapter(), TelegramAdapter()
    runner = _runner(desktop=None, telegram=None)  # primary map: no Telegram bot at all
    # Live shape: the served secondary owns both its LOCAL adapter (every profile has one) and
    # its bot. It has a credential platform, so `_adapters_for_profile` hands out ITS map alone —
    # the local subscription must be served from there, and the mirror must find TELEGRAM there.
    runner._profile_adapters = {"01-orchestrator": {Platform.LOCAL: desktop, Platform.TELEGRAM: telegram}}
    runner.config = GatewayConfig(multiplex_profiles=True, profile_routes=[])

    _patch_owner(monkeypatch)

    with caplog.at_level(logging.INFO, logger="gateway.kanban_owner_mirror"):
        _tick(runner, notifier_profile="01-orchestrator")

    assert [d["path"] for d in telegram.documents] == [str(artifact)], (
        "a desktop-born card on a multiplex host must still reach the owner's Telegram")
    assert telegram.documents[0]["chat_id"] == "125805788"
    assert "[Telegram]" in caplog.text
    assert any(r["task_id"] == task_id and r["reason"].startswith("owner-mirror:delivered")
               for r in _rows(home / "logs" / "delivery-journal.log"))


class AttachingDesktopAdapter:
    """The desktop channel WITH a responding ``send_document`` — the shape under test.

    ``success=False`` is what the real local channel answers: ``BasePlatformAdapter``'s media
    fallback sends a text notice ("файл: /path") and reports the upload as failed. ``success=True``
    is the same adapter having actually put the file somewhere the owner could open.
    """

    def __init__(self, success: bool):
        self.success = success
        self.sent = []
        self.documents = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text})

    def extract_local_files(self, text):
        return [], text

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        from gateway.platforms.base import SendResult

        if not self.success:
            return SendResult(success=False, error="local channel cannot attach files")
        self.documents.append({"chat_id": chat_id, "path": file_path})
        return SendResult(success=True, message_id="1")


def test_a_local_channel_that_cannot_attach_still_sends_the_file_to_the_owner(home, monkeypatch):
    """Criterion 1, the live shape: the desktop answers ``success=False`` and announces the path.

    This is the exact production behaviour the mirror exists for — the adapter does not raise,
    it returns a failed SendResult while the user sees a text line naming a host path they
    cannot open on the phone.
    """
    artifact = home / "card.html"
    artifact.write_text("<html>СНО</html>", encoding="utf-8")
    task_id = _card("local", "local-f80f324f", artifact)

    desktop, telegram = AttachingDesktopAdapter(success=False), TelegramAdapter()
    _patch_owner(monkeypatch)

    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [d["path"] for d in telegram.documents] == [str(artifact)], (
        "an unconfirmed local attachment must be mirrored to the owner")
    assert telegram.documents[0]["chat_id"] == "125805788"
    assert "Итоговый артефакт карточки" in telegram.documents[0]["caption"]
    # Both halves are journalled: the source channel's unconfirmed upload AND the mirror's copy.
    rows = [r for r in _rows(home / "logs" / "notify-delivery.jsonl") if r["task_id"] == task_id]
    failed = [r for r in rows if r["verdict"] == "failed"]
    assert failed, "the failed local upload must leave a row"
    assert failed[0]["reason"].startswith("upload-failed:1/1")
    mirrored = [r for r in rows if r["reason"].startswith("owner-mirror:delivered")]
    assert mirrored and mirrored[0]["chat_id"] == "125805788", "the owner's copy is its own row"


def test_a_local_channel_that_confirms_the_attachment_gets_no_second_copy(home, monkeypatch):
    """Criterion 2: a source that CONFIRMED the upload is left alone — no duplicate."""
    artifact = home / "card.html"
    artifact.write_text("<html>СНО</html>", encoding="utf-8")
    _card("local", "local-f80f324f", artifact)

    desktop, telegram = AttachingDesktopAdapter(success=True), TelegramAdapter()
    _patch_owner(monkeypatch)

    _tick(_runner(desktop=desktop, telegram=telegram))

    assert [d["path"] for d in desktop.documents] == [str(artifact)], "the source got the file"
    assert telegram.documents == [], "a confirmed attachment must not be mirrored"
    assert not any(r["reason"].startswith("owner-mirror:delivered")
                   for r in _rows(home / "logs" / "delivery-journal.log"))
