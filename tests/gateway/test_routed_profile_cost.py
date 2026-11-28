"""A routed ``profile`` param naming no served profile must not cost a filesystem walk.

``params.profile`` is client input on the WS path, so ``_sibling_for`` is a bound on how much work a
client can make the gateway do per frame. A well-formed name with no directory used to walk the whole
served fleet calling ``profile_matches_home`` per sibling: 102 ``realpath`` calls and 6-15 ms per frame
on a 50-profile host. The registry records the name each slot is served under, so a name nothing here
serves is answered from that record: no resolve, no per-frame root lookup.
"""
import asyncio
import inspect
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway.session_authorities import SessionAuthorities
from gateway.session_controls import AuthorityConnection
from hermes_state_runtime import RuntimeStoreError

FLEET = 40
HOST_IDENTITY = {'user_id': 'u1', 'profile_scope': 'host'}
BOUND_IDENTITY = {'user_id': 'u1'}


def _fleet(tmp_path, monkeypatch, fleet=FLEET):
    """``HERMES_HOME`` at *tmp_path*, a registry serving *fleet* profiles, and its runner."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    names = [f'p{i:03d}' for i in range(fleet)]
    for name in names:
        (tmp_path / 'profiles' / name).mkdir(parents=True)
    registry = SessionAuthorities(tmp_path, multiplexed=True)
    launch = SimpleNamespace(profile_id=str(tmp_path), instance_id='inst-launch', events={},
                             runner=None, name=None)
    registry.add(tmp_path, launch, name=None)
    siblings = []
    for name in names:
        home = tmp_path / 'profiles' / name
        authority = SimpleNamespace(profile_id=str(home), instance_id=f'inst-{name}', events={},
                                    runner=None, name=name)
        registry.add(home, authority, name=name)
        siblings.append(authority)
    runner = SimpleNamespace(session_authorities=registry)
    launch.runner = runner
    for authority in siblings:
        authority.runner = runner
    return launch, names, registry


def _connection(authority, identity=HOST_IDENTITY):
    return AuthorityConnection(authority, object(), dict(identity))


@pytest.fixture()
def routed(tmp_path, monkeypatch):
    """A host-scoped connection in front of a registry serving ``FLEET`` profiles."""
    launch, names, registry = _fleet(tmp_path, monkeypatch)
    # A booted gateway has long since resolved its root; warm the memo so the counter below measures
    # frame cost, not the one-time root resolution the process pays at startup.
    import hermes_constants as hc
    getattr(hc, 'get_default_hermes_root_str', hc.get_default_hermes_root)()
    return _connection(launch), names, registry


def _count_resolves(monkeypatch):
    """Patch both spellings of the syscall the hot path used to make.

    The repo's own ``tests/home_io_guard.py`` realpaths every filesystem check made from a test, so a
    resolve recorded from *its* frames is harness overhead, not gateway cost: those are not counted.
    """
    counts = {'n': 0}
    real_path_resolve = Path.resolve
    real_realpath = os.path.realpath

    def _from_guard():
        return any('home_io_guard.py' in frame.filename
                   for frame in inspect.stack()[2:7])

    def resolve(self, *args, **kwargs):
        if not _from_guard():
            counts['n'] += 1
        return real_path_resolve(self, *args, **kwargs)

    def realpath(*args, **kwargs):
        if not _from_guard():
            counts['n'] += 1
        return real_realpath(*args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', resolve)
    monkeypatch.setattr(os.path, 'realpath', realpath)
    return counts


def test_unknown_profile_name_costs_no_resolve(routed, monkeypatch):
    """The measured defect: a valid name with no directory walked the fleet with resolves."""
    connection, _, _ = routed
    counts = _count_resolves(monkeypatch)
    with pytest.raises(RuntimeStoreError) as exc:
        connection._sibling_for('ghost-profile-xyz')
    assert exc.value.reason == 'profile_mismatch'
    assert counts['n'] == 0, 'a name nothing serves must not reach the filesystem walk'
    with pytest.raises(RuntimeStoreError):
        connection._sibling_for('p999')
    assert counts['n'] == 0


def test_invalid_profile_name_is_refused_without_resolve(routed, monkeypatch):
    connection, _, _ = routed
    counts = _count_resolves(monkeypatch)
    for bad in ('../../etc/passwd', '', 'has space', 'up/per', None, 7):
        with pytest.raises(RuntimeStoreError) as exc:
            connection._sibling_for(bad)
        assert exc.value.reason == 'profile_mismatch'
    assert counts['n'] == 0


def test_served_profile_routes_by_name_without_resolve(routed, monkeypatch):
    """Routing a served profile is a serve-record lookup too, not a fleet walk."""
    connection, names, _ = routed
    # First touch builds the sibling connection (bind_native_transport does its own path work);
    # what must not repeat is the walk on every following frame.
    for name in (names[0], names[len(names) // 2], names[-1]):
        assert connection._sibling_for(name) is not None
    counts = _count_resolves(monkeypatch)
    for _ in range(3):
        for name in (names[0], names[len(names) // 2], names[-1]):
            sibling = connection._sibling_for(name)
            assert sibling is not None, name
            assert Path(sibling.authority.profile_id).name == name
    assert counts['n'] == 0, 'steady-state routing must not resolve'


def test_own_home_name_resolves_to_self(routed):
    """``default`` names our own home: still None (the self route), as before."""
    connection, _, _ = routed
    assert connection._sibling_for('default') is None


def test_profile_bound_ticket_refuses_sibling(tmp_path, monkeypatch):
    """A non-host-scoped ticket must not reach a sibling, unchanged semantics."""
    launch, names, _ = _fleet(tmp_path, monkeypatch)
    connection = _connection(launch, BOUND_IDENTITY)
    assert connection.host_scoped is False
    with pytest.raises(RuntimeStoreError) as exc:
        connection._sibling_for(names[1])
    assert exc.value.reason == 'profile_mismatch'


def test_starting_profile_reports_runtime_draining(tmp_path, monkeypatch):
    """A profile whose authority is still building stays a retryable refusal, not a mismatch."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    (tmp_path / 'profiles' / 'hot').mkdir(parents=True)
    registry = SessionAuthorities(tmp_path, multiplexed=True)
    launch = SimpleNamespace(profile_id=str(tmp_path), instance_id='inst-launch', events={},
                             runner=None, name=None)
    registry.add(tmp_path, launch, name=None)
    registry.add(tmp_path / 'profiles' / 'hot', None, name='hot')  # reserved, not built yet
    launch.runner = SimpleNamespace(session_authorities=registry)
    connection = _connection(launch)
    with pytest.raises(RuntimeStoreError) as exc:
        connection._sibling_for('hot')
    assert exc.value.reason == 'runtime_draining'
    assert isinstance(registry._starting[next(iter(registry._starting))], asyncio.Event)


def test_routed_slot_finds_served_and_reserved(tmp_path, monkeypatch):
    """The serve record is the routing oracle: a served name maps to its authority."""
    launch, names, registry = _fleet(tmp_path, monkeypatch)
    authority, starting = registry.routed_slot(names[3])
    assert authority is not None
    assert Path(authority.profile_id).name == names[3]
    assert starting is None
    assert registry.routed_slot('nobody') == (None, None)
