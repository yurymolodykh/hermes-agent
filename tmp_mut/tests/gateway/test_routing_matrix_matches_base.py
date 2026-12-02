"""Differential routing matrix — base ``04597ed671d5`` semantics, cell for cell.

``_sibling_for`` answers a value the client picks (``params.profile``), so "which home does this
name mean" is an access decision, not a formatting detail. Three review rounds in a row found the
same class of bug — the decision taken in two places that drifted apart. This matrix pins one answer
for the whole cross product, so a future divergence fails on a named cell instead of surfacing in
review:

    root spelling  x  socket scope  x  name form

Root spellings: ``clean``, ``slash`` (trailing separator), ``dotdot`` (``/..`` inside ``HERMES_HOME``),
``symroot`` (the root itself is a symlink), ``linked`` (a profile directory is a symlink out of
``profiles/``).

Name forms: the served name, its upper case, its padded form, two aliases of the same directory
(``alias-al``, ``zzz-alias`` — symlinks to ``profiles/alpha``), a foreign served profile, a
well-formed name with no directory, an absolute path, a traversal, ``None``, a non-string.

Scopes: ``bound`` (a profile ticket — may only reach its own home) and ``host`` (the shared socket —
reaches every served home).

The golden column is what base ``04597ed671d5`` answers; it is recorded here, not recomputed, so the
test states the contract instead of copying whatever the code now does. Green on base by
construction — that is the point: it is the reference, and the tree must not drift from it.
"""
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

SPELLINGS = ('clean', 'slash', 'dotdot', 'symroot', 'linked')
NAMES = ('alpha', 'ALPHA', ' alpha ', 'alias-al', 'zzz-alias', 'beta', 'ghost-profile-xyz',
         '/abs/alpha', '../../etc/passwd', None, 42, 'default')
# A named profile whose home doubles as the launch home is a multiplexing downgrade; onboarding is
# the path that surfaces it, so it gets its own column against the launch socket.
ONBOARDING_NAMES = ('alpha', 'ALPHA', 'alias-al', 'zzz-alias', 'beta', 'ghost-profile-xyz',
                    None, 42)

