"""A local receipt whose row is in no store is retired ONCE, not refused on every boot.

#t_f4c494b3: nine local sessions were refused ``stored identity mismatch`` on every gateway boot
(eighteen warnings in six hours, one per receipt per boot, forever). The receipt lived in the
launch store while its row came from a profile store's split; nothing retired the receipt and
``_BOOT_RECEIPTS_SQL`` re-selected it each time (a LEFT JOIN's NULL ``ended_at`` reads as "open").

Two things must hold: the two causes are told apart in the log, and the orphan is healed once —
with a durable trail — so the next boot is silent and a receipt whose row exists is untouched.
"""
import contextlib
import logging
import shutil
from types import SimpleNamespace

import pytest

from gateway.session_contract import SessionActor, SessionRef
from hermes_state_local import ORPHANED_PREFIX, POLICY_PREFIX

_CAPS = frozenset({'session:create', 'session:read', 'session:submit'})


@pytest.fixture
def authority_for(tmp_path, monkeypatch):
    from gateway import run
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import initialize_session_authority
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setattr(run, '_load_gateway_config', lambda: {'platform_toolsets': {'cli': []}})

    async def build(instance_id='owner'):
        store = SessionStore(tmp_path / 'sessions', GatewayConfig())
        runner = SimpleNamespace(session_store=store, _session_db=store._db, adapters={}, _draining=False,
                                 _cached_agent_for=lambda route: None,
                                 _adapter_for_source=lambda source: None)
        return await initialize_session_authority(runner, profile_id=str(tmp_path), instance_id=instance_id)
    return build


def _create(authority, request_id):
    from gateway.session_local import create_local_session
    actor = SessionActor('owner', authority.profile_id, _CAPS, 'socket')
    return create_local_session(authority, actor, {
        'request_id': request_id, 'source': 'gui', 'cwd': '/', 'model': 'm', 'toolsets': []})


def _orphan(authority, sid):
    """Delete *sid*'s row, keeping its receipt: exactly the launch-store split this heals."""
    def write(conn):
        conn.execute('DELETE FROM messages WHERE session_id=?', (sid,))
        conn.execute('DELETE FROM sessions WHERE id=?', (sid,))
    authority.db._execute_write(write)


def _trail(authority, sid):
    raw = authority.db.get_meta(ORPHANED_PREFIX + sid)
    return None if raw is None else __import__('json').loads(raw)


def _boot(authority_for):
    import asyncio
    return asyncio.get_event_loop().run_until_complete(authority_for())


@pytest.mark.asyncio
async def test_a_receipt_without_its_row_is_healed_once_and_the_next_boot_is_silent(authority_for, caplog):
    first = await authority_for()
    gone, kept = _create(first, 'gone').session_id, _create(first, 'kept').session_id
    _orphan(first, gone)

    # The next boot heals it: one INFO line with the reason, no refusal, and a durable trail.
    with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
        second = await authority_for('second')
    healed = [r for r in caplog.records if gone in r.getMessage() and 'retired the orphaned receipt' in r.getMessage()]
    assert len(healed) == 1 and healed[0].levelno == logging.INFO
    assert not [r for r in caplog.records if 'receipt refused' in r.getMessage()]
    assert second.db.get_meta(POLICY_PREFIX + gone) is None
    assert _trail(second, gone)['reason'] == 'row_missing' and _trail(second, gone)['target'] == gone
    # The healthy receipt and its row are untouched.
    assert kept in second.sessions and second.db.get_meta(POLICY_PREFIX + kept) is not None
    assert second.db.get_session(kept) is not None


@pytest.mark.asyncio
async def test_the_healed_receipt_is_not_selected_on_the_following_boot(authority_for, caplog):
    first = await authority_for()
    gone = _create(first, 'gone').session_id
    _orphan(first, gone)
    await authority_for('second')  # heals

    with caplog.at_level(logging.WARNING, logger='gateway.session_local_recovery'):
        third = await authority_for('third')
    assert _trail(third, gone) is not None, 'the trail is idempotent, not rewritten away'
    assert third.db.get_meta(POLICY_PREFIX + gone) is None
    assert not [r for r in caplog.records if gone in r.getMessage()]


