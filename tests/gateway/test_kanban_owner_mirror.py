"""Owner mirror: a desktop-born card's final artifacts must also reach the owner's Telegram.

The bug this covers: a card created in a desktop (``local``) session has a single ``local``
subscription; that adapter inherits ``BasePlatformAdapter.send_document``, which answers with a
text notice instead of a file. The deliverable was therefore announced in the desktop chat and
never attached anywhere, while the owner's standing rule says final artifacts reach Telegram.

Tests here pin the three properties the fix must not lose: the file actually goes out over the
Telegram adapter, a card that already has a Telegram subscription is not sent twice, and every
non-delivery leaves a journal row naming its reason.
"""

import asyncio
import json
from pathlib import Path

import pytest

from gateway import kanban_owner_mirror as mirror
from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult


class NoAttachAdapter(BasePlatformAdapter):
    """Stands in for the desktop channel: sends text, has no native file transport."""

    def __init__(self):
        super().__init__(PlatformConfig(enabled=True), Platform.LOCAL)
        self.sent = []

    async def connect(self, *, is_reconnect=False):
        return True

    async def disconnect(self):
        return None

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": content})
        return SendResult(success=True, message_id="1")

    async def get_chat_info(self, chat_id):
        return {"id": chat_id, "type": "dm"}


class AttachingAdapter(BasePlatformAdapter):
    """A real Telegram-shaped adapter: keeps the deliverable."""

    def __init__(self):
        super().__init__(PlatformConfig(enabled=True), Platform.TELEGRAM)
        self.documents = []
        self.images = []
        self.fail_documents = False

    async def connect(self, *, is_reconnect=False):
        return True

    async def disconnect(self):
        return None

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=True, message_id="1")

    async def send_document(self, chat_id, file_path, caption=None, file_name=None,
                            reply_to=None, metadata=None, **kwargs):
        if self.fail_documents:
            return SendResult(success=False, error="chat not found")
        self.documents.append({"chat_id": chat_id, "path": file_path, "caption": caption})
        return SendResult(success=True, message_id="2")

    async def send_multiple_images(self, chat_id, images, metadata=None, human_delay=0.0):
        self.images.append({"chat_id": chat_id, "images": list(images)})
        return SendResult(success=True, message_id="3")

    async def get_chat_info(self, chat_id):
        return {"id": chat_id, "type": "dm"}


class _Runner:
    def __init__(self, telegram=None):
        self.adapters = {Platform.TELEGRAM: telegram} if telegram is not None else {}

    def _authorization_adapter(self, platform, profile=None):
        return self.adapters.get(platform)


class _Task:
    def __init__(self, task_id="t_desktop1", title="Инфографика СНО"):
        self.id = task_id
        self.title = title


@pytest.fixture()
def journals(tmp_path):
    return {"journal": tmp_path / "logs" / "notify-delivery.jsonl",
            "delivery": tmp_path / "logs" / "delivery-journal.log",
            "suppressed": tmp_path / "logs" / "delivery-policy-suppressed.log"}


def _paths(journals):
    return {"journal": journals["delivery"], "notify_journal": journals["journal"],
            "suppression_journal": journals["suppressed"]}


@pytest.fixture(autouse=True)
def _shipped_policy(monkeypatch):
    """Pin the mirror's destination policy to the shipped defaults (Telegram, owner whitelist).

    The mirror reads the policy at call time from the active profile's config; a test must not
    depend on the machine's own ``kanban.owner_delivery_policy`` block.
    """
    from gateway.owner_delivery_policy import OwnerDeliveryConfig

    monkeypatch.setattr(mirror, "_owner_delivery_config",
                        lambda: OwnerDeliveryConfig(), raising=False)


def _html(tmp_path, name="card.html"):
    path = tmp_path / name
    path.write_text("<html></html>", encoding="utf-8")
    return str(path)


def _patch_identity(monkeypatch, chat_id="555000"):
    monkeypatch.setattr(mirror, "owner_telegram_chat_ids", lambda: [chat_id] if chat_id else [])
    monkeypatch.setattr(mirror, "owner_subject", lambda: "")
    # No owner Telegram subscription on the card: the deduplication fact the mirror reads.
    monkeypatch.setattr(mirror, "owner_telegram_subscription_chats", lambda **kw: [])
    # The per-recipient copy step needs a real ACL; the mirror's own logic is what is under test.
    monkeypatch.setattr(BasePlatformAdapter, "filter_local_delivery_paths",
                        staticmethod(lambda paths, **kw: [p for p in paths if Path(p).is_file()]))


