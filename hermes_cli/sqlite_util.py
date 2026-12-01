"""Shared SQLite primitives for the small per-profile / board stores.

``open_db`` is the one connect + PRAGMA stack; ``transaction`` is the one commit-and-ALWAYS-close
shape. Every hand-rolled ``_connect``/``_transaction`` pair used to re-carry the #69567 fix (a
``with conn:`` only commits — it never closes, so each call leaked a connection and its WAL/SHM fds
until GC, exhausting ``RLIMIT_NOFILE`` on long-running gateways) and at least one copy missed it.
"""

from __future__ import annotations

import contextlib
import logging
import random
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Iterator, TypeVar

T = TypeVar("T")

# --- lock-contention retry ----------------------------------------------------------------------
# A busy timeout waits INSIDE one statement; it cannot outlast the holder. Real contention on this
# host lasts tens of seconds (a maintenance VACUUM / large checkpoint holds the WAL write lock for
# 21-72 s per profile), so a writer with only ``busy_timeout`` fails at the timeout boundary while
# the store is perfectly healthy. Raising the timeout is the wrong knob - it still loses - so the
# CALL is retried instead: every attempt re-opens, re-begins and re-runs the whole body, which is
# safe because a refused transaction leaves no durable effect behind.
LOCK_RETRY_ATTEMPTS = 6
LOCK_RETRY_BASE_DELAY_S = 0.1
LOCK_RETRY_MAX_DELAY_S = 1.6
LOCK_RETRY_BUDGET_S = 20.0
LOCK_RETRY_JITTER = 0.25

# The ONLY two texts that mean "the store is busy right now". Deliberately narrow: the wider
# transient set (``busy``, ``disk i/o error``) covers read/HTTP paths where a 503 is the answer;
# replaying a refused WRITE on those would retry genuine failures (I/O damage, permissions).
_LOCK_MESSAGES = ("database is locked", "database table is locked")
# Deadline of the retry call in progress, so the ONE in-statement wait (``busy_timeout``) can be
# clipped to what is left of the budget. Without that, 6 attempts × a 5 s busy timeout would spend
# 30 s inside SQLite and the documented ~20 s bound would be a lie.
_retry_deadline = threading.local()


def remaining_lock_budget_s() -> float | None:
    """Seconds left in the enclosing retry budget, or ``None`` outside a ``retry_on_lock`` call."""
    deadline = getattr(_retry_deadline, "value", None)
    return None if deadline is None else max(deadline - time.monotonic(), 0.0)


