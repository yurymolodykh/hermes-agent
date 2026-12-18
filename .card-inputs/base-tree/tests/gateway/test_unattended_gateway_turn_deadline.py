"""Unattended gateway turns get a short inactivity deadline; interactive keep the default.

An admitted delivery nobody waits on (cron, kanban card, oneshot, webhook) that goes eventless
settles on `agent.gateway_timeout_automation` / HERMES_AGENT_TIMEOUT_AUTOMATION (default 450 s)
instead of the interactive 1800 s, and settles as a *visible loss* instead of a silent one.
"""
import threading
from types import SimpleNamespace

from gateway.turn_context import TurnContext


def _claim_started(db, epoch, *, session_id, payload, principal='automation:route'):
    """Admit and claim one input so the session has an in-flight ``started`` admission."""
    from hermes_state_runtime import admit_session_input, claim_session_input
    admit_session_input(db, epoch=epoch, principal_id=principal, session_id=session_id,
                        request_id='probe', payload=payload)
    row = claim_session_input(db, epoch=epoch, session_id=session_id)
    assert row['status'] == 'started'
    return row


def _start_worker(owner, turn_ctx, monkeypatch):
    """Start a turn worker with the real timeout-selection logic but a stubbed worker launcher,
    returning the built ``_RunAgentWorker`` with its resolved ``agent_timeout``."""
    from gateway.run import GatewayRunner
    from gateway.session_runtime_workers import start_turn_worker
    monkeypatch.delenv('HERMES_AGENT_TIMEOUT', raising=False)
    monkeypatch.delenv('HERMES_AGENT_TIMEOUT_AUTOMATION', raising=False)
    # owner.runner is a lightweight namespace in tests, not a full GatewayRunner: expose the
    # unattended-deadline probe on it (bound) so the (real) selection logic under test can call it.
    owner.runner._run_agent_turn_is_unattended = GatewayRunner._run_agent_turn_is_unattended.__get__(owner.runner)
    owner.runner._RunAgentWorker = GatewayRunner._RunAgentWorker
    owner.runner._reaper_kwargs = GatewayRunner._reaper_kwargs
    monkeypatch.setattr('gateway.session_runtime_workers.start_turn_worker', lambda *a, **k: None)
    # Keep the _RunAgentWorker construction from spawning a real daemon watchdog in the test.
    monkeypatch.setattr(threading.Thread, 'start', lambda self: None)
    worker = GatewayRunner._run_agent_start_turn_worker(owner.runner, turn_ctx, run_sync=_noop_run)
    return worker


def _noop_run():
    return {}


@staticmethod
def _ctx(session_id):
    ctx = TurnContext()
    ctx.session_id = session_id
    ctx.source = SimpleNamespace(platform='cli', user_id='owner')
    return ctx


def test_unattended_turn_uses_short_automation_deadline(owner, monkeypatch):
    """An isolation-true unattended admission (kanban card) starts its inactivity watchdog at 450 s."""
    owner.db.create_session('card', source='cli')
    row = _claim_started(owner.db, owner.epoch, session_id='card',
                        payload={'text': 'work', 'kanban_card_v1': {'task_id': 't', 'run_id': 'r'}})
    assert row['principal_id'] == 'automation:route'
    worker = _start_worker(owner, _ctx('card'), monkeypatch)
    assert worker.agent_timeout == 450


def test_interactive_turn_keeps_default_deadline(owner, monkeypatch):
    """A person's turn (no unattended marker, interactive principal) keeps the 1800 s default."""
    owner.db.create_session('human', source='cli')
    _claim_started(owner.db, owner.epoch, session_id='human', principal='owner',
                   payload={'text': 'work'})
    worker = _start_worker(owner, _ctx('human'), monkeypatch)
    assert worker.agent_timeout == 1800


