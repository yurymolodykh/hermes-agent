"""Restore only private, profile-bound local policy into the existing authority."""
import asyncio
import json
import logging
from pathlib import Path

from gateway.config import Platform
from gateway.session import SessionEntry, SessionSource
from gateway.session_contract import SessionRef
from hermes_state_keys import local_identity
from hermes_state_local import POLICY_PREFIX, _policy_target, local_receipt
from hermes_state_runtime import RuntimeStoreError, list_session_admissions


def local_adapter_map(authority):
    """The adapter map a LOCAL session of *authority* lives in: ``runner.adapters`` for the launch
    profile, ``runner._profile_adapters[name]`` for a served secondary (its routed home, so
    ``_adapter_for_source`` / ``_adapters_for_profile`` resolve the right transport)."""
    runner = authority.runner
    registry = getattr(runner, 'session_authorities', None)
    name = registry.profile_name(authority) if registry is not None else None
    if name is None:
        return runner.adapters
    profile_adapters = getattr(runner, '_profile_adapters', None)
    if profile_adapters is None:
        profile_adapters = runner._profile_adapters = {}
    return profile_adapters.setdefault(name, {})


def local_adapter(authority):
    """The LOCAL adapter *authority*'s local sessions, and the conversations its chats moved past
    (gateway/session_detached.py), deliver through: created on first use."""
    adapters = local_adapter_map(authority)
    if (adapter := adapters.get(Platform.LOCAL)) is None:
        from gateway.session_local import LocalSessionAdapter
        adapter = adapters[Platform.LOCAL] = LocalSessionAdapter(authority)
    return adapter


def local_source(authority, chat_id, user_id):
    """LOCAL SessionSource for a session owned by *authority*. A served secondary's local sessions
    carry its profile so ``build_session_key`` namespaces them (``agent:<name>:local:...``) and the
    SessionStore writes their rows to that profile's ``state.db``, not the launch store."""
    source = SessionSource(platform=Platform.LOCAL, chat_id=chat_id, user_id=user_id, chat_type='dm')
    registry = getattr(authority.runner, 'session_authorities', None)
    name = registry.profile_name(authority) if registry is not None else None
    if name is not None:
        source.profile = name
    return source


def _refused_check(exc):
    """``<reason or error> [field=… detail=…] at <function>:<line>``: where a receipt check raised,
    and why, followed through every chained ``__cause__`` (``restore_policy`` and ``local_receipt``
    wrap the check that failed into a bare ``storage_unavailable``). The refusal's ``field`` and
    ``detail`` are what tell an absent receipt from an unreadable one; without them the log line
    read ``storage_unavailable at local_receipt:394`` for both."""
    import traceback
    frames = traceback.extract_tb(exc.__traceback__)
    cause = exc.reason if isinstance(exc, RuntimeStoreError) else f'{type(exc).__name__}: {exc}'
    if isinstance(exc, RuntimeStoreError):
        if getattr(exc, 'field', None):
            cause += f' field={exc.field}'
        if getattr(exc, 'detail', None):
            cause += f' detail={exc.detail}'
    where = f' at {frames[-1].name}:{frames[-1].lineno}' if frames else ''
    chained = f', caused by {_refused_check(exc.__cause__)}' if exc.__cause__ is not None else ''
    return f'{cause}{where}{chained}'


class _ReceiptRefused(RuntimeStoreError):
    """A refused receipt ``restore_local_session`` already logged with its failing check."""


class _CatchUpPending(RuntimeStoreError):
    """The receipt's compression catch-up is committing in a worker; this restore is refused."""


def _with_untracked_compression(authority, sid, receipt):
    """*receipt*, after recording compression steps an older build published past its tip (#140060).

    The catch-up writes, so it never runs on the owner loop: a contended writer there would stall every
    profile the loop serves. The async restore paths commit it in a worker first
    (``session_local_adoption``); a sync restore on the loop that still finds it hands it to a tracked
    worker, which publishes the session once it commits, and refuses this read.
    """
    from hermes_state_local_lineage import adopt_untracked_compression, adoptable_compression
    with authority.db._read_ctx() as conn:
        if adoptable_compression(conn, receipt) is None:
            return receipt
    from gateway.session_local_adoption import on_owner_loop, schedule_adoption
    if on_owner_loop():
        schedule_adoption(authority, sid, receipt)
        raise _CatchUpPending('storage_unavailable')
    adopt_untracked_compression(authority.db, epoch=authority.epoch, session_id=sid, expected=receipt)
    return local_receipt(authority.db, sid)