@pytest.mark.asyncio
async def test_the_two_causes_are_told_apart(authority_for):
    """A missing row and a repointed row are different failures with different consequences."""
    from gateway.session_local_recovery import _checked_entry, owned_receipt
    authority = await authority_for()
    gone = _create(authority, 'gone').session_id
    receipt, source, route, _entry = owned_receipt(authority, gone)
    _orphan(authority, gone)
    with pytest.raises(ValueError, match='stored row missing'):
        _checked_entry(authority, receipt, source, route)

    moved = _create(authority, 'moved').session_id
    receipt, source, route, entry = owned_receipt(authority, moved)
    authority.db._execute_write(lambda conn: conn.execute(
        "UPDATE sessions SET chat_id='someone-else' WHERE id=?", (entry.session_id,)))
    with pytest.raises(ValueError, match='stored identity mismatch'):
        _checked_entry(authority, receipt, source, route)


@pytest.mark.asyncio
async def test_a_receipt_whose_row_exists_but_ended_still_restores_on_first_touch(authority_for):
    """Regression: the guard must not stop boot from restoring an ordinary ended session."""
    from hermes_state_local import end_idle_local_session
    first = await authority_for()
    ended = _create(first, 'finished').session_id
    assert end_idle_local_session(first.db, epoch=first.epoch, session_id=ended, target_id=ended, reason='cli_close')

    second = await authority_for('second')
    assert second.db.get_meta(POLICY_PREFIX + ended) is not None, 'an ended row keeps its receipt'
    ref = SessionRef(second.profile_id, ended)
    second.authorize(SessionActor('owner', second.profile_id, _CAPS, 'socket'), ref, 'session:read')
    assert ended in second.sessions


# ---------------------------------------------------------------------------------------------------
# D1: the heal decides on a row set that must not move between the finding and the DELETE.
# ---------------------------------------------------------------------------------------------------

def _reinsert_row(authority, row):
    """Put a session row back exactly as the store had it, as a concurrent restore would."""
    def write(conn):
        conn.execute(
            'INSERT INTO sessions(id,source,created_source,user_id,session_key,chat_id,chat_type,model,cwd,'
            'origin_json,started_at) VALUES(?,?,?,?,?,?,\'dm\',?,?,?,?) ON CONFLICT(id) DO NOTHING',
            (row['id'], row['source'], row.get('created_source') or row['source'], row.get('user_id'),
             row.get('session_key'), row.get('chat_id'), row.get('model'), row.get('cwd'),
             row.get('origin_json'), row['started_at']))
    authority.db._execute_write(write)


@pytest.mark.asyncio
async def test_a_row_that_appears_after_the_scan_keeps_its_receipt(authority_for):
    """D1: a concurrent writer inserts the row *between* the heal's look and its DELETE.

    The probe interleaves exactly where the defect lives — a separate sqlite connection commits the
    row before the heal's write transaction opens — so a heal that decides on a snapshot taken
    outside that transaction retires a receipt for a session that now exists, and writes a false
    ``row_missing`` trail. The receipt must survive and no trail may be written.
    """
    from hermes_state_local import ORPHANED_PREFIX
    authority = await authority_for()
    sid = _create(authority, 'raced').session_id
    row = authority.db.get_session(sid)
    _orphan(authority, sid)
    assert authority.db.get_session(sid) is None

    db = authority.db
    original = db._execute_write
    state = {'armed': True}

    def interleaved(fn, *args, **kwargs):
        if state['armed']:
            state['armed'] = False
            # Another process (or a re-mounted route) restores the row right before the heal writes:
            # on the pre-fix code the snapshot has already been read, so this is the losing half.
            import sqlite3
            with sqlite3.connect(str(db.db_path)) as concurrent:
                concurrent.execute(
                    'INSERT OR IGNORE INTO sessions(id,source,created_source,user_id,session_key,chat_id,'
                    'chat_type,model,cwd,origin_json,started_at) VALUES(?,?,?,?,?,?,\'dm\',?,?,?,?)',
                    (row['id'], row['source'], row.get('created_source') or row['source'], row.get('user_id'),
                     row.get('session_key'), row.get('chat_id'), row.get('model'), row.get('cwd'),
                     row.get('origin_json'), row['started_at']))
                concurrent.commit()
        return original(fn, *args, **kwargs)

    db._execute_write = interleaved
    try:
        from gateway.session_local_recovery import release_orphaned_receipts
        release_orphaned_receipts(db, epoch=authority.epoch)
    finally:
        db._execute_write = original

    assert authority.db.get_session(sid) is not None, 'the concurrent insert must land'
    assert authority.db.get_meta(POLICY_PREFIX + sid) is not None, 'a receipt whose row exists is untouched'
    assert authority.db.get_meta(ORPHANED_PREFIX + sid) is None, 'no false row_missing trail'


