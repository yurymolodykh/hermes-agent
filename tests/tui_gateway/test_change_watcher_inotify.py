"""inotify event source for the change watcher (#114041): the observer wakes on real OS
file events instead of a fixed 0.5 s sleep, and degrades to the timer poll — never crashing —
when the subscription is unavailable. Behavior contracts, exercised against real inotify on a
real temp dir (Linux); the platform-gated case is simulated by disabling the libc lookup.
"""

import os
import time

import pytest

from tui_gateway import change_watcher as cw


@pytest.mark.skipif(not cw._inotify_libc(), reason="requires Linux inotify")
def test_watched_dir_write_is_seen_as_event(tmp_path):
    h = cw._InotifyHandle()
    try:
        assert h.available
        h.add(str(tmp_path))
        target = tmp_path / "x.txt"
        target.write_text("hi")
        time.sleep(0.2)
        assert h.wait(0.4) == "event"
    finally:
        h.close()


@pytest.mark.skipif(not cw._inotify_libc(), reason="requires Linux inotify")
def test_watched_dir_rename_and_delete_are_seen(tmp_path):
    h = cw._InotifyHandle()
    try:
        h.add(str(tmp_path))
        f = tmp_path / "a.txt"
        f.write_text("x")
        time.sleep(0.2)
        assert h.wait(0.4) == "event"  # create
        os.replace(f, tmp_path / "b.txt")
        time.sleep(0.2)
        assert h.wait(0.2) == "event"  # move
        os.unlink(tmp_path / "b.txt")
        time.sleep(0.2)
        assert h.wait(0.2) == "event"  # delete
    finally:
        h.close()


@pytest.mark.skipif(not cw._inotify_libc(), reason="requires Linux inotify")
def test_idle_dir_times_out_without_work(tmp_path):
    h = cw._InotifyHandle()
    try:
        h.add(str(tmp_path))
        # no touches: select times out, returning "timeout" (the poll floor, not a busy loop)
        assert h.wait(0.2) == "timeout"
    finally:
        h.close()


def test_unavailable_subscription_falls_back_to_poll(monkeypatch, tmp_path):
    monkeypatch.setattr(cw._InotifyHandle, "_open", classmethod(lambda cls: None))
    h = cw._InotifyHandle()
    try:
        assert not h.available
        t0 = time.time()
        assert h.wait(0.2) == "timeout"  # sleeps the fallback interval, does not raise
        assert time.time() - t0 >= 0.15
    finally:
        h.close()


def test_drain_overflow_reports_overflow(monkeypatch, tmp_path):
    # When _drain() observes IN_Q_OVERFLOW (events were lost), wait() must report "overflow"
    # so the loop forces a full recheck (no missed change) instead of trusting a partial hint.
    h = cw._InotifyHandle()
    try:
        assert h.available
        h.add(str(tmp_path))
        (tmp_path / "trigger.txt").write_text("x")  # make the fd readable so _drain runs
        monkeypatch.setattr(h, "_drain", lambda: True)
        assert h.wait(0.3) == "overflow"
    finally:
        h.close()
