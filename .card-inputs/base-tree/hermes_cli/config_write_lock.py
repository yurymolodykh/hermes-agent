"""The one cross-process lock for a ``config.yaml`` read-modify-write cycle.

``_CONFIG_LOCK`` in ``hermes_cli/config.py`` is a ``threading.RLock``: it serializes threads of
ONE process and guards the in-process caches, but two ``hermes config set`` processes each read the
same document, mutate their own copy and atomically replace the file — the loser's replace silently
drops the winner's key (classic lost update; the same class ``_env_write_lock`` fixed for ``.env``
in #77187). This lock is the cross-process half: a ``<config_path>.lock`` file next to the config,
taken through ``hermes_cli.auth._file_lock`` (``fcntl.flock`` / ``msvcrt``, reentrant per thread via
the holder's ``depth``, degrades to a depth-only guard on a filesystem without ``flock``) rather
than a second kernel-lock implementation.

Holders are keyed by the LOCK path, so every writer of one config file — ``save_config``'s whole
cycle, ``atomic_config_write``/``atomic_config_replace``, ``set_config_value`` and the
``config_backend`` single-key/document seams — shares one ``threading.local`` tracker and a nested
enter from the same thread (``save_config`` → ``atomic_config_replace`` → backend write) is a
depth-only re-entry, never a self-deadlock.

**Lock order — ONE order, enforced here.** The in-process ``_CONFIG_LOCK`` is always taken FIRST
and the cross-process ``<config>.lock`` flock SECOND. This wrapper takes ``_CONFIG_LOCK`` itself,
so a caller that already holds it (``plugins.py`` does: ``with config_mod._CONFIG_LOCK:`` then
``read_user_config_raw()`` + ``save_config()``) re-enters an ``RLock`` and can never end up holding
the flock while waiting for ``_CONFIG_LOCK``. Without that, a whole-cycle wrapper around a read
that itself takes ``_CONFIG_LOCK`` (``load_config()``, ``read_raw_config()``) is an ABBA: this
thread holds the flock and waits for ``_CONFIG_LOCK`` while the ``save_config`` side holds
``_CONFIG_LOCK`` and waits for the flock. The scope also covers the flock wait, so a contended
flock never runs with ``_CONFIG_LOCK`` released.

The lock file is never deleted: unlinking it would let a second process flock a fresh inode while
the first still holds the old one, which is exactly the guarantee this lock exists to give.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Union

# Long enough for a slow-but-live writer (a multiplexed gateway saving a large document) to finish
# and short enough that a CLI never looks hung; a whole-cycle holder is a few ms of YAML work.
CONFIG_WRITE_LOCK_TIMEOUT_SECONDS = 15.0

_HOLDERS: dict[str, Any] = {}
_HOLDERS_GUARD = threading.Lock()


def config_lock_path(config_path: str | Path) -> Path:
    """``<config_path>.lock`` — beside the config, so profiles and homes never share one."""
    path = Path(config_path)
    return path.with_name(path.name + ".lock")


def _holder_for(lock_path: Path) -> Any:
    key = str(lock_path)
    with _HOLDERS_GUARD:
        return _HOLDERS.setdefault(key, threading.local())


def _config_lock() -> Any:
    """The in-process ``threading.RLock`` that always precedes this lock (see the module docstring).

    Late import: ``hermes_cli.config`` imports this module at import time.
    """
    from hermes_cli.config import _CONFIG_LOCK

    return _CONFIG_LOCK


@contextmanager
def config_write_lock(
    config_path: str | Path,
    *,
    timeout_seconds: float = CONFIG_WRITE_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Serialize every writer of one config file, across threads AND processes.

    ``timeout_seconds`` is a parameter (not a constant read) so a test can prove the timeout path
    without waiting the 15 s a live CLI uses; ``auth._file_lock`` floors the wait at 1 s.

    Lock order is fixed here: ``_CONFIG_LOCK`` first, ``<config>.lock`` second (see the module
    docstring). Callers are therefore free to wrap a read that itself takes ``_CONFIG_LOCK``
    (``load_config()`` / ``read_raw_config()``) without creating the ABBA deadlock, and a caller
    already holding ``_CONFIG_LOCK`` re-enters an ``RLock``.
    """
    from hermes_cli.auth import _file_lock

    lock_path = config_lock_path(config_path)
    with _config_lock():
        with _file_lock(
            lock_path,
            _holder_for(lock_path),
            timeout_seconds,
            f"Timed out waiting for the config file lock ({lock_path}): another process is saving "
            f"this config; retry once it finishes",
        ):
            yield