def _checked_entry(authority, receipt, source, route):
    """*receipt*'s entry, once its route, origin and stored identity are this authority's."""
    if receipt['route'] != route:
        raise ValueError('route mismatch')
    entry = SessionEntry.from_dict(receipt['entry'])
    # Older local receipts omitted the served profile from the origin. The receipt's
    # route already matched this authority; fill only that absent field,
    # never accept an explicitly different profile or change the durable route.
    if 'profile' not in receipt['entry']['origin']:
        entry.origin.profile = source.profile
    if (entry.session_key != route
            or entry.origin.to_dict() != source.to_dict()):
        raise ValueError('entry mismatch')
    row = authority.db.get_session(entry.session_id)
    if row is None:
        # Two different cases, two different consequences: no row at all means the receipt outlived
        # its row (a store split, a moved profile home), which boot heals once
        # (``release_orphaned_receipts``); a row that exists but names another route/chat/user is a
        # repointed session, which ``release_handed_off_receipts`` retires. Reporting both as
        # "stored identity mismatch" made the log line useless and hid the missing row (#t_f4c494b3).
        raise ValueError('stored row missing')
    if (row['session_key'], row['chat_id'], row['user_id']) != (route, source.chat_id, source.user_id):
        raise ValueError('stored identity mismatch')
    return entry


def owned_receipt(authority, sid):
    """*sid*'s stored receipt with its LOCAL source, route and entry, once all are this owner's.

    The receipt's ``profile_id`` is the home path that minted it, kept as stored: the session id
    hashes it (``local_identity``; a legacy-adopted receipt is bound by its route alone), so a
    store that moved with its profile (another machine, a moved home) still owns its rows. Its
    owner is this store; the route namespace binds the profile."""
    receipt = local_receipt(authority.db, sid)
    chat_id = (receipt['legacy_session_id'] if 'legacy_session_id' in receipt else
               local_identity(receipt['profile_id'], receipt['principal_id'], receipt['request_id']))
    if receipt['session_id'] != sid or sid != chat_id:
        raise ValueError('identity mismatch')
    source = local_source(authority, chat_id, receipt['principal_id'])
    route = authority.runner.session_store._generate_session_key(source)
    return receipt, source, route, _checked_entry(authority, receipt, source, route)


def restorable_receipt(authority, sid):
    """*sid*'s receipt and entry once ``restore_local_session``'s checks on the stored receipt pass,
    judged read-only: ``owned_receipt`` plus the stored policy and lineage. A compression catch-up
    still to adopt is judged as the restore would commit it (``with_adopted_compression``)."""
    from gateway.session_policy import restore_policy
    from hermes_state_local_lineage import adoptable_compression, validate_local_lineage, with_adopted_compression
    receipt, source, route, entry = owned_receipt(authority, sid)
    restore_policy(receipt['policy'])
    with authority.db._read_ctx() as conn:
        adoptable = adoptable_compression(conn, receipt)
        if adoptable is not None:
            receipt = with_adopted_compression(receipt, adoptable[0])
        validate_local_lineage(conn, receipt)
    # Outside the read: _checked_entry reads the stored row itself (a writer-fallback read holds the lock).
    return receipt, (entry if adoptable is None else _checked_entry(authority, receipt, source, route))


def unused_session(conn, session_id):
    """*session_id* holds nothing: no transcript, ledger rows or children (what the SessionStore's
    stale-route heal, #54878, mints as a route's replacement before any turn runs on it)."""
    return conn.execute(
        'SELECT 1 FROM messages WHERE session_id=? UNION ALL SELECT 1 FROM session_admissions '
        'WHERE target_session_id=? UNION ALL SELECT 1 FROM worker_executions WHERE session_id=? '
        'UNION ALL SELECT 1 FROM sessions WHERE parent_session_id=? LIMIT 1',
        (session_id, session_id, session_id, session_id)).fetchone() is None


def _stray_route_target(authority, receipt, session_id):
    """*session_id* is a replacement the SessionStore's stale-route self-heal minted on this local
    route before #140642: outside the receipt's lineage, never admitted, no transcript. The receipt
    is the route's truth, so restoring it drops that entry instead of refusing the conversation
    forever (``admission_conflict`` on every resume). Anything with history or ledger rows still
    refuses: it is not provably a stray."""
    if not session_id or session_id in receipt.get('lineage', [receipt['session_id']]):
        return False
    with authority.db._read_ctx() as conn:
        if not unused_session(conn, session_id):
            return False
    logging.getLogger(__name__).warning(
        'Local route for %s named an empty replacement %s outside its lineage; restoring the receipt target',
        receipt['session_id'], session_id)
    return True


