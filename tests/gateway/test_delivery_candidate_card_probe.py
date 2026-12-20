from types import SimpleNamespace
from unittest.mock import Mock

from gateway import kanban_watchers_notifier as notifier


def test_same_platform_guard_even_without_content_policy(monkeypatch):
    records = []
    monkeypatch.setattr(notifier, "_task_origin_binding", lambda task: ("local", "source"))
    monkeypatch.setattr(notifier, "record_suppressed", lambda **kw: records.append(kw))
    collector = SimpleNamespace(kb=SimpleNamespace(get_task=lambda conn, tid: object()), owner_policy=SimpleNamespace(covers=lambda platform: False))
    event = SimpleNamespace(kind="completed", id=1)
    sub = {"task_id": "fixture", "chat_id": "other"}
    result = notifier._Collector._apply_owner_policy(collector, None, sub, "local", [event])
    assert result == ([], {})
    assert records and records[0]["reason"].startswith("foreign")
    sub["chat_id"] = "source"
    assert notifier._Collector._apply_owner_policy(collector, None, sub, "local", [event])[0] == [event]
    print("UNCOVERED: foreign blocked, origin accepted; cross-platform remains unresolved")
