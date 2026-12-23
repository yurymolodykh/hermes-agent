"""D4/D5 synthetic routing probes for owner-only operational signals and mirror fallback."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway.owner_delivery_policy import classify_kanban_event
from gateway import kanban_owner_mirror as mirror
from gateway.kanban_watchers_notifier import _Collector


@pytest.mark.parametrize("kind", ["crashed", "timed_out"])
def test_operational_signals_are_owner_class_only(kind):
    # Card t_d854b5e4: terminal failures are an owner-visible "не выполнено" outcome now.
    category, reason = classify_kanban_event(kind=kind, payload={})
    assert category == "failed"
    assert reason == f"failed:{kind}"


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


def test_mirror_uses_owner_route_only(tmp_path, monkeypatch):
    import asyncio
    from gateway.platforms.base import SendResult
    from tests.gateway.test_kanban_owner_mirror import NoAttachAdapter, _Runner, _Task

    received = []
    class FakeTelegram:
        async def send_document(self, chat_id, file_path, caption=None):
            received.append((chat_id, Path(file_path).read_text(encoding='utf-8')))
            return SendResult(success=True, message_id='fixture')

    artifact = tmp_path / 'report.html'
    artifact.write_text('owner fixture', encoding='utf-8')
    monkeypatch.setattr(mirror, 'owner_telegram_chat_ids', lambda: ['owner-chat'])
    monkeypatch.setattr(mirror, 'owner_telegram_subscription_chats', lambda **kw: [])
    monkeypatch.setattr(mirror, 'owner_subject', lambda: '')
    monkeypatch.setattr(mirror, '_telegram_adapter', lambda *args: FakeTelegram())
    from gateway.owner_delivery_policy import OwnerDeliveryConfig
    monkeypatch.setattr(mirror, '_owner_delivery_config', lambda: OwnerDeliveryConfig())
    reason = asyncio.run(mirror.mirror_final_artifacts(
        runner=_Runner(), task=_Task(), source_adapter=NoAttachAdapter(),
        source_platform='local', source_chat_id='unavailable-source',
        source_attachment_outcome='unconfirmed:1/1',
        event_payload={'artifacts': [str(artifact)]}, journal=tmp_path/'delivery.log',
        notify_journal=tmp_path/'notify.log', suppression_journal=tmp_path/'suppressed.log'))
    assert reason == 'owner-mirror:delivered:1_artifact(s)'
    assert received == [('owner-chat', 'owner fixture')]
