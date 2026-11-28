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


# --- Root spelling must not decide whether a socket recognises its OWN profile ------------------
#
# The serve-record fast path compares a slot's home with ``_home_for_profile(name)``. Slots are filed
# from resolved paths (``run_runtime.py``: ``Path(home).resolve()``) while the profile path is built
# from the process root's *spelling*, so a raw ``Path`` comparison missed every slot whenever the
# root or ``profiles/<name>`` is a symlink or carries a ``..``. A profile-bound socket then fell
# through to ``profile_mismatch`` where it used to get its own home back. These tests pin the
# spelling-independent answer, and the registry's key comparison (``hermes_home_key``) is what makes
# them pass.

SPELLINGS = ('clean', 'trailing-sep', 'dotdot', 'symlink-root', 'symlink-profile')


def _fleet_with_spelling(tmp_path, monkeypatch, spelling, fleet=FLEET):
    """A fleet filed the way ``run_runtime.py`` files it, under one root *spelling*."""
    root = tmp_path / 'root'
    (root / 'profiles').mkdir(parents=True)
    (root / 'sub').mkdir()
    names = [f'p{i:03d}' for i in range(fleet)]
    for name in names:
        (root / 'profiles' / name).mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    home_env = str(root)
    if spelling == 'trailing-sep':
        home_env = str(root) + os.sep
    elif spelling == 'dotdot':
        home_env = str(root / 'sub' / '..')
    elif spelling == 'symlink-root':
        link = tmp_path / 'link'
        link.symlink_to(root)
        home_env = str(link)
    elif spelling == 'symlink-profile':
        (root / 'profiles' / 'linked').symlink_to(outside)
        names.append('linked')
    monkeypatch.setenv('HERMES_HOME', home_env)
    launch_home = (root if spelling != 'symlink-root' else tmp_path / 'link').resolve()
    registry = SessionAuthorities(launch_home, multiplexed=True)
    launch = SimpleNamespace(profile_id=str(launch_home), instance_id='inst-launch', events={},
                             runner=None, name='default')
    registry.add(launch_home, launch, name='default')
    auths = {}
    for name in names:
        home = (Path(home_env) / 'profiles' / name).resolve()
        auths[name] = SimpleNamespace(profile_id=str(home), instance_id=f'inst-{name}', events={},
                                      runner=None, name=name)
        registry.add(home, auths[name], name=name)
    runner = SimpleNamespace(session_authorities=registry)
    launch.runner = runner
    for authority in auths.values():
        authority.runner = runner
    return launch, names, auths, registry


@pytest.mark.parametrize('spelling', SPELLINGS)
def test_a_bound_socket_recognises_its_own_profile_under_any_root_spelling(tmp_path, monkeypatch,
                                                                         spelling):
    """``profile_mismatch`` for our own profile would break every profile-bound socket."""
    launch, names, auths, registry = _fleet_with_spelling(tmp_path, monkeypatch, spelling)
    for name in names[:2] + names[-1:]:
        connection = _connection(auths[name], BOUND_IDENTITY)
        assert connection._sibling_for(name) is None, (spelling, name)
    # The launch home is ``default``'s, so a bound socket on it self-routes too.
    assert _connection(launch, BOUND_IDENTITY)._sibling_for('default') is None, spelling


@pytest.mark.parametrize('spelling', SPELLINGS)
def test_onboarding_self_fallback_survives_the_root_spelling(tmp_path, monkeypatch, spelling):
    """``onboarding.start`` asks for ``default`` and falls back to itself; a refusal breaks first run."""
    from gateway.session_onboarding import _onboarding_connection

    launch, names, auths, _ = _fleet_with_spelling(tmp_path, monkeypatch, spelling)
    connection = _connection(launch, BOUND_IDENTITY)
    assert _onboarding_connection(connection) is connection, spelling
    # A socket bound to one of the *named* profiles is refused, exactly as on the base revision: the
    # onboarding chat belongs to default's home, and only a socket on that home may ask for it.
    with pytest.raises(RuntimeStoreError) as exc:
        _onboarding_connection(_connection(auths[names[1]], BOUND_IDENTITY))
    assert exc.value.reason == 'profile_mismatch', spelling


def test_the_bound_socket_still_refuses_a_foreign_profile(tmp_path, monkeypatch):
    """Spelling tolerance must not become a way for one profile to reach another."""
    launch, names, auths, _ = _fleet_with_spelling(tmp_path, monkeypatch, 'symlink-root')
    connection = _connection(auths[names[0]], BOUND_IDENTITY)
    with pytest.raises(RuntimeStoreError) as exc:
        connection._sibling_for(names[1])
    assert exc.value.reason == 'profile_mismatch'


def test_a_served_name_still_costs_no_resolve_under_a_symlinked_root(tmp_path, monkeypatch):
    """The fix must not reintroduce the fleet walk: the spelling tolerance is a dict key, not a resolve."""
    launch, names, _, _ = _fleet_with_spelling(tmp_path, monkeypatch, 'symlink-root')
    connection = _connection(launch)
    for name in (names[0], names[-1], 'ghost-profile-xyz'):
        try:
            connection._sibling_for(name)
        except RuntimeStoreError:
            pass
    counts = _count_resolves(monkeypatch)
    for _ in range(3):
        for name in (names[0], names[-1]):
            assert connection._sibling_for(name) is not None
        with pytest.raises(RuntimeStoreError):
            connection._sibling_for('ghost-profile-xyz')
    assert counts['n'] == 0, 'a symlinked root must not put realpath back on the frame'