def restore_local_session(authority, sid):
    from gateway.session_authority import LiveSession
    from gateway.session_local import LocalSessionAdapter
    from gateway.session_policy import restore_policy
    try:
        # The catch-up writes, so the receipt as stored must already be this owner's (#140060).
        receipt, source, route, entry = owned_receipt(authority, sid)
        chat_id, store = source.chat_id, authority.runner.session_store
        adopted = _with_untracked_compression(authority, sid, receipt)
        policy = restore_policy(adopted['policy'])
        if adopted is not receipt:  # re-read after a catch-up: check the copy that will be served
            receipt, entry = adopted, _checked_entry(authority, adopted, source, route)
        target = entry.session_id
        from hermes_state_local_lineage import validate_local_lineage
        with authority.db._read_ctx() as conn:
            validate_local_lineage(conn, receipt)
    except _CatchUpPending:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        # The client only sees the bounded code: gateway.log names the check that refused (#140099).
        logging.getLogger(__name__).warning('Local session %s receipt refused: %s', sid, _refused_check(exc))
        if isinstance(exc, RuntimeStoreError):
            raise _ReceiptRefused(exc.reason, field=exc.field, detail=exc.detail) from exc
        raise _ReceiptRefused('storage_unavailable') from exc
    adapter = local_adapter(authority)
    if not isinstance(adapter, LocalSessionAdapter) or adapter.authority is not authority:
        raise RuntimeStoreError('runtime_draining')
    live = authority.sessions.get(sid)
    from gateway.session_history_mount import is_history_mount
    if live is None or is_history_mount(live):
        source = adapter.kept_source(source)
        with store._lock:
            store._ensure_loaded_locked()
            current = store._entries.get(route)
            if current is not None and current.session_id != target:
                if not _stray_route_target(authority, receipt, current.session_id):
                    raise RuntimeStoreError('admission_conflict')
                current = None
            # The receipt is the creation copy; a persisted entry for the same target keeps the
            # route's explicit ``/yolo`` toggle (an OFF over a ``--yolo`` launch must survive a
            # cold restore). An untoggled entry stays None and keeps following the launch policy.
            if current is not None:
                entry.yolo = current.yolo
            entry.origin = source
            store._entries[route] = entry
        adapter.policies[chat_id] = policy
        if live is None:
            authority.sessions[sid] = LiveSession(source, route)
            authority.retired_local.discard(sid)  # back in memory (session_retirement)
        else:
            # A read-only view opened before the adoption (a metadata read, another viewer) becomes the
            # adopted conversation in place, so its viewers keep their subscriptions (as restore_api_session).
            live.source, live.route = source, route
        adapter.register_source(source)
    elif (not adapter.authorize_source(live.source)
          or live.source.to_dict() != source.to_dict()
          or adapter.policies.get(chat_id) != policy):
        raise RuntimeStoreError('storage_unavailable')
    elif _route_already_restored(store, route, target, receipt.get('lineage', [sid])):
        pass  # every claim of a live session lands here: no write, so no wait on the store lock
    else:
        with store._lock:
            current = store._entry_locked(route)
            if current is None:
                # A route the loaded store cannot see (an older release's scope, a pruned row) is the
                # receipt's to rebuild, as on a cold restore: refusing wedges every claim until a restart.
                entry.origin = source
                store._entries[route] = entry
            elif (current.session_id not in receipt.get('lineage', [sid])
                    and not _stray_route_target(authority, receipt, current.session_id)):
                raise RuntimeStoreError('admission_conflict')
            else:
                current.session_id = target
    return SessionRef(authority.profile_id, sid)


def _route_already_restored(store, route, target, lineage):
    """The loaded route already names *target*, a lineage member: the locked branch would only
    re-assign the same id. Read without ``store._lock`` (one dict lookup, atomic under the GIL),
    because worker threads hold that lock across state.db writes and the restore runs on the loop.
    Any other shape takes the lock and is re-checked there."""
    current = store._entries.get(route)
    return current is not None and current.session_id == target and target in lineage


def transcript_target(authority, ref):
    """The current physical transcript of logical *ref* (a local receipt's entry, else the tip)."""
    live = authority.sessions[ref.session_id]
    if live.source is not None and live.source.platform == Platform.LOCAL:
        restore_local_session(authority, ref.session_id)
        return local_receipt(authority.db, ref.session_id)['entry']['session_id']
    return authority.physical_target(ref)


# A resume reply's rows reach Ink twice (``messages`` and ``display_messages``). Archived rows are display-only
# and fill only what the live rows leave of this budget, so they keep the reply well under the gateway clients'
# 8 MiB WebSocket frame cap (``hermes_cli/gateway_client.py``) and never push a reply main could send past it.
# Live rows are never dropped.
RESUME_HISTORY_BYTES = 3 * 1024 * 1024


