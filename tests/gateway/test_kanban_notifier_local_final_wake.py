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
from gateway.owner_delivery_policy import CLASS_FINAL_ARTIFACT, CLASS_NEEDS_ATTENTION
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
    if delivery_mode:
        note.sub["delivery_mode"] = delivery_mode
    note.wake_agent = True
    note.wake_handoff = None
    note.wake_review_detail = None
    note.policy_active = True
    note.is_push_adapter = push
    note.delivers_passively = passive
    return note


def test_final_completion_wakes_a_chat_with_no_passive_delivery():
    note = _notification(push=True, passive=False, kinds=["completed"])
    note.build_wake_text()
    assert "completed" in note.wake_kinds
    assert note.session_key == "local-session"


def test_final_completion_wakes_a_non_push_chat():
    note = _notification(push=False, passive=False, kinds=["completed"])
    note.build_wake_text()
    assert "completed" in note.wake_kinds


def test_final_completion_still_stays_passive_on_a_passive_chat():
    note = _notification(push=True, passive=True, kinds=["completed"])
    note.build_wake_text()
    assert "completed" not in note.wake_kinds


def test_service_events_never_wake_a_chat_without_passive_delivery():
    note = _notification(push=True, passive=False, kinds=["crashed", "timed_out", "gave_up"],
                         service=["crashed", "timed_out", "gave_up"])
    note.build_wake_text()
    assert note.wake_kinds == set()


def test_a_decision_still_wakes_a_chat_without_passive_delivery():
    note = _notification(push=True, passive=False, kinds=["blocked"])
    note.build_wake_text()
    assert "blocked" in note.wake_kinds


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