def _run(**kwargs):
    # Every case gets both journal paths: a test must never write under the real HERMES_HOME.
    kwargs.setdefault("journal", kwargs.get("notify_journal"))
    return asyncio.run(mirror.mirror_final_artifacts(**kwargs))


def _rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# --- the core scenario ----------------------------------------------------------------


def test_desktop_card_artifact_is_mirrored_to_the_owner_telegram(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    artifact = _html(tmp_path)

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-f80f324f",
                  event_payload={"artifacts": [artifact], "summary": "готово"},
                  **_paths(journals))

    assert reason == "owner-mirror:delivered:1_artifact(s)"
    assert [d["path"] for d in telegram.documents] == [artifact]
    assert telegram.documents[0]["chat_id"] == "555000"
    assert "t_desktop1" in telegram.documents[0]["caption"], "the copy names the card it belongs to"
    # Both journals carry the success, and the delivery journal is what the dedup reads.
    assert any(r["reason"].startswith("owner-mirror:delivered") for r in _rows(journals["journal"]))
    assert any("owner-mirror:delivered" in r["reason"] for r in _rows(journals["delivery"]))


def test_images_ride_the_image_batch_and_names_not_the_chat_id(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    png = tmp_path / "card.png"
    png.write_bytes(b"\x89PNG\r\n")

    _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
         source_platform="local", source_chat_id="local-1",
         event_payload={"artifacts": [str(png)]}, **_paths(journals))

    assert telegram.images and telegram.images[0]["chat_id"] == "555000"
    assert telegram.documents == []


# --- deduplication --------------------------------------------------------------------


def test_a_card_with_a_telegram_subscription_is_not_mirrored(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)
    monkeypatch.setattr(mirror, "owner_telegram_subscription_chats", lambda **kw: ["555000"])
    telegram = AttachingAdapter()

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason == "owner-mirror:skipped:telegram-subscription-exists"
    assert telegram.documents == [], "the telegram subscription's own tick delivers the file"
    assert _rows(journals["journal"])[0]["verdict"] == "refused"
    assert _rows(journals["journal"])[0]["reason"] == reason


def test_a_second_notifier_retry_does_not_send_the_file_twice(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    artifact = _html(tmp_path)
    kwargs = dict(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [artifact]}, **_paths(journals))

    assert _run(**kwargs) == "owner-mirror:delivered:1_artifact(s)"
    assert _run(**kwargs) == "owner-mirror:skipped:already-mirrored"
    assert len(telegram.documents) == 1, "one deliverable, one copy"


def test_a_source_channel_that_attaches_files_is_left_alone(tmp_path, monkeypatch, journals):
    """The mirror is a seam for channels that CANNOT attach — not a second copy for all."""
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=AttachingAdapter(),
                  source_platform="telegram", source_chat_id="777",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason is None
    assert telegram.documents == []
    assert _rows(journals["journal"]) == [], "an inapplicable mirror is not a refusal event"


# --- failures are journalled, never silent --------------------------------------------


def test_transport_failure_is_journalled_with_its_cause(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    telegram.fail_documents = True

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason is not None and reason.startswith("owner-mirror:failed:0/1")
    assert "chat not found" in (reason or "")
    row = _rows(journals["journal"])[0]
    assert row["verdict"] == "failed"
    assert row["task_id"] == "t_desktop1"
    assert "chat not found" in row["reason"]


def test_an_unknown_owner_address_is_a_journalled_skip(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch, chat_id="")
    telegram = AttachingAdapter()

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason == "owner-mirror:skipped:no-owner-telegram-address"
    assert telegram.documents == []
    assert _rows(journals["journal"])[0]["reason"] == reason


def test_a_disconnected_telegram_adapter_is_a_journalled_skip(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)

    reason = _run(runner=_Runner(None), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason == "owner-mirror:skipped:telegram-adapter-unavailable"
    assert _rows(journals["journal"])[0]["verdict"] == "refused"


def test_a_missing_artifact_file_is_not_an_event_at_all(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [str(tmp_path / "gone.html")]}, **_paths(journals))

    assert reason is None
    assert telegram.documents == []


def test_a_completion_without_artifacts_is_not_mirrored(tmp_path, monkeypatch, journals):
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"summary": "только текст"}, **_paths(journals))

    assert reason is None
    assert telegram.documents == []