def display_rows(db, target):
    """``(live row ids, display rows, truncated)`` of physical *target*, the live ids read first
    (``local_history``'s fence). The display rows are the compression lineage as main's resume and the
    REST transcript show it: every live row, and the newest compaction-archived rows that fit what the
    live rows leave of ``RESUME_HISTORY_BYTES`` (``truncated`` when older ones were left out). A lineage
    over the resume cap shows only the live rows."""
    from hermes_state import SessionResumeTooLargeError
    live_rows = db.get_messages_as_conversation(target, include_row_ids=True)
    live = {row['_row_id'] for row in live_rows}
    try:
        db.assert_resume_safe(target)
    except SessionResumeTooLargeError:
        return live, [], False
    kept, truncated = _fit_archive(live_rows, db.get_messages_as_conversation(
        target, include_ancestors=True, include_compacted=True, include_row_ids=True))
    return live, kept, truncated


def _fit_archive(live_rows, display):
    """``(display rows kept, truncated)``: every live row of *display*, and its newest archived rows that fit
    what *live_rows* leave of ``RESUME_HISTORY_BYTES``."""
    live = {row['_row_id'] for row in live_rows}
    kept, used, truncated = [], sum(len(json.dumps(row, default=str)) for row in live_rows), False
    for row in reversed(display):
        if row['_row_id'] not in live:
            used += len(json.dumps(row, default=str))
            truncated = truncated or used > RESUME_HISTORY_BYTES
            if truncated:
                continue
        kept.append(row)
    return kept[::-1], truncated


async def prepare_history(authority, ref):
    """``local_history``'s lineage read, off the owner loop; the locked part re-reads only the live tip."""
    target = transcript_target(authority, ref)
    return target, await asyncio.to_thread(display_rows, authority.db, target)


def omitted_history_state(db, target):
    """``(todo_state, message_count)`` of a resume that omits its transcript: the physical *target*'s stored
    count and its todo plan. Skips the display-row lineage read; the todo lookup still walks the lineage's
    todo rows (removed ones included, so an undone plan stays gone)."""
    from tui_gateway.tool_progress import _todo_state_from_db
    row = db.get_session(target)
    if row is None:  # deleted since the attach resolved it
        raise RuntimeStoreError('not_found')
    return _todo_state_from_db(db, target), int(row.get('message_count') or 0)


def _merge_live_in_stored_order(display, live):
    """The live rows in stored (``row_id``) order, each archived display row placed before the live
    row it preceded in display order.

    Display deduplication keeps a carried message at its FIRST copy's position, so after a rotated
    compression the copied tail sits before the new summary. Clients take the live rows of a resume
    as the transcript (the CLI's ``conversation_history``, ``/undo``'s prefix, rollback, ACP replay),
    so the live subsequence must be the stored one; archived rows only anchor between live rows."""
    current = {row['_row_id'] for row in live}
    groups, pending, shown = [], [], 0
    for row in display:
        if row['_row_id'] in current:
            groups.append(pending)
            pending, shown = [], shown + 1
        else:
            pending.append({**row, 'archived': True})
    shown_ids = {row['_row_id'] for row in display} & current
    rows, seen = [], 0
    for row in sorted(live, key=lambda r: r['_row_id']):
        if row['_row_id'] in shown_ids:
            rows.extend(groups[seen])
            seen += 1
        rows.append(row)
    return rows + pending


def local_history(authority, ref, prepared=None):
    """Display history of logical *ref*: every stored row the user saw, in display order.

    A row outside the current physical transcript's active set (summarized away by a compression)
    carries ``archived: true``: it is shown, never live, so no undo, retry or rewind may target it.
    The rows without it are exactly the live transcript's, so a client choosing among live rows sees
    what it saw before. That includes a micro-compaction merge (``display_metadata.model_only``): its
    originals are the archived rows renderers show, so renderers skip the merge itself.

    Each row carries its durable ``messages.id`` as ``row_id`` (the ``TranscriptMessage`` field
    Desktop hydration and the legacy ``session.history`` already use): a ``session.mutate`` rewind
    addresses its ``target_message_id`` by it, so a snapshot without it leaves no way to undo/retry.
    *prepared* (``prepare_history``) is kept while every row it read as live still is; a rewind or
    compaction since then re-reads the lineage here. When the byte budget left older archived rows out
    (``display_rows``), the first row carries ``archived_truncated: true``.
    """
    db = authority.db
    target = transcript_target(authority, ref)
    read_live, display, truncated = (prepared[1] if prepared is not None and prepared[0] == target
                                     else display_rows(db, target))
    live = db.get_messages_as_conversation(target, include_row_ids=True)
    live_ids = {row['_row_id'] for row in live}
    if not read_live <= live_ids:
        read_live, display, truncated = display_rows(db, target)
        live = db.get_messages_as_conversation(target, include_row_ids=True)
    elif live_ids - read_live:
        # Rows appended since the prepare count against the archive budget too (no lineage re-read).
        display, cut = _fit_archive(live, display)
        truncated = truncated or cut
    rows = [{**{k: v for k, v in row.items() if k != '_row_id'}, 'row_id': row['_row_id']}
            for row in _merge_live_in_stored_order(display, live)]
    if truncated and rows:
        rows[0]['archived_truncated'] = True  # earlier archived history was left out (the byte budget)
    return rows