# ---------------------------------------------------------------------------------------------------
# D2: boot's keep-alive branches (unsettled admission, stored close) must survive the heal.
# ---------------------------------------------------------------------------------------------------

def _admit(authority, sid, status='queued'):
    """An input admission whose turn never landed: exactly what boot SQL restores.

    Written on a raw connection with ``foreign_keys=OFF`` because the shape being tested is the
    store split itself: the admission ledger row survives in THIS store while its ``sessions`` row
    went to another profile's store, and a foreign key cannot see across stores. On a store where no
    such split happened the FK refuses this row (``ON DELETE RESTRICT``), which is why the defect is
    latent rather than live.
    """
    import json as _json
    import sqlite3
    from gateway.session_admission import admission_fingerprint
    payload = {'text': 'PENDING'}
    digest = admission_fingerprint(canonical_target=sid, payload={'input': payload, 'intent': 'queue'})
    with sqlite3.connect(str(authority.db.db_path)) as conn:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute(
            'INSERT INTO session_admissions(admission_id,request_id,principal_id,target_session_id,'
            "lineage_json,payload_json,payload_digest,intent,status) VALUES('adm',?,?,?,?,?,?,'queue',?)",
            ('rq', 'owner', sid, _json.dumps([sid]), _json.dumps(payload), digest, status))
        conn.commit()


def _store_close(authority, sid):
    from gateway.session_viewer_close import CLOSE_PREFIX
    authority.db._execute_write(lambda conn: conn.execute(
        'INSERT OR REPLACE INTO state_meta(key,value) VALUES(?,?)',
        (CLOSE_PREFIX + sid, '{"op":"o","reason":"viewer_close"}')))


@pytest.mark.asyncio
@pytest.mark.parametrize('keep', ['admission', 'close'])
async def test_a_receipt_boot_keeps_alive_is_never_retired(authority_for, keep):
    """D2: a row-less receipt with unsettled admittance (or a stored close) is boot's to restore.

    ``_BOOT_RECEIPTS_SQL`` selects it on purpose; the heal used to look only at ``sessions`` and
    retired exactly that receipt with a ``row_missing`` trail, cancelling the restore the boot was
    about to run. Both branches come from ``_keep_alive_sql``, so this is the same predicate in both.
    """
    from gateway.session_local_recovery import local_receipt_ids
    from hermes_state_local import ORPHANED_PREFIX
    first = await authority_for()
    sid = _create(first, keep).session_id
    _orphan(first, sid)
    if keep == 'admission':
        _admit(first, sid, 'queued')
    else:
        _store_close(first, sid)
    assert sid in local_receipt_ids(first), 'boot SQL must select the receipt it will restore'

    second = await authority_for('second')
    assert second.db.get_meta(POLICY_PREFIX + sid) is not None, 'the receipt boot restores must survive the heal'
    assert second.db.get_meta(ORPHANED_PREFIX + sid) is None, 'no row_missing trail for a kept receipt'
    assert sid in local_receipt_ids(second)


@pytest.mark.asyncio
async def test_an_admitted_receipt_restores_once_its_row_is_back(authority_for):
    """The kept receipt is not a dead end: when the admitted turn's row lands, boot restores it."""
    first = await authority_for()
    sid = _create(first, 'later').session_id
    row = first.db.get_session(sid)
    _orphan(first, sid)
    _admit(first, sid, 'queued')
    await authority_for('second')  # heals nothing; the row is still missing

    _reinsert_row(first, row)      # the admitted turn writes its row
    third = await authority_for('third')
    assert third.db.get_meta(POLICY_PREFIX + sid) is not None
    assert sid in third.sessions, 'the kept receipt restores the session'