# --- the destination gate: service extensions never reach the owner's Telegram ---------


def _service_files(tmp_path):
    report = tmp_path / "report.html"
    report.write_text("<html></html>", encoding="utf-8")
    script = tmp_path / "tool.py"
    script.write_text("print(1)\n", encoding="utf-8")
    data = tmp_path / "data.json"
    data.write_text("{}\n", encoding="utf-8")
    return [str(report), str(script), str(data)]


def test_service_extensions_are_withheld_and_journalled(tmp_path, monkeypatch, journals):
    """The mirror always sends to Telegram, so the owner's whitelist applies at the destination.

    The bypass this pins: on a ``local`` subscription ``policy_active`` is ``False``, the
    notifier never narrows the payload, and the mirror used to ship ``.py``/``.json`` files
    straight to the owner's personal chat.
    """
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    report, script, data = _service_files(tmp_path)

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [report, script, data]}, **_paths(journals))

    assert reason == "owner-mirror:delivered:1_artifact(s)", reason
    assert [d["path"] for d in telegram.documents] == [report]
    suppressed = [r["reason"] for r in _rows(journals["suppressed"])]
    assert sorted(suppressed) == ["service:extension:.json", "service:extension:.py"]
    assert all(r["platform"] == "telegram" for r in _rows(journals["suppressed"]))
    # Each suppressed row names the dropped file that stayed on the board, never a silent loss.
    assert sorted(r["artifacts"][0] for r in _rows(journals["suppressed"])) == ["data.json", "tool.py"]


def test_a_card_marked_final_ships_its_offlist_artifact(tmp_path, monkeypatch, journals):
    """The ``final: true`` escape hatch is honoured at the destination gate too."""
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    report = tmp_path / "report.md"
    report.write_text("# отчёт\n", encoding="utf-8")

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [str(report)], "final": True}, **_paths(journals))

    assert reason == "owner-mirror:delivered:1_artifact(s)"
    assert [d["path"] for d in telegram.documents] == [str(report)]


def test_only_service_files_is_a_journalled_skip_not_an_empty_delivery(tmp_path, monkeypatch, journals):
    """When nothing survives the gate the mirror says so — it does not report a delivery."""
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    script = tmp_path / "tool.py"
    script.write_text("print(1)\n", encoding="utf-8")

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [str(script)]}, **_paths(journals))

    assert reason == "owner-mirror:skipped:no-deliverable-artifact"
    assert telegram.documents == []
    assert [r["reason"] for r in _rows(journals["suppressed"])] == ["service:extension:.py"]


def test_policy_rollback_ships_the_payload_as_before(tmp_path, monkeypatch, journals):
    """``enabled: false`` is the documented rollback: no destination gate, no suppression."""
    from gateway.owner_delivery_policy import OwnerDeliveryConfig

    _patch_identity(monkeypatch)
    monkeypatch.setattr(mirror, "_owner_delivery_config",
                        lambda: OwnerDeliveryConfig(enabled=False), raising=False)
    telegram = AttachingAdapter()
    report, script, data = _service_files(tmp_path)

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [report, script, data]}, **_paths(journals))

    assert reason == "owner-mirror:delivered:3_artifact(s)"
    assert len(telegram.documents) == 3
    assert _rows(journals["suppressed"]) == []


# --- identity -------------------------------------------------------------------------

def _root_install(tmp_path, monkeypatch, *, root_users, profile_users=None):
    """A two-table install: the root sign-in table and (optionally) the profile's own."""
    root = tmp_path / ".hermes"
    root.mkdir()
    (root / "dashboard-users.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in root_users), encoding="utf-8")
    (root / "dashboard-users.jsonl").chmod(0o600)
    (root / "config.yaml").write_text(
        "dashboard:\n  basic_auth:\n    users_file: dashboard-users.jsonl\n", encoding="utf-8")
    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda **kw: root)

    own = None
    if profile_users is not None:
        profile = tmp_path / "profile"
        profile.mkdir()
        own = profile / "users.jsonl"
        own.write_text("".join(json.dumps(row) + "\n" for row in profile_users), encoding="utf-8")
        own.chmod(0o600)
    monkeypatch.setattr(mirror, "owner_users_file_candidates", lambda: [
        p for p in (root / "dashboard-users.jsonl", own) if p is not None])
    return root, own


