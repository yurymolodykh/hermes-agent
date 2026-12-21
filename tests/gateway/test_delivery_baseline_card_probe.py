from pathlib import Path
import asyncio
from gateway import kanban_owner_mirror as mirror
from gateway.owner_delivery_policy import OwnerDeliveryConfig, foreign_recipient
from gateway.platforms.base import BasePlatformAdapter, SendResult
from tests.gateway.test_owner_delivery_policy import run_tick, _completed_task, _policy, RecordingAdapter, _foreign_origin
from tests.gateway.test_kanban_owner_mirror import NoAttachAdapter, _Runner, _Task


def test_origin_and_foreign_and_unknown(run_tick, caplog):
    from hermes_cli import kanban_db_connect as kbc
    tid = _completed_task(summary='fixture-result', platform='telegram')
    conn = kbc.connect()
    try:
        conn.execute("UPDATE tasks SET origin_platform = NULL, origin_chat_id = NULL WHERE id = ?", (tid,))
        conn.commit()
    finally:
        conn.close()
    adapter = RecordingAdapter()
    run_tick(adapter, _policy())
    assert not [record for record in caplog.records if record.exc_info]
    assert not adapter.sent
    assert any(row['reason'] == 'no-origin-chat' for row in run_tick.rows())
    print('ORIGIN: no explicit binding; recipient unknown; delivery blocked')
    assert foreign_recipient(origin_platform='telegram', origin_chat_id='chat-1', target_platform='telegram', target_chat_id='chat-2')
    print('FOREIGN: same-platform chat-2 rejected by foreign_recipient')
    assert not foreign_recipient(origin_platform='local', origin_chat_id='desk-1', target_platform='telegram', target_chat_id='chat-2')
    print('CROSS-PLATFORM: not rejected; identity=unknown (not proven same person)')


def test_owner_mirror_file_opened_by_fake_recipient(tmp_path, monkeypatch):
    class FakeTelegram:
        def __init__(self): self.received = []
        async def send_document(self, chat_id, file_path, caption=None):
            self.received.append((chat_id, Path(file_path).read_text()))
            return SendResult(success=True, message_id='fixture')
    telegram = FakeTelegram()
    artifact = tmp_path / 'report.html'
    artifact.write_text('<html>fixture</html>')
    monkeypatch.setattr(mirror, 'owner_telegram_chat_ids', lambda: ['owner-fixture'])
    monkeypatch.setattr(mirror, 'owner_telegram_subscription_chats', lambda **kw: [])
    monkeypatch.setattr(mirror, 'owner_subject', lambda: '')
    monkeypatch.setattr(mirror, '_telegram_adapter', lambda *args: telegram)
    monkeypatch.setattr(mirror, '_owner_delivery_config', lambda: OwnerDeliveryConfig())
    monkeypatch.setattr(BasePlatformAdapter, 'filter_local_delivery_paths', staticmethod(lambda paths, **kw: paths))
    reason = asyncio.run(mirror.mirror_final_artifacts(runner=_Runner(), task=_Task(), source_adapter=NoAttachAdapter(), source_platform='local', source_chat_id='desk-fixture', event_payload={'artifacts': [str(artifact)]}, journal=tmp_path/'delivery.log', notify_journal=tmp_path/'notify.log', suppression_journal=tmp_path/'suppressed.log'))
    assert telegram.received == [('owner-fixture', '<html>fixture</html>')]
    print('OWNER:', reason, 'fixture file opened and content read by fake adapter; person/channel identity=unknown')
