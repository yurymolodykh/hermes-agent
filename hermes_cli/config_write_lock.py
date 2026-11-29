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

The lock file is never deleted: unlinking it would let a second process flock a fresh inode while
the first still holds the old one, which is exactly the guarantee this lock exists to give.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Union

PathLike = Union[str, "Path.__mro__[0]"]

# Long enough for a slow-but-live writer (a multiplexed gateway saving a large document) to finish
# and short enough that a CLI never looks hung; a whole-cycle holder is a few ms of YAML work.
CONFIG_WRITE_LOCK_TIMEOUT_SECONDS = 15.0

_HOLDERS: dict[str, Any] = {}
_HOLDERS_GUARD = threading.Lock()


def config_lock_path(config_path: Union[str, "Path"]) -> Path:
    """``<config_path>.lock`` — beside the config, so profiles and homes never share one."""
    path = Path(config_path)
    return path.with_name(path.name + ".lock")


def _holder_for(lock_path: Path) -> Any:
    key = str(lock_path)
    with _HOLDERS_GUARD:
        return _HOLDERS.setdefault(key, threading.local())


@contextmanager
def config_write_lock(
    config_path: Union[str, "Path"], *, timeout_seconds: float = CONFIG_WRITE_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Serialize every writer of one config file, across threads AND processes.

    ``timeout_seconds`` is a parameter (not a constant read) so a test can prove the timeout path
    without waiting the 15 s a live CLI uses; ``auth._file_lock`` floors the wait at 1 s.
    """
    from hermes_cli.auth import _file_lock

    lock_path = config_lock_path(config_path)
    with _file_lock(
        lock_path,
        _holder_for(lock_path),
        timeout_seconds,
        f"Timed out waiting for the config file lock ({lock_path}): another process is saving "
        f"this config; retry once it finishes",
    ):
        yield