def is_lock_contention(exc: BaseException) -> bool:
    """True only for SQLite's two lock messages (``database [table] is locked[: …]``)."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    text = str(exc).strip().lower()
    return any(text == lock or text.startswith(lock + ":") for lock in _LOCK_MESSAGES)


def retry_on_lock(
    write: Callable[[], T],
    *,
    db_label: str,
    logger: logging.Logger,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    rand: Callable[[], float] = random.random,
) -> T:
    """Run ``write()``; replay it while SQLite reports lock contention, within a time budget.

    Bounded by BOTH ``LOCK_RETRY_ATTEMPTS`` and ``LOCK_RETRY_BUDGET_S``; delays double (100 ms →
    1.6 s cap) with positive-only jitter so sibling writers do not resonate. ``sleep``/``clock``/
    ``rand`` are injectable so a test can prove the policy without burning wall-clock time.
    """
    attempts = max(1, int(LOCK_RETRY_ATTEMPTS))
    budget_s = float(LOCK_RETRY_BUDGET_S)
    base_delay_s = float(LOCK_RETRY_BASE_DELAY_S)
    max_delay_s = float(LOCK_RETRY_MAX_DELAY_S)
    started = clock()
    delay = base_delay_s
    previous = getattr(_retry_deadline, "value", None)
    deadline = time.monotonic() + budget_s
    try:
        for attempt in range(1, attempts + 1):
            # Each attempt gets an equal share of what is left, so one attempt's in-statement
            # ``busy_timeout`` cannot eat the whole budget: the replay — not one long wait — is
            # what survives a hold longer than any single timeout.
            share = max((deadline - time.monotonic()) / max(attempts - attempt + 1, 1), 0.05)
            _retry_deadline.value = time.monotonic() + share
            try:
                result = write()
            except sqlite3.OperationalError as exc:
                if not is_lock_contention(exc):
                    raise  # not contention: propagate untouched, never mask a real refusal
                elapsed = clock() - started
                if attempt >= attempts or elapsed >= budget_s:
                    logger.warning(
                        "%s: write still locked after %d attempt(s) in %.1fs; giving up: %s",
                        db_label, attempt, elapsed, exc)
                    raise sqlite3.OperationalError(
                        f"{exc} (gave up after {attempt} attempts in {elapsed:.2f}s)"
                    ) from exc
                wait = min(delay * (1.0 + rand() * LOCK_RETRY_JITTER),
                           max(budget_s - elapsed, 0.0))
                logger.debug("%s: locked (attempt %d/%d), retrying in %.0f ms",
                             db_label, attempt, attempts, wait * 1000.0)
                sleep(wait)
                delay = min(delay * 2.0, max_delay_s)
                continue
            if attempt > 1:
                logger.warning(
                    "%s: write succeeded after %d attempts in %.1fs (database was locked)",
                    db_label, attempt, clock() - started)
            return result
    finally:
        _retry_deadline.value = previous
    raise AssertionError("retry_on_lock: unreachable")  # pragma: no cover - loop always returns/raises


def open_db(
    path: Path | str,
    *,
    db_label: str,
    busy_timeout_ms: int = 5000,
    wal: bool = True,
    foreign_keys: bool = False,
    synchronous_full: bool = False,
    row_factory=sqlite3.Row,
    check_same_thread: bool = True,
    wal_lock_retries: int = 1,
    initialize: Callable[[sqlite3.Connection], None] | None = None,
) -> sqlite3.Connection:
    """Open ``path`` (parent created), apply the PRAGMA set, run ``initialize``; closed if anything raises.

    ``busy_timeout_ms`` is the single busy knob: it is passed as ``connect(timeout=)`` AND set as the
    explicit PRAGMA so it is observable. ``wal=True`` goes through ``apply_wal_with_fallback`` — the
    only journal-mode setter that carries the WAL-reset-bug gate, the network-FS silent-refusal
    fallback and the never-live-downgrade invariant; a raw ``PRAGMA journal_mode=WAL`` bypasses all
    three. Only the transient ``database is locked`` from that pragma is retried (``wal_lock_retries``):
    a first opener initializing a shared DB can make it ignore the busy timeout, notably on Windows.
    """
    from hermes_state_wal import apply_wal_with_fallback

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Inside a lock retry the in-statement wait is clipped to the retry budget: the replay, not one
    # statement's busy timeout, is what survives a long hold.
    remaining = remaining_lock_budget_s()
    if remaining is not None:
        busy_timeout_ms = min(busy_timeout_ms, max(int(remaining * 1000), 50))
    # Resolved at call time: fd-leak tests patch ``sqlite3.connect`` through the caller's module.
    conn = sqlite3.connect(path, timeout=busy_timeout_ms / 1000, check_same_thread=check_same_thread)
    try:
        conn.row_factory = row_factory
        conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        if wal:
            for attempt in range(wal_lock_retries):
                try:
                    apply_wal_with_fallback(conn, db_label=db_label)
                    break
                except sqlite3.OperationalError as exc:
                    if str(exc).lower() != "database is locked" or attempt + 1 == wal_lock_retries:
                        raise
                    time.sleep(0.01 * (2**attempt))
        if foreign_keys:
            conn.execute("PRAGMA foreign_keys=ON")
        if synchronous_full:
            conn.execute("PRAGMA synchronous=FULL")
        if initialize is not None:
            initialize(conn)
    except BaseException:
        conn.close()
        raise
    return conn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """Commit on success, roll back on error, and ALWAYS close ``conn`` (see the module docstring)."""
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn
    finally:
        conn.close()


def add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> bool:
    """``ALTER TABLE <table> ADD COLUMN <ddl>``, idempotent across races: True when this call added
    it, False on the ``duplicate column name`` a concurrent migrator caused.

    ``column`` is the human-readable name for the call site; ``ddl`` carries the actual definition. See
    #21708.
    """
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
        return True
    except sqlite3.OperationalError as exc:
        if "duplicate column name" in str(exc).lower():
            return False
        raise


@contextlib.contextmanager
def write_txn(conn: sqlite3.Connection):
    """An IMMEDIATE write transaction on a long-lived connection (stays open). The explicit ROLLBACK is
    guarded so a SQLite auto-rollback (no transaction left under EIO / contention / corruption) cannot
    shadow the original error."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass
        raise
    else:
        conn.execute("COMMIT")
