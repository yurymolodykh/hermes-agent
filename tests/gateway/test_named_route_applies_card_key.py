"""A named endpoint (``providers.<name>``) resolves inside ``route_runtime``, not through
``resolve_runtime_provider``, so the per-card key pool chokepoint has to be applied there too.

Live defect this pins (t_afdf38ac, 21.11.2026): ``providers.letovo`` is a named entry, so every
managed worker of a card took the early return and kept the launch credential — the background
key #1 — while the pool state showed the card's own reserved key. Ten cards ran on one account.
"""
import json

import pytest


BASE_URL = 'https://llm.example.invalid/openai'


class _Policy:
    def __init__(self, base_url=BASE_URL):
        self.request_json = json.dumps({'base_url': base_url})


FROZEN = {'model': {'provider': 'letovo', 'default': 'flash-model', 'base_url': BASE_URL,
                    'api_mode': 'openai'}}
NAMED_RUNTIME = {'provider': 'letovo', 'api_key': 'launch-background-key', 'base_url': BASE_URL,
                 'api_mode': 'chat_completions', 'source': 'custom_provider:letovo'}


def _patch_named(monkeypatch):
    from gateway import session_worker_construct as swc
    monkeypatch.setattr(
        'hermes_cli.runtime_provider_custom._resolve_named_custom_runtime',
        lambda **kwargs: dict(NAMED_RUNTIME))


def test_named_endpoint_takes_the_card_key(monkeypatch):
    from agent import kanban_key_pool
    from gateway.session_worker_construct import route_runtime

    _patch_named(monkeypatch)
    seen = {}

    def fake_apply(runtime):
        seen['runtime'] = dict(runtime)
        return {**runtime, 'api_key': 'reserved-card-key',
                'key_pool': {'key_id': 4, 'label': 'account-04', 'role': 'card'}}

    monkeypatch.setattr(kanban_key_pool, 'apply_card_key', fake_apply)
    runtime, fallback = route_runtime(_Policy(), FROZEN, 'flash-model', 'launch-background-key')

    assert fallback is None
    # The pool hook saw the named entry's own runtime (endpoint and source intact)...
    assert seen['runtime']['base_url'] == BASE_URL
    assert seen['runtime']['source'] == 'custom_provider:letovo'
    # ...and its answer is what the worker wires.
    assert runtime['api_key'] == 'reserved-card-key'
    assert runtime['key_pool']['key_id'] == 4
    assert runtime['base_url'] == BASE_URL
    assert runtime['api_mode'] == 'chat_completions'


def test_named_endpoint_card_without_a_slot_fails_closed(monkeypatch):
    from agent import kanban_key_pool
    from gateway.session_worker_construct import route_runtime

    _patch_named(monkeypatch)

    def refuse(runtime):
        raise kanban_key_pool.KeyPoolError('no free card key slot')

    monkeypatch.setattr(kanban_key_pool, 'apply_card_key', refuse)
    with pytest.raises(kanban_key_pool.KeyPoolError):
        route_runtime(_Policy(), FROZEN, 'flash-model', None)


def test_named_endpoint_on_another_host_keeps_its_own_credential(monkeypatch):
    """The pool owns ONE endpoint: a named entry elsewhere comes back with its own credential."""
    from agent import kanban_key_pool
    from gateway.session_worker_construct import route_runtime

    other = {'provider': 'deepseek-kb', 'api_key': 'kb-own-key',
             'base_url': 'https://kb.example.invalid/v1', 'api_mode': 'chat_completions',
             'source': 'custom_provider:deepseek-kb'}
    monkeypatch.setattr('hermes_cli.runtime_provider_custom._resolve_named_custom_runtime',
                        lambda **kwargs: dict(other))
    calls = []
    real = kanban_key_pool.apply_card_key
    monkeypatch.setattr(kanban_key_pool, 'apply_card_key',
                        lambda runtime: (calls.append(runtime), real(runtime))[1])
    frozen = {**FROZEN, 'model': {**FROZEN['model'], 'provider': 'deepseek-kb',
                                  'base_url': 'https://kb.example.invalid/v1'}}
    runtime, fallback = route_runtime(_Policy('https://kb.example.invalid/v1'), frozen,
                                      'flash-model', None)

    assert fallback is None
    assert len(calls) == 1              # the hook runs on this path...
    assert runtime['api_key'] == 'kb-own-key'   # ...and the endpoint guard leaves it alone


def _worker_policy(base_url=BASE_URL, frozen=FROZEN):
    class Policy(_Policy):
        def effective(self):
            return frozen, 'flash-model'
    return Policy(base_url)


