"""Regression for t_60befa4c (defect B of the state.db lock diagnosis, t_403f22fa).

The worker's owner handshake (``WorkerRPC._connection``) used to be ONE 5 s connect that raised
immediately on timeout; the only retry lived on the *next* persistence call, with the same 5 s and
no backoff. A gateway whose event loop stalled past 5 s (measured 01.12: ``ws write slow (loop
stalled >10.0s)``; six consecutive refusals in 36 s in profile 03's ``persist-failures.log``) then
failed every persist inside that stall identically, and the turn died with
``session_persist_failed``.

Everything here talks to a REAL loopback socket. The behaviour under test is which exception a
stalled/refusing owner produces and how the ladder classifies it, so a mocked ``connect`` would
encode the very assumption a wrong classification rests on. Only ``_HANDSHAKE_OPEN_TIMEOUT_S`` and
the backoff delays are shrunk so the ladder's shape is observable in a test's time budget.
"""
import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from tests.waiting import wait_until


class _Owner:
    """Loopback TCP endpoint that can stall a dial, drop it, refuse it, or serve a real upgrade.

    ``script`` is consumed one entry per TCP dial: ``'stall'`` accepts the upgrade request and
    says nothing; ``'drop'`` accepts then closes (EOF mid-handshake, the stalled-owner symptom);
    ``'refuse'`` answers HTTP 503; ``'bad'`` answers non-HTTP garbage; ``'real'`` proxies the
    connection to a genuine ``websockets`` server that answers a call.
    """

    def __init__(self):
        self.script = []
        self.dials = 0
        self.requests = []
        self.closed = threading.Event()
        self._lock = threading.Lock()
        from websockets.sync.server import serve

        def handler(ws):
            ws.close_timeout = 1
            for raw in ws:
                request = json.loads(raw)
                self.requests.append(request['method'])
                ws.send(json.dumps({'jsonrpc': '2.0', 'id': request['id'],
                                    'result': {'n': len(self.requests)}}))

        self.ws_server = serve(handler, '127.0.0.1', 0, subprotocols=['hermes-gateway-v1'])
        self.ws_port = self.ws_server.socket.getsockname()[1]
        threading.Thread(target=self.ws_server.serve_forever, daemon=True).start()
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def next_action(self):
        with self._lock:
            self.dials += 1
            index = self.dials
        if index <= len(self.script):
            return self.script[index - 1]
        return 'real'

    def _accept_loop(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve_dial, args=(conn,), daemon=True).start()

    def _serve_dial(self, conn):
        action = self.next_action()
        try:
            conn.settimeout(30)
            if action == 'drop':
                return  # accept then close: EOF mid-handshake (the stalled-owner symptom)
            if action == 'refuse':
                conn.recv(16384)  # read the upgrade first: closing with unread data RSTs the answer away
                conn.sendall(b'HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n')
                conn.shutdown(socket.SHUT_WR)  # half-close: the answer reaches the client before EOF
                self._hold_until_peer_closes(conn)
                return
            if action == 'bad':
                conn.recv(16384)
                conn.sendall(b'NOT-HTTP-AT-ALL\r\n\r\n')
                conn.shutdown(socket.SHUT_WR)
                self._hold_until_peer_closes(conn)
                return
            if action == 'stall':
                # Read the upgrade, answer nothing: a stalled owner loop. Held until the client
                # gives up (past the shrunk per-dial timeout) or the test ends.
                conn.recv(16384)
                self.closed.wait(3)
                return
            # 'real': forward the WHOLE byte stream, upgrade request included, to the genuine server.
            upstream = socket.create_connection(('127.0.0.1', self.ws_port))
            for src, dst in ((conn, upstream), (upstream, conn)):
                threading.Thread(target=self._pump, args=(src, dst), daemon=True).start()
        except OSError:
            pass

    @staticmethod
    def _hold_until_peer_closes(conn):
        """After a half-close, keep the socket open until the client reads and closes it.

        Closing outright makes the kernel RST a connection with unread inbound data, discarding
        the answer the client is about to read — the test would then see a timeout instead of the
        protocol refusal it means to exercise.
        """
        try:
            conn.settimeout(5)
            while conn.recv(4096):
                pass
        except OSError:
            pass

    @staticmethod
    def _pump(src, dst):
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for sock in (src, dst):
                with __import__('contextlib').suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

    def close(self):
        self.closed.set()
        with __import__('contextlib').suppress(OSError):
            self.listener.close()
        self.ws_server.shutdown()


