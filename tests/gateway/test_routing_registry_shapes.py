"""Registry-shape column for the routing matrix — golden answers recorded from base 04597ed671d5.

Why this dimension exists: the ``root spelling x socket scope x name form`` matrix in
``test_routing_matrix_matches_base.py`` was green while a bound socket on its *own* home got
``profile_mismatch`` whenever the serve registry was absent or had no slot for the launch home (a
fresh single-profile gateway, the onboarding path). Nothing in the three-dimensional matrix could
see it, because every cell there ran with a fully populated registry. The answer to "is this my
home" must not depend on the registry being there — base asked it first, before the registry and
before the gate.

States: ``absent`` (no ``session_authorities`` at all — a bare runner), ``empty`` (a registry that
serves nothing yet) and ``launch`` (a registry with the launch slot and two served profiles).

Each state is asked about: a bound socket on its own home under its own name, under ``default``,
under a foreign served name and under a name with no directory; the launch home asked for
``default`` (the onboarding path: ``_sibling_for('default') or connection``) and for a served name;
a host socket for a served name, ``default`` and a name with no directory.
"""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REGISTRY_STATES = ('absent', 'empty', 'launch')
PROBES = ('bound-alpha|alpha', 'bound-alpha|default', 'bound-alpha|beta',
          'bound-alpha|ghost-profile-xyz', 'onboarding-launch|default', 'onboarding-launch|alpha',
          'host-launch|alpha', 'host-launch|default', 'host-launch|ghost-profile-xyz')

# Recorded from base 04597ed671d5 (probe: regshape_probe.py, three trees, identical there).
GOLDEN = {
    ('absent', 'bound-alpha|alpha'): 'SELF',
    ('absent', 'bound-alpha|default'): 'REFUSED(profile_mismatch)',
    ('absent', 'bound-alpha|beta'): 'REFUSED(profile_mismatch)',
    ('absent', 'bound-alpha|ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('absent', 'onboarding-launch|default'): 'SELF',
    ('absent', 'onboarding-launch|alpha'): 'REFUSED(profile_mismatch)',
    ('absent', 'host-launch|alpha'): 'REFUSED(profile_mismatch)',
    ('absent', 'host-launch|default'): 'SELF',
    ('absent', 'host-launch|ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('empty', 'bound-alpha|alpha'): 'SELF',
    ('empty', 'bound-alpha|default'): 'REFUSED(profile_mismatch)',
    ('empty', 'bound-alpha|beta'): 'REFUSED(profile_mismatch)',
    ('empty', 'bound-alpha|ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('empty', 'onboarding-launch|default'): 'SELF',
    ('empty', 'onboarding-launch|alpha'): 'REFUSED(profile_mismatch)',
    ('empty', 'host-launch|alpha'): 'REFUSED(profile_mismatch)',
    ('empty', 'host-launch|default'): 'SELF',
    ('empty', 'host-launch|ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('launch', 'bound-alpha|alpha'): 'SELF',
    ('launch', 'bound-alpha|default'): 'REFUSED(profile_mismatch)',
    ('launch', 'bound-alpha|beta'): 'REFUSED(profile_mismatch)',
    ('launch', 'bound-alpha|ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('launch', 'onboarding-launch|default'): 'SELF',
    ('launch', 'onboarding-launch|alpha'): 'REFUSED(profile_mismatch)',
    ('launch', 'host-launch|alpha'): 'ROUTED(alpha)',
    ('launch', 'host-launch|default'): 'SELF',
    ('launch', 'host-launch|ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
}


def _authority(home, name, runner):
    return SimpleNamespace(profile_id=str(home), instance_id=name or 'inst-launch', events={},
                           runner=runner, name=name)


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """Launch home plus two served profiles; the registry shape is chosen per test."""
    import hermes_constants as hc
    home = tmp_path / '.hermes'
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    for name in ('alpha', 'beta'):
        (home / 'profiles' / name).mkdir(parents=True)
    getattr(hc, 'get_default_hermes_root_str', hc.get_default_hermes_root)()
    return home


def _world(state):
    """(launch, alpha, registry) for a registry shape; ``runner`` links authorities to it."""
    from hermes_constants import get_hermes_home
    from gateway.session_authorities import SessionAuthorities
    launch_home = get_hermes_home().resolve()
    alpha_home = (launch_home / 'profiles' / 'alpha').resolve()
    beta_home = (launch_home / 'profiles' / 'beta').resolve()
    if state == 'absent':
        runner = SimpleNamespace(session_authorities=None)
        return (_authority(launch_home, None, runner), _authority(alpha_home, 'alpha', runner),
                None)
    registry = SessionAuthorities(launch_home, multiplexed=True)
    runner = SimpleNamespace(session_authorities=registry)
    launch = _authority(launch_home, None, runner)
    alpha = _authority(alpha_home, 'alpha', runner)
    if state == 'launch':
        registry.add(launch_home, launch, name=None)
        registry.add(alpha_home, alpha, name='alpha')
        registry.add(beta_home, _authority(beta_home, 'beta', runner), name='beta')
    return launch, alpha, registry


def _ask(authority, identity, target):
    from hermes_state_runtime import RuntimeStoreError
    from gateway.session_controls import AuthorityConnection
    connection = AuthorityConnection(authority, object(), dict(identity))
    try:
        got = connection._sibling_for(target)
    except RuntimeStoreError as exc:
        return f'REFUSED({exc.reason})'
    if got is None:
        return 'SELF'
    return 'ROUTED(' + Path(got.authority.profile_id).name + ')'


def _cell(launch, alpha, probe):
    """``who|name`` -> the answer, with the socket scope implied by ``who``."""
    who, target = probe.split('|')
    if who == 'bound-alpha':
        return _ask(alpha, {'user_id': 'u2'}, target)
    if who == 'onboarding-launch':
        # The onboarding path asks as a bound socket on the launch home.
        return _ask(launch, {'user_id': 'u2'}, target)
    return _ask(launch, {'user_id': 'u2', 'profile_scope': 'host'}, target)


@pytest.mark.parametrize('state', REGISTRY_STATES)
def test_the_answer_does_not_depend_on_the_serve_registry(state, fleet):
    """Base accepted its own home with any registry shape; so must the tree, cell for cell."""
    launch, alpha, _ = _world(state)
    got = {probe: _cell(launch, alpha, probe) for probe in PROBES}
    want = {probe: GOLDEN[(state, probe)] for probe in PROBES}
    drift = {probe: (want[probe], got[probe]) for probe in PROBES if want[probe] != got[probe]}
    assert not drift, (
        f'routing drifted from base 04597ed671d5 with a {state!r} registry (golden, got): '
        + json.dumps(drift, indent=1, ensure_ascii=False))


def test_the_registry_shape_column_is_complete():
    """A shrunken column would pass silently."""
    assert set(GOLDEN) == {(state, probe) for state in REGISTRY_STATES for probe in PROBES}
    assert len(GOLDEN) == len(REGISTRY_STATES) * len(PROBES)
