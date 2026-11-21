"""The session-turn lease survives a refresh that never ran.

Incident 2026-11-21: card runs died with ``Session turn lease could not be refreshed`` (exit 130)
when the refresher thread missed its deadline — host sleep, a wedged scheduler worker, a gateway
event loop stalled >10s. The old branch treated every exhausted-authority arrival as "another
writer took the row" and hard-interrupted the turn, so a missed tick cost the whole run and a
dispatcher retry.

The invariant: an expired authority is a QUESTION for the store, not an answer. Reclaim our own row
once and carry on when nobody else took it; a real successor still stops the turn; and the reclaim
never repeats (a second expiry is a real loss).
"""
import time
from types import SimpleNamespace

from agent.turn_facade_lease import LEASE_TTL_SECONDS, MAX_STREAM_STALE_SECONDS, DurableTurnLease


class _Db:
    """Store stand-in. ``acquires`` decides what a reclaim returns: the real store refuses when a
    live foreign holder owns the row."""

    def __init__(self, acquires=True, raises=None):
        self.acquires = acquires
        self.raises = raises
        self.acquire_calls = []

    def try_acquire_session_turn_lease(self, session_id, holder, **kwargs):
        self.acquire_calls.append((session_id, holder, kwargs))
        if self.raises is not None:
            raise self.raises
        return self.acquires


def _lease(db, *, deadline_offset=0.0):
    interrupts = []
    agent = SimpleNamespace(
        session_id="s1",
        _session_turn_lease_refresh_interval=60.0,
        interrupt=lambda message, **kw: interrupts.append(message),
    )
    lease = DurableTurnLease(agent, db, "s1", "holder-1")
    lease.turn_active = True
    lease._authority_deadline = time.time() + deadline_offset
    return lease, interrupts


def test_a_stalled_refresher_reclaims_its_own_row_instead_of_killing_the_turn():
    db = _Db(acquires=True)
    lease, interrupts = _lease(db, deadline_offset=-5.0)  # row just expired; nobody stalled us into a takeover

    result = lease._stop_on_exhausted_authority()

    assert result is None, "the turn must keep going, not be judged lost"
    assert interrupts == []
    assert db.acquire_calls and db.acquire_calls[0][0] == "s1" and db.acquire_calls[0][1] == "holder-1"
    assert lease._authority_deadline > time.time(), "the reclaimed row must carry a fresh deadline"


def test_a_real_successor_still_stops_the_turn():
    """The store refuses the reclaim when another holder owns a live row — a genuine loss."""
    db = _Db(acquires=False)
    lease, interrupts = _lease(db, deadline_offset=-5.0)

    assert lease._stop_on_exhausted_authority() is False
    assert len(interrupts) == 1 and "could not be refreshed" in interrupts[0]


def test_the_reclaim_is_attempted_once_not_in_a_loop():
    """A second expiry after a failed reclaim is a real loss, not another reason to poke the store."""
    db = _Db(acquires=False)
    lease, _ = _lease(db, deadline_offset=-5.0)

    lease._stop_on_exhausted_authority()
    lease._stop_on_exhausted_authority()

    assert len(db.acquire_calls) == 1


def test_a_stall_older_than_one_ttl_is_not_reclaimed():
    """Past one TTL beyond the deadline a free row says nothing about this turn being the live
    owner — the run was gone long enough that a successor could already have finished."""
    db = _Db(acquires=True)
    lease, interrupts = _lease(db, deadline_offset=-(LEASE_TTL_SECONDS + 30.0))

    assert lease._stop_on_exhausted_authority() is False
    assert db.acquire_calls == []
    assert len(interrupts) == 1


def test_a_store_error_on_reclaim_keeps_the_old_behaviour():
    """An exception must not resurrect the turn: fail closed, exactly as before the fix."""
    db = _Db(raises=RuntimeError("dropped"))
    lease, interrupts = _lease(db, deadline_offset=-5.0)

    assert lease._stop_on_exhausted_authority() is False
    assert len(interrupts) == 1


def test_the_stream_ceiling_leaves_a_full_refresh_interval_of_headroom():
    """A stale kill must be followed by a renewal inside the same authority window."""
    assert LEASE_TTL_SECONDS - MAX_STREAM_STALE_SECONDS >= 60.0


# ── an ambiguous renewal failure is a missed tick, not a loss ─────────────────────────────────

class _FailingDb(_Db):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def refresh_session_turn_lease(self, session_id, holder, **kwargs):
        raise self.exc


def test_a_lost_receipt_is_retried_instead_of_killing_the_turn():
    """The incident's real error (``WorkerPersistenceError: worker_receipt_timeout``) proves nothing
    about ownership: the client gave up after 20s while the owner may spend 60s. Retry."""
    from agent.runtime_session_store import WorkerPersistenceError

    db = _FailingDb(WorkerPersistenceError("worker_receipt_timeout"))
    lease, interrupts = _lease(db, deadline_offset=LEASE_TTL_SECONDS)
    lease.refresh_interval = 60.0

    assert lease.refresh_tick() is None
    assert interrupts == [], "one unconfirmed tick must not cost the run"


def test_a_timeout_is_retried_too():
    db = _FailingDb(TimeoutError("worker_receipt_timeout"))
    lease, interrupts = _lease(db, deadline_offset=LEASE_TTL_SECONDS)
    lease.refresh_interval = 60.0

    assert lease.refresh_tick() is None
    assert interrupts == []


def test_a_real_store_error_still_fails_closed():
    """A failure that is not about the receipt (a broken store) must keep stopping the turn."""
    db = _FailingDb(OSError("database unavailable"))
    lease, interrupts = _lease(db, deadline_offset=LEASE_TTL_SECONDS)
    lease.refresh_interval = 60.0

    assert lease.refresh_tick() is False
    assert len(interrupts) == 1 and "could not be refreshed" in interrupts[0]


def test_an_ambiguous_error_near_the_deadline_still_stops_before_expiry():
    """Patience ends at the deadline: a retry that could only land after expiry must stop now, so no
    successor can reclaim the row under a running turn."""
    db = _FailingDb(TimeoutError("worker_receipt_timeout"))
    lease, interrupts = _lease(db, deadline_offset=10.0)
    lease.refresh_interval = 60.0

    assert lease.refresh_tick() is False
    assert len(interrupts) == 1