@pytest.fixture
def owner():
    endpoint = _Owner()
    try:
        yield endpoint
    finally:
        endpoint.close()


@pytest.fixture
def make_rpc(owner, tmp_path, monkeypatch):
    """Build a WorkerRPC over the real loopback owner, with discovery stubbed and the ladder shrunk."""
    from agent import runtime_session_store as store
    from hermes_cli import gateway_client, gateway_runtime, gateway_runtime_discovery

    target = SimpleNamespace(api_origin=f'http://127.0.0.1:{owner.port}', control_home=None,
                             profile_id='p', instance_id='i')
    monkeypatch.setattr(gateway_runtime, 'discover_gateway_endpoint',
                        lambda home, timeout: SimpleNamespace(state='ready', endpoint=target))
    monkeypatch.setattr(gateway_runtime, 'control_home_for', lambda home, endpoint: home)
    monkeypatch.setattr(gateway_runtime_discovery, 'query_identify', lambda home, timeout: {'pid': -1})
    monkeypatch.setattr(gateway_client, '_session_ticket', lambda *a, **k: 'ticket')
    # Shrink one dial so four attempts fit a test; the production 5 s value is asserted separately.
    monkeypatch.setattr(store.WorkerRPC, '_HANDSHAKE_OPEN_TIMEOUT_S', 0.4)
    monkeypatch.setattr(store.WorkerRPC, '_HANDSHAKE_DELAYS_S', (0.02, 0.04, 0.06))
    monkeypatch.setattr(store.WorkerRPC, 'handshake_budget_s', classmethod(lambda cls: 8.0))

    def build():
        return store.WorkerRPC(tmp_path)

    return build, store


def test_one_stalled_dial_then_a_real_upgrade_succeeds(owner, make_rpc, caplog):
    """The defect itself: a single 5 s timeout used to be the whole budget. Now it retries."""
    build, _store = make_rpc
    owner.script = ['stall']  # first dial says nothing past one open_timeout, the rest answer
    rpc = build()
    with caplog.at_level('WARNING', logger='agent.runtime_session_store'):
        assert rpc('worker.persist') == {'n': 1}
    assert owner.dials == 2, 'the stalled dial must have been retried once'
    assert any('handshake succeeded on attempt 2' in r.message for r in caplog.records), \
        [r.message for r in caplog.records]


def test_every_dial_stalls_so_the_call_fails_with_the_attempt_count_and_budget(owner, make_rpc):
    """Server dead for the whole window: refuse with the attempt count, total <= the budget."""
    build, _store = make_rpc
    owner.script = ['stall'] * 10  # every dial stalls
    rpc = build()
    started = time.monotonic()
    with pytest.raises(TimeoutError) as caught:
        rpc('worker.persist')
    elapsed = time.monotonic() - started
    message = str(caught.value)
    # 4 attempts by default (1 first try + 3 backoff delays).
    assert 'handshake timeout after 4 attempt(s)' in message, message
    assert 'timed out while waiting for handshake response' in message
    # 4 dials x 0.4 s + three short backoffs, all inside the 8 s budget.
    assert owner.dials == 4, owner.dials
    assert elapsed <= 8.0, elapsed


def test_a_protocol_refusal_is_not_retried(owner, make_rpc):
    """Valid TCP, wrong answer (HTTP 503): the owner answered — retrying multiplies the refusal."""
    build, _store = make_rpc
    owner.script = ['refuse'] * 10
    rpc = build()
    with pytest.raises(Exception) as caught:  # websockets.InvalidStatus
        rpc('worker.persist')
    assert 'InvalidStatus' in type(caught.value).__name__
    assert owner.dials == 1, f'the refusal must surface from the first attempt, dialed {owner.dials}'