# ---------------------------------------------------------------------------------------------------
# #t_66159792: a receipt whose row lives in ANOTHER served store is kept, not retired.
# ---------------------------------------------------------------------------------------------------

@contextlib.contextmanager
def _profile_store(root, name):
    """A second store under the same hermes root, exactly as ``profiles/<name>/state.db`` is laid out.

    Removed afterwards: this directory is inside the test HOME, and a leftover ``profiles/`` store
    makes *other* tests in the same HOME see phantom sibling stores.
    """
    from hermes_state import SessionDB
    home = root / 'profiles' / name
    home.mkdir(parents=True, exist_ok=True)
    store = SessionDB(home / 'state.db')
    try:
        yield store
    finally:
        if hasattr(store, 'close'):
            store.close()
        shutil.rmtree(home, ignore_errors=True)
        try:
            home.parent.rmdir()          # only if no other test left a profile behind
        except OSError:
            pass


def _move_row(store, row):
    """Write *row* into *store* the way the owning profile's writer would (same columns)."""
    def write(conn):
        conn.execute(
            'INSERT OR REPLACE INTO sessions(id,source,created_source,user_id,session_key,chat_id,'
            'chat_type,model,cwd,origin_json,started_at) VALUES(?,?,?,?,?,?,\'dm\',?,?,?,?)',
            (row['id'], row['source'], row.get('created_source') or row['source'], row.get('user_id'),
             row.get('session_key'), row.get('chat_id'), row.get('model'), row.get('cwd'),
             row.get('origin_json'), row['started_at']))
    store._execute_write(write)


@pytest.mark.asyncio
async def test_a_receipt_whose_row_lives_in_another_store_is_kept(authority_for, caplog):
    """A store split: the receipt stayed in the launch store, the row went to a profile store.

    Deleting the receipt here is not a heal — the transcript is alive elsewhere and the receipt is
    the only pointer this store has to it. The receipt stays, an ``ELSEWHERE_PREFIX`` trail names the
    store that holds the row, no ``row_missing`` trail is written, and the next boot is silent.
    """
    import json
    from hermes_state_local import ELSEWHERE_PREFIX
    first = await authority_for()
    sid = _create(first, 'split').session_id
    row = first.db.get_session(sid)
    _orphan(first, sid)                       # row gone from the launch store…

    with _profile_store(first.db.db_path.parent, 'other-profile') as other:
        _move_row(other, row)                 # …and alive in a sibling profile store
        assert other.get_session(sid) is not None

        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            second = await authority_for('second')

        assert second.db.get_meta(POLICY_PREFIX + sid) is not None, \
            'the receipt of a live row must survive'
        assert second.db.get_meta(ORPHANED_PREFIX + sid) is None, 'no row_missing trail for a live row'
        kept = [r for r in caplog.records
                if sid in r.getMessage() and 'kept its receipt' in r.getMessage()]
        assert len(kept) == 1 and kept[0].levelno == logging.INFO
        assert not [r for r in caplog.records
                    if sid in r.getMessage() and 'retired the orphaned receipt' in r.getMessage()]

        trail = json.loads(second.db.get_meta(ELSEWHERE_PREFIX + sid) or '{}')
        assert trail['reason'] == 'row_elsewhere' and trail['target'] == sid
        assert trail['store'] == str(second.db.db_path) and trail['row_store'] == str(other.db_path)
        assert other.get_session(sid) is not None, 'the foreign store is never written to'

        # Boot no longer tries to restore what it cannot restore here: the next start says nothing.
        # (The sibling store still exists — that is the whole point; it is not a transient.)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            third = await authority_for('third')
        assert not [r for r in caplog.records if sid in r.getMessage()]
        assert third.db.get_meta(POLICY_PREFIX + sid) is not None