def test_owner_address_comes_from_the_users_file_role_not_a_literal(tmp_path, monkeypatch):
    _root_install(tmp_path, monkeypatch, root_users=[
        {"login": "boss", "role": "owner", "telegram_id": "424242", "password_hash": "scrypt$x"},
        {"login": "clerk", "role": "user", "telegram_id": "999", "password_hash": "scrypt$y"},
    ])

    assert mirror.owner_telegram_chat_id() == "424242"


def test_the_owner_address_is_empty_when_no_owner_binding_exists(tmp_path, monkeypatch):
    _root_install(tmp_path, monkeypatch, root_users=[
        {"login": "clerk", "role": "user", "telegram_id": "999", "password_hash": "scrypt$y"},
    ])

    assert mirror.owner_telegram_chat_id() == ""


def test_a_profile_scope_still_finds_the_owner_in_the_root_sign_in_table(tmp_path, monkeypatch):
    """The bug: the notifier tick runs bound to a profile whose own users_file has no owner row.

    ``01-orchestrator`` names ``users_file: users.jsonl`` — four ordinary people, no
    ``role: owner`` — so a profile-scoped lookup answered "no owner" for every card and every
    mirror was journalled as ``skipped:no-owner-telegram-address``. The owner's binding lives in
    the root install's table, which the lookup must consult first.
    """
    _root_install(
        tmp_path, monkeypatch,
        root_users=[{"login": "boss", "role": "owner", "telegram_id": "424242",
                     "password_hash": "scrypt$x"}],
        profile_users=[{"login": "clerk", "role": "user", "telegram_id": "999",
                        "password_hash": "scrypt$y"}],
    )

    assert mirror.owner_telegram_chat_id() == "424242"


def test_the_root_table_is_consulted_first_but_the_profile_table_is_a_fallback(tmp_path, monkeypatch):
    _root, own = _root_install(
        tmp_path, monkeypatch,
        root_users=[{"login": "clerk", "role": "user", "telegram_id": "999",
                     "password_hash": "scrypt$y"}],
        profile_users=[{"login": "boss", "role": "owner", "telegram_id": "424242",
                        "password_hash": "scrypt$x"}],
    )

    assert own is not None and own.parent == tmp_path / "profile"
    assert mirror.owner_telegram_chat_id() == "424242"


def test_the_candidate_resolver_reads_the_root_config_before_the_profile_table(tmp_path, monkeypatch):
    """The real resolver (not the stub): root install's ``users_file`` first, profile's second."""
    root = tmp_path / ".hermes"
    root.mkdir()
    (root / "config.yaml").write_text(
        "dashboard:\n  basic_auth:\n    users_file: dashboard-users.jsonl\n", encoding="utf-8")
    root_table = root / "dashboard-users.jsonl"
    root_table.write_text("", encoding="utf-8")
    profile_table = tmp_path / "profile-users.jsonl"
    profile_table.write_text("", encoding="utf-8")

    monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda **kw: root)
    monkeypatch.setattr(mirror, "_profile_users_file_path", lambda: profile_table)

    assert mirror.owner_users_file_candidates() == [root_table, profile_table]


def test_adapter_capability_detection_follows_the_transport_not_the_name():
    assert mirror.adapter_can_attach_files(NoAttachAdapter()) is False
    assert mirror.adapter_can_attach_files(AttachingAdapter()) is True


def test_the_desktop_local_adapter_is_not_a_file_transport():
    """DEFECT D1: LocalSessionAdapter overrides send_document to publish a TEXT notice
    (``failure_notice_sent=True``) yet ``adapter_can_attach_files`` used to answer by method
    override, so the mirror assumed the file was attached and went silent. The transport's
    contract says a notice-only channel cannot attach files."""
    from gateway.session_local import LocalSessionAdapter

    assert mirror.adapter_can_attach_files(LocalSessionAdapter(type("_A", (), {"sessions": {}})())) is False


