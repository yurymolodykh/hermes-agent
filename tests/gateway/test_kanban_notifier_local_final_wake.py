"""A closed card must land in a chat that has no passive delivery path.

2026-12-05 the owner policy was extended to ``local`` (desktop) subscriptions. That
platform's adapter has ``supports_async_delivery = False``: ``send()`` is a no-op and the
transport refuses attachments, so the wake self-post is the only way a completion can reach
the chat. The policy treated it as passively delivered and dropped 591 completions with zero
notifications in the owner's desktop chats.
"""

from types import SimpleNamespace

import pytest

from gateway import kanban_watchers_notifier as n
from gateway.owner_delivery_policy import CLASS_FINAL_ARTIFACT, CLASS_NEEDS_ATTENTION


class _PushAdapter:
    supports_async_delivery = True

    async def send(self, *a, **k):  # pragma: no cover - never called here
        raise AssertionError("send must not be used by this test")


class _LocalAdapter:
    """Desktop chat: no push, no attachment transport."""

    supports_async_delivery = False

    async def send(self, *a, **k):  # pragma: no cover
        raise AssertionError("local send() is a no-op in the real adapter")


def _notification(push: bool, kinds):
    evs = [
        SimpleNamespace(id=i + 1, kind=kind, payload={"summary": "готово: отчёт собран"})
        for i, kind in enumerate(kinds)
    ]
    note = n._KanbanNotification.__new__(n._KanbanNotification)
    note.d = {
        "events": evs,
        "categories": {ev.id: (CLASS_FINAL_ARTIFACT if ev.kind == "completed" else CLASS_NEEDS_ATTENTION, "test") for ev in evs},
        "owner_policy": None,
    }
    note.categories = note.d["categories"]
    note.task_id = "t_test"
    note.task = SimpleNamespace(session_id="local-session", result="итог", assignee="01-orchestrator")
    note.title = "карточка"
    note.board_slug = "default"
    note.sub = {"task_id": "t_test", "chat_id": "local-session", "platform": "local"}
    note.wake_agent = True
    note.wake_handoff = None
    note.wake_review_detail = None
    note.policy_active = True
    note.is_push_adapter = push
    return note


def test_final_completion_wakes_a_non_push_chat():
    note = _notification(push=False, kinds=["completed"])
    note.build_wake_text()
    assert "completed" in note.wake_kinds
    assert note.session_key == "local-session"


def test_final_completion_still_stays_passive_on_a_push_chat():
    note = _notification(push=True, kinds=["completed"])
    note.build_wake_text()
    assert "completed" not in note.wake_kinds


def test_service_events_never_wake_a_non_push_chat():
    note = _notification(push=False, kinds=["crashed", "timed_out"])
    note.build_wake_text()
    assert "completed" not in note.wake_kinds


@pytest.mark.parametrize(
    ("platform", "adapters", "expected"),
    [
        ("local", {"local": _LocalAdapter()}, False),
        ("telegram", {"telegram": _PushAdapter()}, True),
        ("api_server", {"api_server": _LocalAdapter()}, False),
        ("unknown-chat", {}, True),
    ],
)
def test_passive_delivery_is_decided_by_the_adapter(platform, adapters, expected):
    fake = SimpleNamespace(runner=SimpleNamespace(adapters=adapters, _profile_adapters={}))
    assert n._Collector._platform_supports_passive_delivery(fake, platform) is expected