def reopen_local_session(authority, ref):
    """The first admitted turn makes a finalized local session live again (#85303).

    Mounting (``session.resume``) is a read and leaves ``ended_at``/``end_reason`` alone; the drain
    calls this after the turn's local preflight, before execution routes it. A TUI shutdown / WS
    disconnect / idle eviction stamps ``end_reason`` on the physical row. ``SessionStore`` reads any
    stamped row as a stale route (#54878) and, since those reasons are not recoverable, answers the
    turn with a FRESH session — the client keeps waiting on an id that never emits again. The classic
    surfaces clear the stamp on the first real turn (tui_gateway ``_reopen_if_finalized``); the
    authority must too. Only the lineage tip is reopened: a
    compression parent or reset predecessor is never the physical target.
    """
    live = authority.sessions.get(ref.session_id)
    if live is None or live.source is None or live.source.platform != Platform.LOCAL:
        return
    target = local_receipt(authority.db, ref.session_id)['entry']['session_id']
    row = authority.db.get_session(target)
    if row is not None and row.get('end_reason') is not None:
        authority.db.reopen_session(target)


def reset_local_session(store, old_entry, session_id, now, display_name):
    from hermes_state_local_lineage import reset_local_target
    entry = SessionEntry(old_entry.session_key, session_id, now, now,
        origin=old_entry.origin, platform=old_entry.platform, chat_type=old_entry.chat_type,
        display_name=display_name if display_name is not None else old_entry.display_name,
        is_fresh_reset=True)
    db = store._db_for_key(old_entry.session_key)
    epochs = getattr(store, '_local_authority_epochs', None) or {}
    epoch = epochs.get(Path(db.db_path).resolve(), store._local_authority_epoch) if db is not None else store._local_authority_epoch
    reset_local_target(db, epoch=epoch,
                       parent_session_id=old_entry.session_id, entry=entry.to_dict())
    store._entries[old_entry.session_key] = entry
    return entry


#: Admission statuses of input that has not settled: boot must restore such a receipt (its turn is
#: about to be replayed), so the heal must never retire it (``_keep_alive_sql``).
_PENDING_ADMISSION_STATUSES = ('queued', 'started', 'unknown')


def _keep_alive_sql(owner_expr):
    """SQL predicate true when the receipt of *owner_expr* must be KEPT by boot instead of healed
    away: its admitted input has not settled, or a viewer close is stored for it — the two cases where
    the row's absence means "restore it", not "it is gone". Defined ONCE and pasted into both
    ``_BOOT_RECEIPTS_SQL`` and ``release_orphaned_receipts``: written out twice, the heal's copy fell
    behind the boot's and retired exactly the receipts boot was restoring (#t_f4c494b3 D2).

    *owner_expr* is an SQL scalar: a bound parameter for the heal, ``substr(m.key, ?)`` for boot. It
    is referenced once (inside the derived table) so no caller has to bind it twice; the prefixes are
    inlined as literals, so the predicate takes exactly the markers *owner_expr* itself carries."""
    from gateway.session_viewer_close import CLOSE_PREFIX
    statuses = ','.join(repr(status) for status in _PENDING_ADMISSION_STATUSES)
    close = "'" + CLOSE_PREFIX.replace("'", "''") + "'"
    return (f"(SELECT 1 FROM (SELECT {owner_expr} AS owner) o WHERE "
            f"EXISTS (SELECT 1 FROM session_admissions a WHERE a.target_session_id = o.owner "
            f"AND a.status IN ({statuses})) "
            f"OR EXISTS (SELECT 1 FROM state_meta c WHERE c.key = {close} || o.owner))")