# --- multiplex: the bot lives on a SERVED profile, not on the launch profile ----------
#
# Live shape of the host this bug was reported on: the gateway process is launched with the
# default profile (whose map has no bot), and ``TELEGRAM_BOT_TOKEN`` exists only in
# ``profiles/01-orchestrator/.env``. ``runner.adapters`` is therefore empty while the connected
# adapter sits under ``runner._profile_adapters["01-orchestrator"]``. Asking only the primary map
# answered "telegram-adapter-unavailable" for every mirror attempt and the owner got no copy.


class _MultiplexRunner(_Runner):
    """A multiplexing runner: the default map is empty, the bot is a served profile's."""

    def __init__(self, telegram=None, profile="01-orchestrator"):
        super().__init__(telegram=None)  # the launch profile has no bot
        self._profile_adapters = {profile: {Platform.TELEGRAM: telegram}} if telegram else {}
        self._primary_profile_name = "default"

    def _adapters_for_profile(self, profile):
        if not profile or profile == self._primary_profile_name:
            return self.adapters
        return self._profile_adapters.get(profile, {})

    def _authorization_adapter(self, platform, profile=None):
        return self._adapters_for_profile(profile).get(platform)


def test_mirror_finds_the_bot_on_the_served_profile_under_multiplex(tmp_path, monkeypatch, journals):
    """The regression: a card born in the desktop session of a multiplexing host."""
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()
    artifact = _html(tmp_path)

    reason = _run(runner=_MultiplexRunner(telegram), task=_Task(),
                  source_adapter=NoAttachAdapter(), source_platform="local",
                  source_chat_id="local-f80f324f", source_profile="01-orchestrator",
                  event_payload={"artifacts": [artifact]}, **_paths(journals))

    assert reason == "owner-mirror:delivered:1_artifact(s)", reason
    assert [d["path"] for d in telegram.documents] == [artifact]
    assert telegram.documents[0]["chat_id"] == "555000"


