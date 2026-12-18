"""Behavior-contract tests for state-flush batching (t_03e1fd34).

Covers the accumulation-window batching that folds per-API-call token deltas and
non-fence incremental transcript flushes into a single SQLite commit inside a
window, while every durability barrier (flush_token_counts with a real timeout,
close, turn-end) cuts the window short. Nothing durable that was already
committed is lost: WAL + synchronous=NORMAL are unchanged, so a crash loses at
most the un-committed tail of the window (<=30 s).
"""

import pytest

from hermes_state import SessionDB
from agent.session_persistence import SessionPersistenceMixin

COMMON_DOC = "unused"


class TestTokenAccumulationWindow:
    """_token_accumulation_wait_locked() decides whether the writer holds or claims."""

    @pytest.fixture()
    def db(self, monkeypatch):
        # Pure-logic tests: build the instance without opening a writer connection.
        obj = object.__new__(SessionDB)
        monkeypatch.setattr(obj, "_TOKEN_WRITER_BATCH_WINDOW_SECONDS", 30.0)
        obj._token_queue_since = None
        obj._token_flush_requested = False
        obj._token_writer_stop = False
        obj._token_queue = []
        return obj

    def test_holds_inside_window_when_no_barrier(self, db, monkeypatch):
        import time
        with monkeypatch.context() as m:
            m.setattr(time, "monotonic", lambda: 1005.0)
            db._token_queue_since = 1000.0
            hold = db._token_accumulation_wait_locked()
        assert hold > 0
        assert abs(hold - 25.0) < 1e-6

    def test_barrier_cuts_window(self, db):
        db._token_queue_since = 1000.0
        db._token_flush_requested = True  # a waiting flush_token_counts barrier
        assert db._token_accumulation_wait_locked() == 0.0

    def test_stop_claims_immediately(self, db):
        db._token_queue_since = 1000.0
        db._token_writer_stop = True
        assert db._token_accumulation_wait_locked() == 0.0

    def test_disabled_window_claims_immediately(self, db):
        db._TOKEN_WRITER_BATCH_WINDOW_SECONDS = 0.0
        db._token_queue_since = 1000.0
        assert db._token_accumulation_wait_locked() == 0.0

    def test_claim_sets_busy_before_clear(self, db, monkeypatch):
        """busy must be set BEFORE the queue is cleared so flush's lock-free fast
        path never sees 'empty and idle' while a popped batch is unapplied."""
        from collections import deque

        class RecordingDeque(deque):
            def clear(self):
                order.append(("clear", db._token_writer_busy))
                super().clear()

        db._token_queue_since = 1000.0
        db._token_queue = RecordingDeque([("s1", {"input_tokens": 1}), ("s1", {"input_tokens": 2})])
        db._token_writer_busy = False

        order = []
        batch = db._claim_token_batch_locked()
        assert batch == [("s1", {"input_tokens": 1}), ("s1", {"input_tokens": 2})]
        assert order == [("clear", True)]  # busy was True at clear time
        assert db._token_queue_since is None
        assert db._token_flush_requested is False
        assert db._token_writer_busy is True


class TestMessageFlushWindowGate:
    """_state_flush_window_defers() gates only non-fence flushes."""

    @pytest.fixture()
    def mixin(self, monkeypatch):
        obj = object.__new__(SessionPersistenceMixin)
        obj._state_flush_last_write_mono = None
        return obj

    @staticmethod
    def _set_window(monkeypatch, window):
        import agent.session_persistence as sp
        monkeypatch.setattr(sp, "STATE_FLUSH_WINDOW_SECONDS", window)

    def test_first_flush_anchors_never_defers(self, mixin, monkeypatch):
        self._set_window(monkeypatch, 30.0)
        mixin._state_flush_last_write_mono = None
        assert mixin._state_flush_window_defers() is False  # anchor

    def test_inside_window_defers(self, mixin, monkeypatch):
        self._set_window(monkeypatch, 30.0)
        mixin._state_flush_last_write_mono = 100.0
        import time
        with monkeypatch.context() as m:
            m.setattr(time, "monotonic", lambda: 105.0)
            assert mixin._state_flush_window_defers() is True  # 5 s ago -> still in window

    def test_after_window_not_deferred(self, mixin, monkeypatch):
        self._set_window(monkeypatch, 30.0)
        mixin._state_flush_last_write_mono = 100.0
        import time
        with monkeypatch.context() as m:
            m.setattr(time, "monotonic", lambda: 131.0)
            assert mixin._state_flush_window_defers() is False  # past window -> write now

    def test_disabled_window_never_defers(self, mixin, monkeypatch):
        self._set_window(monkeypatch, 0.0)
        mixin._state_flush_last_write_mono = 100.0
        import time
        with monkeypatch.context() as m:
            m.setattr(time, "monotonic", lambda: 101.0)
            assert mixin._state_flush_window_defers() is False
