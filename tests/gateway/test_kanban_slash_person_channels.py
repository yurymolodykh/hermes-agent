"""The slash ``/kanban create`` path subscribes the ordering PERSON, not just the chat (F6, t_6e38e89c).

``_kanban_auto_subscribe`` used to write only the origin subscription — the chat that typed
the command. The person behind the sender stamp is the card's customer: the tool and
dashboard create paths book every channel that person is reachable on (Telegram from the
ACL bindings registry) and journal each gap through ``ensure_person_channels``. The slash
path must run the same resolution, or a customer whose command came from the desktop chat
never learns the card finished on Telegram.
"""
import asyncio
import json

import pytest

from gateway.config import Platform
from gateway.run import GatewayRunner
from gateway.session import SessionSource


class _PersonRegistry:
    """Owner-shaped registry: Telegram stored as a BARE number beside scope labels."""

    _PEOPLE = {
        "person/yury": ("person/yury", "uid:1001", "cron-owner", "125805788", "basic:yury"),
        "person/quiet": ("person/quiet", "uid:77"),
    }

    def person_of(self, subject):
        text = str(subject or "").strip()
        for slug, stamps in self._PEOPLE.items():
            if text == slug or text in stamps:
                return slug
        return None

    def subjects_of(self, subject):
        slug = self.person_of(subject)
        if slug is None:
            return ()
        return tuple(dict.fromkeys((slug, *self._PEOPLE[slug])))


@pytest.fixture
def person_registry(monkeypatch):
    import hermes_acl_bindings as hb
    from hermes_cli import kanban_customer as kc

    fake = _PersonRegistry()
    monkeypatch.setattr(hb, "load_cached", lambda: fake)
    monkeypatch.setattr(kc, "notifier_profile_for", lambda platform, user_id="", chat_id="": "01-orchestrator")
    return fake


@pytest.fixture
def kanban_db(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "kanban.db"))
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    return tmp_path / "kanban.db"


def _run_slash_create(source, title):
    """Create a card and run the slash auto-subscribe for *source*, as the gateway does."""
    from gateway.platforms.event import MessageEvent
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._kanban_notifier_profile = "default"
    with kbc.connect() as conn:
        task = kb.create_task(conn, title=title)
    out = asyncio.run(
        runner._kanban_auto_subscribe(MessageEvent(text="/kanban create", source=source), task, None)
    )
    return task, out


def _subs(task_id):
    from hermes_cli import kanban_db_connect as kbc, kanban_db_notify as kbn

    with kbc.connect() as conn:
        return kbn.list_notify_subs(conn, task_id)


def test_slash_create_subscribes_the_person_both_channels(kanban_db, person_registry):
    """Acceptance: a card created via _kanban_auto_subscribe for a person with both
    channels carries BOTH subscriptions — the ordering local chat AND the Telegram
    address from the ACL registry."""
    source = SessionSource(platform=Platform.LOCAL, chat_id="local-1", chat_type="dm",
                           user_id="uid:1001", profile="01-orchestrator")
    task, out = _run_slash_create(source, "slash-created by a person")
    assert out  # the " (subscribed for updates)" suffix is still appended
    subs = _subs(task)
    assert {s["platform"] for s in subs} == {"local", "telegram"}
    tg = [s for s in subs if s["platform"] == "telegram"][0]
    assert tg["chat_id"] == "125805788"
    assert tg["delivery_mode"] == "notify"
    assert tg["notifier_profile"] == "01-orchestrator"
    # The origin subscription is untouched: it keeps the ordering chat's own route.
    local = [s for s in subs if s["platform"] == "local"][0]
    assert local["chat_id"] == "local-1"
    assert local["notifier_profile"] == "01-orchestrator"


def test_slash_create_journals_the_missing_telegram_address(kanban_db, person_registry):
    """A person without a Telegram address gets the gap journalled, never silence."""
    from gateway.kanban_delivery import journal_path

    source = SessionSource(platform=Platform.LOCAL, chat_id="local-1", chat_type="dm",
                           user_id="uid:77", profile="01-orchestrator")
    task, _ = _run_slash_create(source, "slash-created by a quiet person")
    assert {s["platform"] for s in _subs(task)} == {"local"}
    rows = [json.loads(line) for line in journal_path().read_text(encoding="utf-8").splitlines()]
    mine = [r for r in rows if r["task_id"] == task]
    assert [r["reason"] for r in mine] == ["no-telegram-address"]
    assert mine[0]["subject"] == "person/quiet"


def test_slash_create_surface_sender_stays_origin_only(kanban_db, person_registry):
    """A sender no registry record names books nothing extra — today's behaviour, and
    no journal row: the person guard refuses a bare number before any subscription."""
    from gateway.kanban_delivery import journal_path

    source = SessionSource(platform=Platform.LOCAL, chat_id="local-1", chat_type="dm",
                           user_id="999999999", profile="01-orchestrator")
    task, out = _run_slash_create(source, "slash-created by a stranger")
    assert out
    assert {s["platform"] for s in _subs(task)} == {"local"}
    assert not journal_path().exists()