def test_a_garbled_upgrade_answer_is_not_retried(owner, make_rpc):
    """Non-HTTP bytes are a protocol failure, not a stall: one attempt only."""
    build, _store = make_rpc
    owner.script = ['bad'] * 10
    rpc = build()
    with pytest.raises(Exception) as caught:
        rpc('worker.persist')
    assert 'InvalidMessage' in type(caught.value).__name__
    assert owner.dials == 1, f'dialed {owner.dials}'


def test_a_peer_that_drops_mid_handshake_is_retried(owner, make_rpc):
    """Accepts TCP then closes: websockets reports InvalidMessage caused by EOFError — transient."""
    build, _store = make_rpc
    owner.script = ['drop']  # first dial drops, the rest answer
    rpc = build()
    assert rpc('worker.persist') == {'n': 1}
    assert owner.dials == 2, owner.dials


def test_the_budget_truncates_the_ladder_with_production_dial_times(owner, make_rpc, monkeypatch):
    """Production shape: 5 s dials and an 8 s budget admit two attempts, not four.

    The ladder is bounded by WALL-CLOCK, not by attempt count, so a stalled owner can never hold
    a worker for 4 x 5 s. The reported count is the number actually attempted.
    """
    build, store = make_rpc
    monkeypatch.setattr(store.WorkerRPC, '_HANDSHAKE_OPEN_TIMEOUT_S', 1.2)
    monkeypatch.setattr(store.WorkerRPC, 'handshake_budget_s', classmethod(lambda cls: 2.5))
    owner.script = ['stall'] * 10
    rpc = build()
    started = time.monotonic()
    with pytest.raises(TimeoutError) as caught:
        rpc('worker.persist')
    elapsed = time.monotonic() - started
    assert elapsed <= 2.5 + 1.2, elapsed  # budget plus the one dial that was already in flight
    assert owner.dials < 4, f'the budget must stop the ladder early, dialed {owner.dials}'
    assert f'after {owner.dials} attempt(s)' in str(caught.value), str(caught.value)


def test_the_production_single_dial_timeout_is_still_five_seconds():
    """Requirement 5: one dial's own timeout stays 5 s — retries add attempts, not length.

    Deliberately takes no ``make_rpc`` fixture: that fixture shrinks the class attribute, and
    monkeypatch restores it only at teardown, so reading it here sees the production default.
    """
    from agent.runtime_session_store import WorkerRPC
    assert WorkerRPC._HANDSHAKE_OPEN_TIMEOUT_S == 5.0


def test_a_connection_refused_endpoint_is_transient_and_reported_with_the_count(owner, make_rpc, monkeypatch):
    """Nothing listening (ECONNREFUSED) is a transient dial failure: retried, then reported."""
    build, _store = make_rpc
    from hermes_cli import gateway_runtime

    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    dead_port = probe.getsockname()[1]
    probe.close()
    dead = SimpleNamespace(api_origin=f'http://127.0.0.1:{dead_port}/api/ws', control_home=None,
                           profile_id='p', instance_id='i')
    # 'draining' keeps the endpoint without a live re-discovery, so every dial hits the dead port.
    monkeypatch.setattr(gateway_runtime, 'discover_gateway_endpoint',
                        lambda home, timeout: SimpleNamespace(state='draining', endpoint=None))
    monkeypatch.setattr('hermes_cli.gateway_client.gateway_ws_target',
                        lambda endpoint, ticket: (f'ws://127.0.0.1:{dead_port}/api/ws', ['hermes-gateway-v1']))
    rpc = build()
    rpc.endpoint = dead
    with pytest.raises(TimeoutError) as caught:
        rpc('worker.persist')
    assert 'handshake timeout after 4 attempt(s)' in str(caught.value), str(caught.value)