# The receipts boot restores: an open row (or one compressed away, for its catch-up), unsettled input
# or a stored close. An ended session keeps its receipt and stays resumable; ``authorize`` restores it
# on first touch, so the live registry no longer grows with every session ever opened (#143547 LC-36).
# ``s.id IS NOT NULL`` is load-bearing: without a row the LEFT JOIN yields NULL ``ended_at``, which
# reads as "open" and re-selected an orphaned receipt on every boot, forever (#t_f4c494b3). Such a
# receipt is healed once, by ``release_orphaned_receipts``. An UNREADABLE receipt stays selected: it
# names no row to check, and its one-per-restore warning is the only diagnosis it has (#140099).
# Both keep-alive branches come from ``_keep_alive_sql`` so the heal cannot undo them (D2).
# A receipt whose row lives in ANOTHER store is not restorable HERE (#t_66159792): it is kept (its
# transcript is alive) and gets an ``ELSEWHERE_PREFIX`` trail recording WHERE the row is, so an
# operator can find it instead of reading "not in this store" forever. The trail needs no boot
# clause of its own: the OR above already excludes a receipt with no row here (``s.id IS NOT NULL``)
# unless it is unreadable or keep-alive — and those two must be selected whatever a previous boot
# recorded. An ``AND NOT EXISTS (trail)`` here was dead code (ablation: no test could tell it apart)
# while it still bound two markers on the hot boot path, so it is gone (D5, review round 2).
# ``release_orphaned_receipts`` clears the trail when the row is found in THIS store again and writes
# it when the row is found elsewhere; both branches live in that one writer.
_BOOT_RECEIPTS_SQL = (
    "SELECT m.key FROM state_meta m LEFT JOIN sessions s "
    "ON s.id = CASE WHEN json_valid(m.value) THEN json_extract(m.value, '$.entry.session_id') END "
    "WHERE m.key LIKE ? AND (NOT json_valid(m.value) "
    "OR (s.id IS NOT NULL AND (s.ended_at IS NULL OR s.end_reason = 'compression')) "
    f"OR {_keep_alive_sql('substr(m.key, ?)')})")


def restore_completion_route(runner, session_key):
    """Background work that outlived its local session reports after a restart: boot left that ended
    session unrestored, so restore it first, as ``authorize`` does on a viewer's first touch, and its
    completion is noted on it as before. Anything else is left to the delivery's own checks.

    The restore here is best-effort, but it returns the store's refusal instead of only logging it:
    a caller with no fallback (a wake handed to a local adapter that cannot run a turn) must be able
    to tell "this store holds no such session" from "try again later" and bound itself.
    """
    from gateway.run import _parse_session_key
    from gateway.session_authorities import active_authority
    authority, parsed = active_authority(runner), _parse_session_key(session_key) or {}
    if authority is None or parsed.get('platform') != Platform.LOCAL.value or parsed['chat_id'] in authority.sessions:
        return None
    try:
        restore_local_session(authority, parsed['chat_id'])
    except RuntimeStoreError as exc:
        return exc
    return None


def release_handed_off_receipts(db, *, epoch):
    """Boot heal for #143286: an older build's ``/handoff`` (or a platform ``/resume``) moved a local
    session onto a messaging lane but kept its local receipt, so every open, pin or rename refused it
    (``stored identity mismatch``) and its title never resolved. Retire each such receipt, so the row
    restores from its route like any other platform session, and move the rest of its conversation
    there with it (``hand_off_conversations``). Only receipts whose CURRENT target a messaging lane
    now holds: any other refused receipt stays as it is, logged when it is touched."""
    from gateway.session_route_recovery import _messaging_platform
    from hermes_state_local import hand_off_conversations, moved_receipts
    from hermes_state_runtime import _epoch

    def write(conn):
        _epoch(conn, epoch)
        moved = {owner: (target, source) for owner, (target, source) in moved_receipts(conn).items()
                 if _messaging_platform(source) is not None}
        return hand_off_conversations(conn, moved)
    for owner, (target, source) in db._execute_write(write).items():
        logging.getLogger(__name__).info(
            'Local session %s was handed off to %s (row %s); released its local receipt', owner, source, target)


def _sibling_stores(db_path):
    """Every OTHER ``state.db`` under the same hermes root as *db_path*: the root store and each
    profile's — the set one multiplexed gateway serves. A store outside that layout (an ad-hoc path,
    a test temp dir) has no siblings, so the heal keeps its old, local-only verdict.

    Layout: ``<root>/state.db`` and ``<root>/profiles/<name>/state.db``. A profile store finds its
    root through ``profiles/``; the launch store's root is its own directory."""
    path = Path(db_path).resolve()
    if path.name != 'state.db':
        return []
    parent = path.parent
    # ``<root>/profiles/<name>/state.db`` → root is up two levels; ``<root>/state.db`` → its own dir.
    root = parent.parent.parent if parent.parent.name == 'profiles' else parent
    candidates = []
    root_store = root / 'state.db'
    if root_store != path and root_store.is_file():
        candidates.append(root_store)
    profiles_dir = root / 'profiles'
    if profiles_dir.is_dir():
        try:
            for entry in sorted(profiles_dir.iterdir()):
                candidate = entry / 'state.db'
                if candidate != path and entry.is_dir() and candidate.is_file():
                    candidates.append(candidate)
        except OSError:
            pass
    return candidates


_UNKNOWN = object()