def test_multiplex_without_any_connected_bot_still_skips_loudly(tmp_path, monkeypatch, journals):
    """No bot anywhere is still a named journal row, not a silent loss."""
    _patch_identity(monkeypatch)
    runner = _MultiplexRunner(telegram=None)

    reason = _run(runner=runner, task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  source_profile="01-orchestrator",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason == "owner-mirror:skipped:telegram-adapter-unavailable"
    assert _rows(journals["journal"])[0]["reason"] == reason


def test_a_profile_bot_does_not_beat_the_launch_profile_when_that_one_has_it(tmp_path, monkeypatch, journals):
    """Specificity: the primary map is asked before an unnamed served profile."""
    _patch_identity(monkeypatch)
    primary = AttachingAdapter()
    other = AttachingAdapter()

    class BothRunner(_Runner):
        def __init__(self):
            super().__init__(telegram=primary)
            self._profile_adapters = {"02-hermes-platform": {Platform.TELEGRAM: other}}

        def _authorization_adapter(self, platform, profile=None):
            if not profile:
                return self.adapters.get(platform)
            return self._profile_adapters.get(profile, {}).get(platform)

    _run(runner=BothRunner(), task=_Task(), source_adapter=NoAttachAdapter(),
         source_platform="local", source_chat_id="local-1",
         event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert len(primary.documents) == 1 and other.documents == []


# --- the owner's own home channel names the profile that may carry the copy -------------------
#
# Live shape (t_f633b7a8): the gateway is launched as ``default`` (no bot), ``_kanban_notifier_profile``
# is therefore ``default`` too, and the only connected Telegram adapter belongs to
# ``01-orchestrator`` — the profile whose own ``TELEGRAM_HOME_CHANNEL`` IS the owner's chat. Asking
# only the card's profile / the launch profile answered "no transport" while the bot sat one map away.


class _OwnerHomeRunner(_MultiplexRunner):
    """Launch profile has no bot; the bot's profile owns the owner's chat as its home channel."""

    def __init__(self, telegram=None, *, home_chat="555000", profile="01-orchestrator"):
        super().__init__(telegram=telegram, profile=profile)
        self._kanban_notifier_profile = "default"
        self._home_chat = home_chat
        self._home_profile = profile

    def _served_home_channel_transports(self):
        from gateway.config import HomeChannel

        class _Transport:
            adapter = None

        home = HomeChannel(platform=Platform.TELEGRAM, chat_id=self._home_chat, name="Home")
        cfg = PlatformConfig(enabled=True, home_channel=home)
        yield None, Platform.TELEGRAM, PlatformConfig(enabled=False), None, None
        yield self._home_profile, Platform.TELEGRAM, cfg, home, _Transport()


def test_mirror_finds_the_bot_of_the_profile_that_owns_the_owner_home_channel(tmp_path, monkeypatch, journals):
    """The regression: launch profile has no bot, the bot's profile owns the owner's chat."""
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()

    reason = _run(runner=_OwnerHomeRunner(telegram), task=_Task(),
                  source_adapter=NoAttachAdapter(), source_platform="local",
                  source_chat_id="local-1", source_profile="02-hermes-platform",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason == "owner-mirror:delivered:1_artifact(s)", reason
    assert telegram.documents[0]["chat_id"] == "555000"


def test_a_bot_whose_profile_does_not_own_the_owner_chat_is_not_borrowed(tmp_path, monkeypatch, journals):
    """Credential boundary: a served profile with a bot, but a DIFFERENT home channel, is not asked."""
    _patch_identity(monkeypatch)
    telegram = AttachingAdapter()

    class _ForeignHome(_OwnerHomeRunner):
        def __init__(self):
            super().__init__(telegram, home_chat="999999")  # somebody else's chat

    reason = _run(runner=_ForeignHome(), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  source_profile="02-hermes-platform",
                  event_payload={"artifacts": [_html(tmp_path)]}, **_paths(journals))

    assert reason == "owner-mirror:skipped:telegram-adapter-unavailable"
    assert telegram.documents == []


def test_owner_home_channel_profiles_names_only_matching_telegram_homes(monkeypatch):
    _patch_identity(monkeypatch)
    assert mirror.owner_home_channel_profiles(_OwnerHomeRunner(AttachingAdapter())) == ["01-orchestrator"]
    # An enumeration failure degrades to "unknown", never to an exception.
    class _Broken:
        def _served_home_channel_transports(self):
            raise RuntimeError("no served set yet")

    assert mirror.owner_home_channel_profiles(_Broken()) == []



def test_owner_telegram_subscription_of_the_same_person_suppresses_the_mirror(tmp_path, monkeypatch, journals):
    """Regression (t_e9e14f27): a card whose owner holds BOTH a local and a Telegram
    subscription — the backfilled bare-stamp address — must not get a second mirror copy.

    Unlike the stubbed dedup case above, the deduplication fact is read from the card's
    real rows here: neither ``owner_telegram_subscription_chats`` nor
    ``subscription_is_owner`` is stubbed, so the bare numeric owner stamp (``555000``
    beside ``uid:1001``, the bootstrap record shape) must match on its own.
    """
    monkeypatch.setattr(mirror, "owner_telegram_chat_ids", lambda: ["555000"])
    monkeypatch.setattr(mirror, "owner_subject", lambda: "person/yury")
    monkeypatch.setattr(mirror, "owner_identity_stamps",
                        lambda: {"uid:1001", "cron-owner", "person/yury", "555000"})
    monkeypatch.setattr(mirror, "_list_subs", lambda **kw: [
        {"platform": "local", "chat_id": "local-1", "user_id": "uid:1001"},
        {"platform": "telegram", "chat_id": "555000", "user_id": "555000"},
    ])
    monkeypatch.setattr(BasePlatformAdapter, "filter_local_delivery_paths",
                        staticmethod(lambda paths, **kw: [p for p in paths if Path(p).is_file()]))
    telegram = AttachingAdapter()
    artifact = _html(tmp_path)

    reason = _run(runner=_Runner(telegram), task=_Task(), source_adapter=NoAttachAdapter(),
                  source_platform="local", source_chat_id="local-1",
                  event_payload={"artifacts": [artifact], "summary": "готово"},
                  **_paths(journals))

    assert reason == "owner-mirror:skipped:telegram-subscription-exists"
    assert telegram.documents == [], "the owner's own telegram sub delivers the file once"