@pytest.mark.asyncio
async def test_a_profile_store_finds_its_root_sibling(authority_for, caplog):
    """The heal also runs for a SERVED SECONDARY, whose own store sits at ``profiles/<name>/state.db``.

    Walked from the wrong depth a profile store has no siblings at all, so the launch store was
    covered by the case above while a secondary still retired live receipts (observed on the live
    tree: 2 of the 9 cases). Here the receipt lives in the profile store, the row in the launch store.
    """
    import json
    from hermes_state_local import ELSEWHERE_PREFIX
    from gateway.session_local_recovery import _sibling_stores, release_orphaned_receipts
    from hermes_state_runtime import begin_runtime_epoch

    first = await authority_for()
    sid = _create(first, 'split').session_id

    with _profile_store(first.db.db_path.parent, 'served') as own:
        assert sorted(p.name for p in _sibling_stores(own.db_path)) == ['state.db'], \
            'a profile store must see the launch store under the same root'
        assert _sibling_stores(own.db_path)[0] == first.db.db_path

        # The receipt lives in the secondary, the row stays in the launch store.
        own.set_meta(POLICY_PREFIX + sid, first.db.get_meta(POLICY_PREFIX + sid))

        caplog.clear()
        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            release_orphaned_receipts(own, epoch=begin_runtime_epoch(own, instance_id='served'))
        assert own.get_meta(POLICY_PREFIX + sid) is not None, \
            'a secondary must not retire a live receipt'
        assert own.get_meta(ORPHANED_PREFIX + sid) is None
        trail = json.loads(own.get_meta(ELSEWHERE_PREFIX + sid) or '{}')
        assert trail['row_store'] == str(first.db.db_path)
        assert [r for r in caplog.records
                if sid in r.getMessage() and 'kept its receipt' in r.getMessage()]


@pytest.mark.asyncio
async def test_the_launch_store_still_reports_a_true_orphan(authority_for, caplog):
    """Guard against over-correction: nobody holds the row → the old heal still runs."""
    from hermes_state_local import ELSEWHERE_PREFIX

    first = await authority_for()
    sid = _create(first, 'gone').session_id
    _orphan(first, sid)

    with _profile_store(first.db.db_path.parent, 'unrelated'):   # an unrelated sibling store
        caplog.clear()
        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            second = await authority_for('second')
        assert second.db.get_meta(POLICY_PREFIX + sid) is None, 'a true orphan is still retired'
        assert second.db.get_meta(ORPHANED_PREFIX + sid) is not None
        assert second.db.get_meta(ELSEWHERE_PREFIX + sid) is None, 'no elsewhere trail without a holder'
        assert [r for r in caplog.records if 'retired the orphaned receipt' in r.getMessage()]


@pytest.mark.asyncio
async def test_an_unreadable_sibling_store_never_retires_the_receipt(authority_for, caplog):
    """ "I cannot tell where the row is" must not be answered by deleting the pointer to it.

    A sibling store that fails to open (locked, corrupt, mid-restore) is incomplete evidence, not
    proof the row is gone. The receipt is kept and no ``row_missing`` trail is written.
    """
    from hermes_state_local import ELSEWHERE_PREFIX

    first = await authority_for()
    sid = _create(first, 'locked').session_id
    _orphan(first, sid)

    broken = first.db.db_path.parent / 'profiles' / 'broken'
    broken.mkdir(parents=True)
    (broken / 'state.db').write_bytes(b'not a database at all')

    caplog.clear()
    with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
        second = await authority_for('second')
    assert second.db.get_meta(POLICY_PREFIX + sid) is not None, \
        'unreadable evidence must not retire a live receipt'
    assert second.db.get_meta(ORPHANED_PREFIX + sid) is None
    assert second.db.get_meta(ELSEWHERE_PREFIX + sid) is None, 'nothing specific to record'
    shutil.rmtree(broken.parent, ignore_errors=True)