def _store_holding_row(db_path, target):
    """The sibling store whose ``sessions`` table holds *target*, None if no sibling has it, or
    ``_UNKNOWN`` when some sibling could not be read at all.

    The two negative answers are not interchangeable: "no store has this row" retires the receipt,
    so it must never be the answer when the evidence is incomplete. A store that fails to open
    leaves us unable to say where the row is — the caller then keeps the receipt (the row may well
    be alive there) instead of deleting the only pointer to it.

    A store whose ``sessions`` table is absent is a different case: it cannot hold a row at all, so
    its answer is a PROVEN "no" and it must not make the whole scan inconclusive (#t_66159792 D4).
    """
    import sqlite3
    from contextlib import closing
    from hermes_state_holders import read_only_db_uri
    unreadable = False
    for candidate in _sibling_stores(db_path):
        try:
            with closing(sqlite3.connect(read_only_db_uri(candidate), uri=True, timeout=1.0)) as conn:
                if conn.execute('SELECT 1 FROM sessions WHERE id=?', (target,)).fetchone():
                    return candidate
        except sqlite3.Error as exc:
            if 'no such table: sessions' in str(exc):
                # A store WITHOUT a ``sessions`` table cannot hold a row: its answer is a PROVEN
                # "no", not incomplete evidence (#t_66159792 D4). The live tree always carries
                # such siblings — ``profiles/default/state.db`` (0 bytes) and
                # ``profiles/01-testuser/state.db`` (hosted_rooms* only) — and counting them as
                # unreadable made EVERY receipt of the launch store immortal: kept, no trail, no
                # log line, true orphans never healed. A 0-byte file lands here too: SQLite opens
                # an empty db fine and the first query is what reports the missing table.
                continue
            unreadable = True
    return _UNKNOWN if unreadable else None


