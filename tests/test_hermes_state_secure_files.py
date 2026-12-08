"""Tests for hermes_state._secure_state_db_files — owner-only tightening for writable
state.db sidecars, and the no-op when permissions are already correct.

Regression for the gateway churn card: an unconditional ``chmod(0600)`` on every writable
open bumped the ctime (an ATTRIB/CHMOD cross-watch event) on every idle served profile's
state.db/-wal/-shm roughly every 30s, even though the mode never changed. Skipping the
chmod when the file is already 0600 removes that wake-up traffic without loosening any
guarantee — the file is exactly as owner-only as before.
"""

import os
import stat
from pathlib import Path
from unittest import mock

import pytest

from hermes_state import _secure_state_db_files


@pytest.fixture
def sidecars(tmp_path):
    """A state.db with -wal and -shm sidecars, all created 0600."""
    for name in ("state.db", "state.db-wal", "state.db-shm"):
        (tmp_path / name).write_bytes(b"x")
    return tmp_path / "state.db"


@pytest.mark.platforms("linux")
def test_secure_state_db_files_skips_chmod_when_already_0600(sidecars):
    """Re-running on already-0600 files must not call chmod at all (no ctime bump)."""
    for name in ("state.db", "state.db-wal", "state.db-shm"):
        (sidecars.parent / name).chmod(0o600)

    with mock.patch("hermes_state.os.chmod", wraps=os.chmod) as chmod:
        _secure_state_db_files(sidecars)
        # None of the three files needed tightening.
        assert chmod.call_count == 0
        for name in ("state.db", "state.db-wal", "state.db-shm"):
            assert stat.S_IMODE((sidecars.parent / name).stat().st_mode) == 0o600


@pytest.mark.platforms("linux")
def test_secure_state_db_files_tightens_over_permissive_sidecars(sidecars):
    """World/group-readable sidecars are tightened back to 0600."""
    for name in ("state.db", "state.db-wal", "state.db-shm"):
        (sidecars.parent / name).chmod(0o644)

    _secure_state_db_files(sidecars)

    for name in ("state.db", "state.db-wal", "state.db-shm"):
        assert stat.S_IMODE((sidecars.parent / name).stat().st_mode) == 0o600


@pytest.mark.platforms("linux")
def test_secure_state_db_files_skips_missing_sidecars(sidecars):
    """Only files that exist are touched; no chmod on a path that is absent."""
    (sidecars.parent / "state.db").chmod(0o600)

    with mock.patch("hermes_state.os.chmod", wraps=os.chmod) as chmod:
        _secure_state_db_files(sidecars)
        assert chmod.call_count == 0