def test_worker_route_keeps_the_pooled_key_over_the_launch_key(monkeypatch):
    """The reserved key is what the request must carry: the launch credential bound to the route
    (the background key) may not overwrite the pool's verdict."""
    from agent import kanban_key_pool
    from gateway.session_worker_construct import worker_route

    _patch_named(monkeypatch)
    monkeypatch.setattr(kanban_key_pool, 'apply_card_key',
                        lambda runtime: {**runtime, 'api_key': 'reserved-card-key',
                                         'key_pool': {'key_id': 4, 'label': 'account-04',
                                                      'role': 'card'}})

    for launch in (None, 'launch-background-key'):
        overrides = worker_route(_worker_policy(), {'api_key': launch})
        assert overrides['api_key'] == 'reserved-card-key', launch
        assert overrides['base_url'] == BASE_URL


def test_worker_route_without_a_pool_audit_still_sends_the_launch_key(monkeypatch):
    """No pool audit means no pool verdict (pool off, or another endpoint): unchanged behaviour."""
    from agent import kanban_key_pool
    from gateway.session_worker_construct import worker_route

    _patch_named(monkeypatch)

    def untouched(runtime):
        return runtime

    monkeypatch.setattr(kanban_key_pool, 'apply_card_key', untouched)
    overrides = worker_route(_worker_policy(), {'api_key': 'launch-background-key'})
    assert overrides['api_key'] == 'launch-background-key'


def test_named_endpoint_plumbing_failure_keeps_the_unpooled_runtime(monkeypatch, caplog):
    from agent import kanban_key_pool
    from gateway.session_worker_construct import route_runtime

    _patch_named(monkeypatch)

    def broken(runtime):
        raise OSError('state file unreadable')

    monkeypatch.setattr(kanban_key_pool, 'apply_card_key', broken)
    runtime, fallback = route_runtime(_Policy(), FROZEN, 'flash-model', 'launch-background-key')

    assert fallback is None
    assert runtime['api_key'] == 'launch-background-key'
    assert any('per-card key to a named endpoint' in r.message % r.args if r.args else
               'per-card key to a named endpoint' in r.message for r in caplog.records)


# --- provider extra_body must reach the worker (t_fc227530) -------------------------
# Live defect: providers.deepseek-kb.extra_body.chat_template_kwargs is the ONLY way the
# KB endpoint enables thinking (top-level reasoning_effort is ignored there). The named
# runtime carries it in request_overrides; worker_route dropped the key, so every kanban
# worker on deepseek-kb shipped reasoning_tokens=0 while the interactive path (same entry
# resolved as provider=custom, request_overrides forwarded) shipped 64+.

KB_EXTRA_BODY = {'chat_template_kwargs': {'thinking': True, 'enable_thinking': True,
                                          'reasoning_effort': 'medium'}}


def _patch_named_with_extra_body(monkeypatch):
    named = {**NAMED_RUNTIME, 'request_overrides': {'extra_body': dict(KB_EXTRA_BODY)}}
    monkeypatch.setattr('hermes_cli.runtime_provider_custom._resolve_named_custom_runtime',
                        lambda **kwargs: dict(named))
    from agent import kanban_key_pool
    monkeypatch.setattr(kanban_key_pool, 'apply_card_key', lambda runtime: runtime)


def test_worker_route_forwards_the_named_provider_extra_body(monkeypatch):
    from gateway.session_worker_construct import worker_route

    _patch_named_with_extra_body(monkeypatch)
    overrides = worker_route(_worker_policy(), {'api_key': 'launch-background-key'})
    assert overrides['request_overrides'] == {'extra_body': KB_EXTRA_BODY}


def test_worker_route_merges_fast_tier_over_the_provider_extra_body(monkeypatch):
    """A static fast tier already on the kwargs survives the provider's overrides, merged in
    the same direction as the in-process turn (_resolve_turn_agent_config): fast wins."""
    from gateway.session_worker_construct import worker_route

    _patch_named_with_extra_body(monkeypatch)
    overrides = worker_route(_worker_policy(), {'api_key': 'k',
                                                'request_overrides': {'service_tier': 'priority'}})
    assert overrides['request_overrides'] == {'extra_body': KB_EXTRA_BODY,
                                              'service_tier': 'priority'}


def test_worker_route_without_provider_overrides_keeps_the_fast_tier(monkeypatch):
    """No provider extra_body: the key is not returned, so the kwargs' fast-tier value
    (routing_agent_kwargs) passes through the spread untouched."""
    from agent import kanban_key_pool
    from gateway.session_worker_construct import worker_route

    _patch_named(monkeypatch)  # NAMED_RUNTIME carries no request_overrides
    monkeypatch.setattr(kanban_key_pool, 'apply_card_key', lambda runtime: runtime)
    overrides = worker_route(_worker_policy(), {'api_key': 'k',
                                                'request_overrides': {'service_tier': 'priority'}})
    assert 'request_overrides' not in overrides
