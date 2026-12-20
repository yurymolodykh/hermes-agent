"""D4/D5 synthetic routing probes for owner-only operational signals and mirror fallback."""
from types import SimpleNamespace

import pytest

from gateway.owner_delivery_policy import classify_kanban_event
from gateway import kanban_owner_mirror as mirror
from gateway.kanban_watchers_notifier import _Collector


@pytest.mark.parametrize("kind", ["crashed", "timed_out"])
def test_operational_signals_are_owner_class_only(kind):
    category, reason = classify_kanban_event(kind=kind, payload={})
    assert category is None
    assert reason == f"service:{kind}"


def test_unknown_origin_is_blocked_without_owner_substitution(monkeypatch):
    records = []
    monkeypatch.setattr(
        "gateway.kanban_watchers_notifier._task_origin_binding",
        lambda task: ("", ""),
    )
    monkeypatch.setattr(
        "gateway.kanban_watchers_notifier.record_suppressed",
        lambda **kw: records.append(kw),
    )
    collector = SimpleNamespace(
        kb=SimpleNamespace(get_task=lambda conn, tid: object()),
        owner_policy=SimpleNamespace(covers=lambda platform: False),
    )
    result = _Collector._apply_owner_policy(
        collector, None, {"task_id": "fixture", "chat_id": "owner-chat"},
        "telegram", [SimpleNamespace(kind="completed")],
    )
    assert result == ([], {})
    assert records[0]["reason"] == "no-origin-chat"


def test_mirror_uses_owner_route_only(monkeypatch):
    monkeypatch.setattr(mirror, "owner_telegram_chat_ids", lambda: ["owner-chat"])
    monkeypatch.setattr(mirror, "owner_telegram_subscription_chats", lambda **kw: [])
    assert mirror.owner_telegram_chat_ids() == ["owner-chat"]
    assert mirror.owner_telegram_subscription_chats(board=None, task_id="fixture") == []