def _schema_less_store(root, name, *, empty=False):
    """A sibling ``state.db`` the way the LIVE tree has two of them: no ``sessions`` table.

    ``profiles/default/state.db`` is 0 bytes and ``profiles/01-testuser/state.db`` holds only
    ``hosted_rooms*`` tables; both answer ``no such table: sessions`` to every ``sessions`` query.
    Such a store cannot hold a row — that is a PROVEN "no", not incomplete evidence (D4).
    """
    import sqlite3
    home = root / 'profiles' / name
    home.mkdir(parents=True, exist_ok=True)
    path = home / 'state.db'
    if empty:
        path.write_bytes(b'')
    else:
        with sqlite3.connect(str(path)) as conn:
            conn.execute('CREATE TABLE hosted_rooms(id TEXT PRIMARY KEY)')
            conn.commit()
    return home


@pytest.mark.asyncio
@pytest.mark.parametrize('shape', ['zero-bytes', 'no-sessions-table'])
async def test_a_schema_less_sibling_does_not_make_a_true_orphan_immortal(authority_for, caplog, shape):
    """D4: a sibling that CANNOT hold a row is "no", so the real orphan is still healed.

    On the live tree two such siblings exist permanently, and treating their error as "I cannot
    tell" turned every receipt of the launch store into an unhealable one: kept, no trail, no log
    line. Here a genuine orphan (its row in NO store) plus a schema-less sibling must still be
    retired once with a ``row_missing`` trail — the old, local-only verdict.
    """
    from hermes_state_local import ELSEWHERE_PREFIX

    first = await authority_for()
    sid = _create(first, 'gone').session_id
    _orphan(first, sid)

    home = _schema_less_store(first.db.db_path.parent, 'borg', empty=shape == 'zero-bytes')
    try:
        caplog.clear()
        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            second = await authority_for('second')
        assert second.db.get_meta(POLICY_PREFIX + sid) is None, \
            'a store without a sessions table cannot hold the row — heal must proceed'
        trail = _trail(second, sid)
        assert trail is not None and trail['reason'] == 'row_missing'
        assert second.db.get_meta(ELSEWHERE_PREFIX + sid) is None
        assert [r for r in caplog.records
                if sid in r.getMessage() and 'retired the orphaned receipt' in r.getMessage()]

        # Idempotent: the next start has nothing to heal.
        caplog.clear()
        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            await authority_for('third')
        assert not [r for r in caplog.records if sid in r.getMessage()]
    finally:
        shutil.rmtree(home, ignore_errors=True)
        try:
            home.parent.rmdir()
        except OSError:
            pass


@pytest.mark.asyncio
async def test_a_true_orphan_is_healed_in_the_live_profiles_topology(authority_for, caplog):
    """The LIVE launch-store topology: two permanent schema-less siblings + one readable one.

    ``profiles/default/state.db`` (0 bytes) and ``profiles/01-testuser/state.db`` (``hosted_rooms*``
    only) are always present on the production tree, so a heal that reads their error as "unknown"
    never retires anything there. With those two present and one ordinary sibling that simply does
    not hold the row, a true orphan must still be retired once (D4).
    """
    from hermes_state_local import ELSEWHERE_PREFIX

    first = await authority_for()
    sid = _create(first, 'gone').session_id
    _orphan(first, sid)

    default_home = _schema_less_store(first.db.db_path.parent, 'default', empty=True)
    borg_home = _schema_less_store(first.db.db_path.parent, '01-testuser')
    try:
        with _profile_store(first.db.db_path.parent, 'unrelated'):
            caplog.clear()
            with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
                second = await authority_for('second')
        assert second.db.get_meta(POLICY_PREFIX + sid) is None, 'a true orphan is still retired'
        trail = _trail(second, sid)
        assert trail is not None and trail['reason'] == 'row_missing'
        assert second.db.get_meta(ELSEWHERE_PREFIX + sid) is None
        assert [r for r in caplog.records
                if sid in r.getMessage() and 'retired the orphaned receipt' in r.getMessage()]
    finally:
        for home in (default_home, borg_home):
            shutil.rmtree(home, ignore_errors=True)
        for parent in (default_home.parent,):
            try:
                parent.rmdir()
            except OSError:
                pass


