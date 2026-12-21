from types import SimpleNamespace

import hermes_acl_bindings as bindings
from gateway.kanban_author_duplicate import author_telegram_addresses


def test_creator_requires_explicit_person_binding(monkeypatch):
    registry = bindings.Bindings(persons={
        'person/alice': bindings.PersonRecord(slug='person/alice', display_name='Alice', subjects=('tg:101',)),
        'person/bob': bindings.PersonRecord(slug='person/bob', display_name='Bob', subjects=('tg:202',)),
    })
    monkeypatch.setattr(bindings, 'load_cached', lambda: registry)
    task = SimpleNamespace(created_by='person/alice', origin_platform='local', origin_chat_id='desktop')
    assert author_telegram_addresses(task, [{'delivery_metadata': {'customer_subject': 'person/bob'}}]) == ['101']
    task.created_by = 'tg:999'
    task.origin_platform, task.origin_chat_id = 'telegram', '999'
    assert author_telegram_addresses(task, [{'delivery_metadata': {'customer_subject': 'person/bob'}}]) == []
    task.created_by = ''
    assert author_telegram_addresses(task, []) == []
    print('BINDING: creator 101 accepted; unregistered origin and inherited bob denied')
    print('IMPORT:', bindings.__file__)


def test_cross_platform_subscription_requires_binding(monkeypatch):
    from gateway import kanban_watchers_notifier as notifier
    registry = bindings.Bindings(persons={
        'person/alice': bindings.PersonRecord(slug='person/alice', display_name='Alice', subjects=('tg:101',)),
    })
    monkeypatch.setattr(bindings, 'load_cached', lambda: registry)
    records = []
    monkeypatch.setattr(notifier, 'record_suppressed', lambda **kw: records.append(kw))
    task = SimpleNamespace(created_by='person/alice', origin_platform='local', origin_chat_id='desk')
    collector = SimpleNamespace(kb=SimpleNamespace(get_task=lambda conn, tid: task),
                                owner_policy=SimpleNamespace(covers=lambda platform: False))
    event = SimpleNamespace(kind='completed', id=1)
    sub = {'task_id': 'fixture', 'chat_id': '101'}
    assert notifier._Collector._apply_owner_policy(collector, None, sub, 'telegram', [event])[0] == [event]
    sub['chat_id'] = '202'
    assert notifier._Collector._apply_owner_policy(collector, None, sub, 'telegram', [event]) == ([], {})
    assert records[-1]['reason'] == 'адресат не определён'
    task.created_by = 'legacy'
    sub['chat_id'] = '101'
    assert notifier._Collector._apply_owner_policy(collector, None, sub, 'telegram', [event]) == ([], {})
    print('CROSS PLATFORM: bound accepted; foreign and historical denied')
    print('IMPORT:', notifier.__file__)