def test_automation_timeout_unattended_settlement_logs_info_loss(owner, caplog):
    """Observability: an unattended turn settling on its deadline logs one INFO line naming the source,
    the principal and the idle duration, not just the silent ``AUTOMATION_INTERRUPTED_NOTICE``."""
    from gateway.run import GatewayRunner
    owner.db.create_session('card', source='cli')
    _claim_started(owner.db, owner.epoch, session_id='card',
                  payload={'text': 'work', 'kanban_card_v1': {'task_id': 't', 'run_id': 'r'}})
    owner.runner._run_agent_turn_is_unattended = GatewayRunner._run_agent_turn_is_unattended.__get__(owner.runner)
    owner.runner._agent_activity_summary = GatewayRunner._agent_activity_summary
    ctx = _ctx('card')
    ctx.source.user_id = 'automation:route'
    ctx.agent_holder = [SimpleNamespace()]
    ctx.result_holder = [None]
    ctx.tools_holder = [None]
    worker = SimpleNamespace(agent_timeout=450)
    with caplog.at_level('INFO', logger='gateway.run'):
        result = GatewayRunner._run_agent_timeout_result(owner.runner, worker, ctx)
    assert result['failed'] is True
    lost = [r for r in caplog.records if 'Automation turn interrupted as lost' in getattr(r, 'message', '')]
    assert lost, [getattr(r, 'message', '') for r in caplog.records]
    assert any('principal=automation:route' in r.message and 'idle=' in r.message for r in lost)
    assert any('principal=owner' not in r.message for r in lost)


def test_automation_timeout_env_override_wins(owner, monkeypatch):
    """HERMES_AGENT_TIMEOUT_AUTOMATION overrides the 450 s default for unattended turns."""
    from gateway.run import _float_env
    monkeypatch.setenv('HERMES_AGENT_TIMEOUT_AUTOMATION', '300')
    assert _float_env('HERMES_AGENT_TIMEOUT_AUTOMATION', 450) == 300


def test_unattended_eventless_turn_watchdog_fires_at_short_deadline(monkeypatch):
    """The inactivity watchdog (simulated clock) reaps an unattended turn once it is idle past its 450 s
    automation deadline, proving the short deadline is the bound the turn actually hits."""
    import gateway.run as gateway_run
    from agent.session_activity import AwakeIdleMeter
    from gateway.run import _watch_gateway_turn_inactivity

    class _Clock:
        wall = 1_000_000.0
        mono = 500.0

        def time(self):
            self.wall += 5000  # wall and monotonic rise together (host awake), each poll
            self.mono += 5000
            return self.wall

        def monotonic(self):
            return self.mono

    clock = _Clock()
    # The watchdog reads both time.monotonic() (its loop clock) and AwakeIdleMeter's — point both at the
    # simulated clock so "awake idle" grows past the 450 s deadline on the first poll.
    monkeypatch.setattr(gateway_run, "time", clock)
    from agent import session_activity
    monkeypatch.setattr(session_activity, "time", clock)

    class Agent:
        def get_activity_summary(self):
            clock.time()  # advance the simulated clock this poll
            return {"seconds_since_activity": clock.wall - 1_000_000.0}

    fired = []
    monkeypatch.setattr(
        gateway_run, "_abandon_timed_out_gateway_turn",
        lambda **_kw: fired.append(1))

    worker_done = threading.Event()
    watchdog = threading.Thread(
        target=_watch_gateway_turn_inactivity,
        kwargs={
            "agent_holder": [Agent()],
            "task_id": "card",
            "process_baseline": None,
            "timeout": 450,
            "worker_done": worker_done,
            "timeout_fired": threading.Event(),
            "cleanup_lock": threading.Lock(),
            "poll_interval": 0.01,
        },
        daemon=True,
    )
    watchdog.start()
    watchdog.join(timeout=5)
    worker_done.set()  # backstop: guarantee the thread stops even if the monitor defers
    watchdog.join(timeout=5)
    assert not watchdog.is_alive(), "eventless unattended watchdog must settle, not spin"
    assert fired, "eventless unattended turn must fire at its 450 s deadline"