GOLDEN = {
    ('clean', 'bound', 'alpha', 'alpha'): 'SELF',
    ('clean', 'bound', 'alpha', 'ALPHA'): 'SELF',
    ('clean', 'bound', 'alpha', ' alpha '): 'SELF',
    ('clean', 'bound', 'alpha', 'alias-al'): 'SELF',
    ('clean', 'bound', 'alpha', 'zzz-alias'): 'SELF',
    ('clean', 'bound', 'alpha', 'beta'): 'REFUSED(profile_mismatch)',
    ('clean', 'bound', 'alpha', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('clean', 'bound', 'alpha', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('clean', 'bound', 'alpha', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('clean', 'bound', 'alpha', 'None'): 'REFUSED(profile_mismatch)',
    ('clean', 'bound', 'alpha', '42'): 'REFUSED(profile_mismatch)',
    ('clean', 'bound', 'alpha', 'default'): 'REFUSED(profile_mismatch)',
    ('clean', 'host', 'launch', 'alpha'): 'ROUTED(alpha)',
    ('clean', 'host', 'launch', 'ALPHA'): 'ROUTED(alpha)',
    ('clean', 'host', 'launch', ' alpha '): 'ROUTED(alpha)',
    ('clean', 'host', 'launch', 'alias-al'): 'ROUTED(alpha)',
    ('clean', 'host', 'launch', 'zzz-alias'): 'ROUTED(alpha)',
    ('clean', 'host', 'launch', 'beta'): 'ROUTED(beta)',
    ('clean', 'host', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('clean', 'host', 'launch', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('clean', 'host', 'launch', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('clean', 'host', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('clean', 'host', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('clean', 'host', 'launch', 'default'): 'SELF',
    ('clean', 'onboarding', 'launch', 'alpha'): 'REFUSED(profile_mismatch)',
    ('clean', 'onboarding', 'launch', 'ALPHA'): 'REFUSED(profile_mismatch)',
    ('clean', 'onboarding', 'launch', 'alias-al'): 'REFUSED(profile_mismatch)',
    ('clean', 'onboarding', 'launch', 'zzz-alias'): 'REFUSED(profile_mismatch)',
    ('clean', 'onboarding', 'launch', 'beta'): 'REFUSED(profile_mismatch)',
    ('clean', 'onboarding', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('clean', 'onboarding', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('clean', 'onboarding', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('slash', 'bound', 'alpha', 'alpha'): 'SELF',
    ('slash', 'bound', 'alpha', 'ALPHA'): 'SELF',
    ('slash', 'bound', 'alpha', ' alpha '): 'SELF',
    ('slash', 'bound', 'alpha', 'alias-al'): 'SELF',
    ('slash', 'bound', 'alpha', 'zzz-alias'): 'SELF',
    ('slash', 'bound', 'alpha', 'beta'): 'REFUSED(profile_mismatch)',
    ('slash', 'bound', 'alpha', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('slash', 'bound', 'alpha', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('slash', 'bound', 'alpha', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('slash', 'bound', 'alpha', 'None'): 'REFUSED(profile_mismatch)',
    ('slash', 'bound', 'alpha', '42'): 'REFUSED(profile_mismatch)',
    ('slash', 'bound', 'alpha', 'default'): 'REFUSED(profile_mismatch)',
    ('slash', 'host', 'launch', 'alpha'): 'ROUTED(alpha)',
    ('slash', 'host', 'launch', 'ALPHA'): 'ROUTED(alpha)',
    ('slash', 'host', 'launch', ' alpha '): 'ROUTED(alpha)',
    ('slash', 'host', 'launch', 'alias-al'): 'ROUTED(alpha)',
    ('slash', 'host', 'launch', 'zzz-alias'): 'ROUTED(alpha)',
    ('slash', 'host', 'launch', 'beta'): 'ROUTED(beta)',
    ('slash', 'host', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('slash', 'host', 'launch', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('slash', 'host', 'launch', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('slash', 'host', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('slash', 'host', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('slash', 'host', 'launch', 'default'): 'SELF',
    ('slash', 'onboarding', 'launch', 'alpha'): 'REFUSED(profile_mismatch)',
    ('slash', 'onboarding', 'launch', 'ALPHA'): 'REFUSED(profile_mismatch)',
    ('slash', 'onboarding', 'launch', 'alias-al'): 'REFUSED(profile_mismatch)',
    ('slash', 'onboarding', 'launch', 'zzz-alias'): 'REFUSED(profile_mismatch)',
    ('slash', 'onboarding', 'launch', 'beta'): 'REFUSED(profile_mismatch)',
    ('slash', 'onboarding', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('slash', 'onboarding', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('slash', 'onboarding', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'bound', 'alpha', 'alpha'): 'SELF',
    ('dotdot', 'bound', 'alpha', 'ALPHA'): 'SELF',
    ('dotdot', 'bound', 'alpha', ' alpha '): 'SELF',
    ('dotdot', 'bound', 'alpha', 'alias-al'): 'SELF',
    ('dotdot', 'bound', 'alpha', 'zzz-alias'): 'SELF',
    ('dotdot', 'bound', 'alpha', 'beta'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'bound', 'alpha', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'bound', 'alpha', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'bound', 'alpha', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'bound', 'alpha', 'None'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'bound', 'alpha', '42'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'bound', 'alpha', 'default'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'host', 'launch', 'alpha'): 'ROUTED(alpha)',
    ('dotdot', 'host', 'launch', 'ALPHA'): 'ROUTED(alpha)',
    ('dotdot', 'host', 'launch', ' alpha '): 'ROUTED(alpha)',
    ('dotdot', 'host', 'launch', 'alias-al'): 'ROUTED(alpha)',
    ('dotdot', 'host', 'launch', 'zzz-alias'): 'ROUTED(alpha)',
    ('dotdot', 'host', 'launch', 'beta'): 'ROUTED(beta)',
    ('dotdot', 'host', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'host', 'launch', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'host', 'launch', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'host', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'host', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'host', 'launch', 'default'): 'SELF',
    ('dotdot', 'onboarding', 'launch', 'alpha'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'onboarding', 'launch', 'ALPHA'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'onboarding', 'launch', 'alias-al'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'onboarding', 'launch', 'zzz-alias'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'onboarding', 'launch', 'beta'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'onboarding', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'onboarding', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('dotdot', 'onboarding', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('symroot', 'bound', 'alpha', 'alpha'): 'SELF',
    ('symroot', 'bound', 'alpha', 'ALPHA'): 'SELF',
    ('symroot', 'bound', 'alpha', ' alpha '): 'SELF',
    ('symroot', 'bound', 'alpha', 'alias-al'): 'SELF',
    ('symroot', 'bound', 'alpha', 'zzz-alias'): 'SELF',
    ('symroot', 'bound', 'alpha', 'beta'): 'REFUSED(profile_mismatch)',
    ('symroot', 'bound', 'alpha', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('symroot', 'bound', 'alpha', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('symroot', 'bound', 'alpha', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('symroot', 'bound', 'alpha', 'None'): 'REFUSED(profile_mismatch)',
    ('symroot', 'bound', 'alpha', '42'): 'REFUSED(profile_mismatch)',
    ('symroot', 'bound', 'alpha', 'default'): 'REFUSED(profile_mismatch)',
    ('symroot', 'host', 'launch', 'alpha'): 'ROUTED(alpha)',
    ('symroot', 'host', 'launch', 'ALPHA'): 'ROUTED(alpha)',
    ('symroot', 'host', 'launch', ' alpha '): 'ROUTED(alpha)',
    ('symroot', 'host', 'launch', 'alias-al'): 'ROUTED(alpha)',
    ('symroot', 'host', 'launch', 'zzz-alias'): 'ROUTED(alpha)',
    ('symroot', 'host', 'launch', 'beta'): 'ROUTED(beta)',
    ('symroot', 'host', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('symroot', 'host', 'launch', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('symroot', 'host', 'launch', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('symroot', 'host', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('symroot', 'host', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('symroot', 'host', 'launch', 'default'): 'SELF',
    ('symroot', 'onboarding', 'launch', 'alpha'): 'REFUSED(profile_mismatch)',
    ('symroot', 'onboarding', 'launch', 'ALPHA'): 'REFUSED(profile_mismatch)',
    ('symroot', 'onboarding', 'launch', 'alias-al'): 'REFUSED(profile_mismatch)',
    ('symroot', 'onboarding', 'launch', 'zzz-alias'): 'REFUSED(profile_mismatch)',
    ('symroot', 'onboarding', 'launch', 'beta'): 'REFUSED(profile_mismatch)',
    ('symroot', 'onboarding', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('symroot', 'onboarding', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('symroot', 'onboarding', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('linked', 'bound', 'alpha', 'alpha'): 'SELF',
    ('linked', 'bound', 'alpha', 'ALPHA'): 'SELF',
    ('linked', 'bound', 'alpha', ' alpha '): 'SELF',
    ('linked', 'bound', 'alpha', 'alias-al'): 'SELF',
    ('linked', 'bound', 'alpha', 'zzz-alias'): 'SELF',
    ('linked', 'bound', 'alpha', 'beta'): 'REFUSED(profile_mismatch)',
    ('linked', 'bound', 'alpha', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('linked', 'bound', 'alpha', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('linked', 'bound', 'alpha', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('linked', 'bound', 'alpha', 'None'): 'REFUSED(profile_mismatch)',
    ('linked', 'bound', 'alpha', '42'): 'REFUSED(profile_mismatch)',
    ('linked', 'bound', 'alpha', 'default'): 'REFUSED(profile_mismatch)',
    ('linked', 'host', 'launch', 'alpha'): 'ROUTED(alpha)',
    ('linked', 'host', 'launch', 'ALPHA'): 'ROUTED(alpha)',
    ('linked', 'host', 'launch', ' alpha '): 'ROUTED(alpha)',
    ('linked', 'host', 'launch', 'alias-al'): 'ROUTED(alpha)',
    ('linked', 'host', 'launch', 'zzz-alias'): 'ROUTED(alpha)',
    ('linked', 'host', 'launch', 'beta'): 'ROUTED(beta)',
    ('linked', 'host', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('linked', 'host', 'launch', '/abs/alpha'): 'REFUSED(profile_mismatch)',
    ('linked', 'host', 'launch', '../../etc/passwd'): 'REFUSED(profile_mismatch)',
    ('linked', 'host', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('linked', 'host', 'launch', '42'): 'REFUSED(profile_mismatch)',
    ('linked', 'host', 'launch', 'default'): 'SELF',
    ('linked', 'onboarding', 'launch', 'alpha'): 'REFUSED(profile_mismatch)',
    ('linked', 'onboarding', 'launch', 'ALPHA'): 'REFUSED(profile_mismatch)',
    ('linked', 'onboarding', 'launch', 'alias-al'): 'REFUSED(profile_mismatch)',
    ('linked', 'onboarding', 'launch', 'zzz-alias'): 'REFUSED(profile_mismatch)',
    ('linked', 'onboarding', 'launch', 'beta'): 'REFUSED(profile_mismatch)',
    ('linked', 'onboarding', 'launch', 'ghost-profile-xyz'): 'REFUSED(profile_mismatch)',
    ('linked', 'onboarding', 'launch', 'None'): 'REFUSED(profile_mismatch)',
    ('linked', 'onboarding', 'launch', '42'): 'REFUSED(profile_mismatch)',
}


def _build(spelling, tmp_path, monkeypatch):
    """A fleet filed the way ``gateway/run_runtime.py`` files it: homes resolved, names recorded."""
    real = tmp_path / 'root'
    (real / 'profiles' / 'alpha').mkdir(parents=True)
    (real / 'profiles' / 'beta').mkdir()
    (real / 'sub').mkdir()
    (real / 'profiles' / 'alias-al').symlink_to(real / 'profiles' / 'alpha')
    (real / 'profiles' / 'zzz-alias').symlink_to(real / 'profiles' / 'alpha')
    home_env = str(real)
    if spelling == 'slash':
        home_env = str(real) + os.sep
    elif spelling == 'dotdot':
        home_env = str(real / 'sub' / '..')
    elif spelling == 'symroot':
        link = tmp_path / 'link'
        link.symlink_to(real)
        home_env = str(link)
    elif spelling == 'linked':
        outside = tmp_path / 'outside'
        outside.mkdir()
        (real / 'profiles' / 'linked').symlink_to(outside)
    monkeypatch.setenv('HERMES_HOME', home_env)
    monkeypatch.delenv('HERMES_DATA_DIR_SUFFIX', raising=False)

    import hermes_constants as hc
    from gateway.session_authorities import SessionAuthorities
    from gateway.session_controls import AuthorityConnection

    launch_home = hc.get_hermes_home().resolve()
    homes = [('default', launch_home)]
    # Real directories first: an alias symlink resolves to the same home, and the slot must carry
    # the name the directory itself has (the aliases are the case under test, not a name record).
    entries = sorted((launch_home / 'profiles').iterdir(),
                     key=lambda e: (e.is_symlink(), e.name))
    for entry in entries:
        canon = entry.resolve()
        if entry.name != 'default' and canon != launch_home and canon not in {h for _, h in homes}:
            homes.append((entry.name, canon))
    registry = SessionAuthorities(launch_home, multiplexed=True)
    runner = SimpleNamespace(session_authorities=registry)
    for name, home in homes:
        registry.add(home, SimpleNamespace(profile_id=str(home), instance_id=name, events={},
                                           runner=runner, name=name), name=name)
    # A booted gateway has already asked for the root once; the memo is warm on the first frame.
    getattr(hc, 'get_default_hermes_root_str', hc.get_default_hermes_root)()
    return registry, runner, launch_home, AuthorityConnection, homes


def _cell(registry, AuthorityConnection, runner, home, scope, target):
    from hermes_state_runtime import RuntimeStoreError
    identity = ({'user_id': 'u', 'profile_scope': 'host'} if scope == 'host' else {'user_id': 'u'})
    connection = AuthorityConnection(registry.for_home(str(home)), object(), dict(identity))
    try:
        got = connection._sibling_for(target)
    except RuntimeStoreError as exc:
        return f'REFUSED({exc.reason})'
    if got is None:
        return 'SELF'
    return 'ROUTED(' + Path(got.authority.profile_id).name + ')'


@pytest.mark.parametrize('spelling', SPELLINGS)
def test_the_routing_matrix_matches_base_cell_for_cell(spelling, tmp_path, monkeypatch):
    """Every (scope, name) cell under this root spelling answers exactly what base does."""
    registry, runner, launch_home, AuthorityConnection, homes = _build(spelling, tmp_path, monkeypatch)
    alpha_home = next(home for name, home in homes if name == 'alpha')
    got = {}
    for scope, home in (('bound', alpha_home), ('host', launch_home)):
        label = 'alpha' if scope == 'bound' else 'launch'
        for name in NAMES:
            got[(spelling, scope, label, str(name))] = _cell(
                registry, AuthorityConnection, runner, home, scope, name)
    for name in ONBOARDING_NAMES:
        got[(spelling, 'onboarding', 'launch', str(name))] = _cell(
            registry, AuthorityConnection, runner, launch_home, 'bound', name)

    want = {cell: result for cell, result in GOLDEN.items() if cell[0] == spelling}
    assert want, f'no golden cells for {spelling}'
    drift = {cell: (want.get(cell), result) for cell, result in got.items() if want.get(cell) != result}
    assert not drift, (
        'routing drifted from base 04597ed671d5 (golden, got): '
        + json.dumps({str(k): v for k, v in sorted(drift.items(), key=lambda kv: str(kv[0]))},
                     indent=1, ensure_ascii=False))


def test_the_matrix_covers_every_scope_and_name_form():
    """A shrunken matrix would pass silently: the golden table itself is asserted complete."""
    for spelling in SPELLINGS:
        cells = {cell[1:] for cell in GOLDEN if cell[0] == spelling}
        assert len(cells) == len(NAMES) * 2 + len(ONBOARDING_NAMES), spelling
        assert {c[0] for c in cells} == {'bound', 'host', 'onboarding'}
        assert {c[1] for c in cells} == {'alpha', 'launch'}

    for scope in ('bound', 'host'):
        for name in NAMES:
            label = 'alpha' if scope == 'bound' else 'launch'
            assert ('clean', scope, label, str(name)) in GOLDEN, (scope, name)
    assert len(GOLDEN) == len(SPELLINGS) * (len(NAMES) * 2 + len(ONBOARDING_NAMES))


def test_a_name_that_resolves_into_our_own_home_is_ours_even_under_another_name(tmp_path, monkeypatch):
    """The cell that D3 broke: a bound socket addressing its own home by a second existing name.

    ``profiles/alias-al`` and ``profiles/zzz-alias`` both resolve to ``profiles/alpha``. A name record
    lookup cannot find them (no slot is filed under those names), so the home record must answer —
    that is the whole point of the reverse index, and it must stay a single decision point.
    """
    registry, runner, launch_home, AuthorityConnection, homes = _build('clean', tmp_path, monkeypatch)
    alpha_home = next(home for name, home in homes if name == 'alpha')
    for alias in ('alias-al', 'zzz-alias'):
        assert _cell(registry, AuthorityConnection, runner, alpha_home, 'bound', alias) == 'SELF'
        # A host socket reaches the same home by the same alias.
        assert _cell(registry, AuthorityConnection, runner, launch_home, 'host', alias) == \
            'ROUTED(alpha)'
    # And the refusal for a foreign home is unchanged.
    assert _cell(registry, AuthorityConnection, runner, alpha_home, 'bound', 'beta') == \
        'REFUSED(profile_mismatch)'