# ---------------------------------------------------------------------------------------------------
# D1 (review round 1): the ``elsewhere`` trail is a statement about NOW and must not outlive its truth.
# ---------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_row_that_returns_to_this_store_drops_the_elsewhere_trail(authority_for, caplog):
    """The row comes back here (salvage, ``session_lost_and_found``, a moved home): boot restores it.

    A trail nothing removes kept a live receipt out of ``local_receipt_ids`` FOREVER: the row was
    here, the receipt was here, and no start ever selected it — a silent permanent divergence, with
    no line in the log to notice it by. The heal must see the row and drop the trail.
    """
    import json
    from hermes_state_local import ELSEWHERE_PREFIX
    from gateway.session_local_recovery import local_receipt_ids

    first = await authority_for()
    sid = _create(first, 'split').session_id
    row = first.db.get_session(sid)
    _orphan(first, sid)

    with _profile_store(first.db.db_path.parent, 'other-profile') as other:
        _move_row(other, row)
        second = await authority_for('second')
        assert second.db.get_meta(ELSEWHERE_PREFIX + sid) is not None
        assert sid not in local_receipt_ids(second), 'boot skips a receipt whose row is elsewhere'

        # The row comes back to THIS store — the salvage path writes the same id.
        _reinsert_row(second, row)
        assert second.db.get_session(sid) is not None

        caplog.clear()
        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            third = await authority_for('third')
        assert third.db.get_meta(ELSEWHERE_PREFIX + sid) is None, 'the trail must not outlive the split'
        assert third.db.get_meta(POLICY_PREFIX + sid) is not None, 'the receipt is still the pointer'
        assert not [r for r in caplog.records if 'retired the orphaned receipt' in r.getMessage()]
        assert sid in local_receipt_ids(third), 'boot selects it again'
        assert sid in third.sessions, 'and restores the session'

        # Idempotent: a fourth start has nothing to drop and says nothing about it.
        caplog.clear()
        with caplog.at_level(logging.INFO, logger='gateway.session_local_recovery'):
            fourth = await authority_for('fourth')
        assert not [r for r in caplog.records if sid in r.getMessage()]
        assert fourth.db.get_meta(ELSEWHERE_PREFIX + sid) is None
        assert sid in fourth.sessions


@pytest.mark.asyncio
@pytest.mark.parametrize('keep', ['admission', 'close'])
async def test_a_keep_alive_receipt_is_restored_even_with_an_elsewhere_trail(authority_for, keep):
    """D1: a stored close (or unsettled input) outranks a trail written while the row was elsewhere.

    The trail recorded where the row was when some earlier boot looked; the keep-alive branches say
    the receipt must be restored HERE regardless. ANDing the trail after ``_keep_alive_sql`` cancelled
    that contract: ``queued``/``unknown``/``close`` were selected without a trail and dropped with one.
    """
    import json
    from hermes_state_local import ELSEWHERE_PREFIX
    from gateway.session_local_recovery import local_receipt_ids

    first = await authority_for()
    sid = _create(first, 'split').session_id
    row = first.db.get_session(sid)
    _orphan(first, sid)

    with _profile_store(first.db.db_path.parent, 'other-profile') as other:
        _move_row(other, row)
        await authority_for('second')          # writes the elsewhere trail (no keep-alive yet)
        assert first.db.get_meta(ELSEWHERE_PREFIX + sid) is not None

        # The receipt then becomes boot's to restore HERE (an admitted turn, a viewer's close), and
        # the row leaves the foreign store: nothing holds it now.
        if keep == 'admission':
            _admit(first, sid, 'queued')
        else:
            _store_close(first, sid)

        def drop(conn):
            conn.execute('DELETE FROM messages WHERE session_id=?', (sid,))
            conn.execute('DELETE FROM sessions WHERE id=?', (sid,))
        other._execute_write(drop)
        assert other.get_session(sid) is None

        third = await authority_for('third')
        assert third.db.get_meta(ELSEWHERE_PREFIX + sid) is not None, 'the trail still tells the truth'
        assert sid in local_receipt_ids(third), 'a kept receipt is restored whatever the trail says'
        assert third.db.get_meta(POLICY_PREFIX + sid) is not None
        assert third.db.get_meta(ORPHANED_PREFIX + sid) is None