def release_orphaned_receipts(db, *, epoch):
    """Boot heal for #t_f4c494b3: a local receipt whose target row is in NO store this authority
    serves — the receipt outlived its row (a store split across profile homes, a moved home). Every
    boot re-selected it (a LEFT JOIN's NULL ``ended_at`` read as "open"), ``restore_local_session``
    refused it as ``stored identity mismatch`` and nothing retired it: one warning per boot, forever.

    Nothing is deleted silently: the transcript is gone from THIS store, so the session cannot be
    restored here, and the receipt is the only thing left that names it. It is retired once, and the
    retirement leaves a durable, readable trail (``ORPHANED_PREFIX``: sid, target, former route and
    the store that held the receipt) instead of an unbounded warning loop. Idempotent: a healed
    receipt is gone, so the next boot writes nothing. A receipt whose row exists is untouched.

    A receipt whose row is absent HERE but present in ANOTHER store under the same hermes root is
    NOT retired (#t_66159792): the row is alive, this store simply is not its home, and deleting the
    only pointer to a live transcript is not this heal's to do. It is left in place and a trail
    (``ELSEWHERE_PREFIX``: sid, target, route, both stores) records where the row actually lives.
    That trail is NOT permanent: as soon as the row is found in THIS store again (a salvage, a moved
    home, ``session_lost_and_found``), it is dropped here so boot selects and restores the receipt
    again. A trail nothing cleared was a receipt boot could never see again — a silent, permanent
    divergence (review round 1, D1).
    """
    from hermes_state_local import ELSEWHERE_PREFIX, ORPHANED_PREFIX
    from hermes_state_runtime import _epoch

    def write(conn):
        # The whole decision runs INSIDE the writer's BEGIN IMMEDIATE transaction, not from a snapshot
        # taken before it: read-then-DELETE across two contexts left a window in which a concurrent
        # process (or a re-mounted route) inserts the row this heal had just found missing, and the
        # DELETE below then retired a receipt for a session that exists — a false ``row_missing``
        # trail on a live session (#t_f4c494b3 D1). Inside one transaction the row set cannot move:
        # SQLite serialises the readers of this writer connection against every other writer's commit.
        # (The cheaper-looking alternative — keep the snapshot and add ``AND NOT EXISTS (SELECT 1 FROM
        # sessions WHERE id=?)`` to the DELETE — still writes the trail row for a target that turned
        # live between the two statements, so the heal would announce a retirement it did not make.)
        _epoch(conn, epoch)
        healed, elsewhere, restored = [], [], []
        for key, value in conn.execute('SELECT key,value FROM state_meta WHERE key GLOB ?',
                                       (POLICY_PREFIX + '*',)).fetchall():
            target = _policy_target(value)
            if not target:
                continue
            owner = key[len(POLICY_PREFIX):]
            if conn.execute('SELECT 1 FROM sessions WHERE id=?', (target,)).fetchone():
                # The row is back in THIS store (a salvage or ``session_lost_and_found`` write, a moved
                # home): the ``elsewhere`` trail was true when it was written and is false now. A trail
                # nothing clears would keep a live receipt invisible to boot forever, so it is removed
                # here — this branch is the only writer of that key (#t_66159792 D1).
                if conn.execute('DELETE FROM state_meta WHERE key=?',
                                (ELSEWHERE_PREFIX + owner,)).rowcount:
                    restored.append((owner, target))
                continue
            if conn.execute('SELECT 1 WHERE ' + _keep_alive_sql('?'), (owner,)).fetchone():
                # Boot's own keep-alive branches (unsettled admission, stored close): the row's
                # absence means "restore it", not "it is gone" (#t_f4c494b3 D2).
                continue
            try:
                receipt = json.loads(value)
            except (TypeError, ValueError):
                continue  # unreadable: its own reads already refuse it as storage_unavailable
            home = _store_holding_row(db.db_path, target)
            if home is not None:
                if home is _UNKNOWN:
                    # Some sibling could not be read: we cannot say the row is gone, so we cannot
                    # retire the receipt. Kept, no trail (nothing specific to record yet).
                    continue
                trail = json.dumps({'session_id': owner, 'target': target, 'route': receipt.get('route'),
                                    'profile_id': receipt.get('profile_id'), 'store': str(db.db_path),
                                    'row_store': str(home), 'reason': 'row_elsewhere'},
                                   ensure_ascii=False, sort_keys=True)
                stored = conn.execute('SELECT value FROM state_meta WHERE key=?',
                                      (ELSEWHERE_PREFIX + owner,)).fetchone()
                if stored is None or stored[0] != trail:
                    conn.execute('INSERT OR REPLACE INTO state_meta (key, value) VALUES (?, ?)',
                                 (ELSEWHERE_PREFIX + owner, trail))
                    elsewhere.append((owner, target, home))
                continue
            conn.execute('DELETE FROM state_meta WHERE key=?', (key,))
            conn.execute('INSERT OR REPLACE INTO state_meta (key, value) VALUES (?, ?)', (
                ORPHANED_PREFIX + owner,
                json.dumps({'session_id': owner, 'target': target, 'route': receipt.get('route'),
                            'profile_id': receipt.get('profile_id'), 'store': str(db.db_path),
                            'reason': 'row_missing'}, ensure_ascii=False, sort_keys=True)))
            healed.append((owner, target))
        return healed, elsewhere, restored

    healed, elsewhere, restored = db._execute_write(write)
    for owner, target in restored:
        logging.getLogger(__name__).info(
            'Local session %s: its row %s is back in this store (%s); dropped the row_elsewhere trail',
            owner, target, db.db_path)
    for owner, target, home in elsewhere:
        logging.getLogger(__name__).info(
            'Local session %s: its row %s is not in this store (%s) but lives in %s; kept its receipt',
            owner, target, db.db_path, home)
    for owner, target in healed:
        logging.getLogger(__name__).info(
            'Local session %s: its row %s is not in this store (%s); retired the orphaned receipt once',
            owner, target, db.db_path)


def local_receipt_ids(authority):
    start = len(POLICY_PREFIX) + 1
    with authority.db._read_ctx() as conn:
        return [row[0][len(POLICY_PREFIX):] for row in conn.execute(
            _BOOT_RECEIPTS_SQL, (POLICY_PREFIX + '%', start))]


def recover_local_sessions(authority, *, schedule=False):
    orphans = []
    for sid in local_receipt_ids(authority):
        try:
            ref = restore_local_session(authority, sid)
            pending = list_session_admissions(authority.db, session_id=sid)
            if any(row['status'] == 'unknown' for row in pending):
                continue  # the drain pauses on it until its user's Discard
            if schedule and pending:
                authority._schedule(ref)
            orphans.append(sid)
        except (_ReceiptRefused, _CatchUpPending):
            continue  # logged: the check that refused it, or the catch-up handed to a worker
        except RuntimeStoreError as exc:
            logging.getLogger(__name__).warning('Local session %s paused: %s', sid, exc.reason)
    if schedule:
        # A last-viewer close the previous owner stopped before completing (#134889 LC-6b).
        from gateway.session_viewer_close import rearm_persisted_closes, settle_viewer_close
        from gateway.session_runtime_workers import track_mutation
        for sid in rearm_persisted_closes(authority):
            authority._schedule(SessionRef(authority.profile_id, sid))
            if any(row['status'] == 'unknown' for row in list_session_admissions(authority.db, session_id=sid)):
                # A hard-killed owner's turn: the drain pauses on it, so the close resolves it.
                track_mutation(authority, settle_viewer_close(authority, sid))
        from gateway.session_viewer_close import arm_startup_orphan_closes
        arm_startup_orphan_closes(authority, orphans)
