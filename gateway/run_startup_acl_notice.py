"""Helpers for the gateway's startup ACL-inheritance notice, kept out of ``run_startup.py`` so that
file's growth stays within its ratchet cap. Read-only profile-home introspection only.
"""
from __future__ import annotations

import logging

from pathlib import Path

logger = logging.getLogger(__name__)


def acl_is_profile_home(home) -> bool:
    """Whether *home* is a real profile home, not a side-effect shell inside ``profiles/``.

    ``profiles_to_serve`` trusts ``named_profile_has_identity``, whose marker set includes a
    bare ``SOUL.md`` and ``state.db`` — enough for ``cron/``, ``logs/``, ``skills/``,
    ``sessions/``, ``p``, ``pairing`` and the media cache dirs, which a home bootstrap creates
    among the profiles. The platform's own discovery marker for a profile directory is its
    ``config.yaml`` (``hermes_cli.kanban_db`` uses exactly that), so the notice uses it too: a
    shell without a config has no ACL block to inherit and no server of its own.
    """
    return (Path(home) / "config.yaml").is_file()  # config-reader: ok — profile directory discovery marker


def acl_home_holds_sessions(name: str) -> bool:
    """Whether profile *name*'s store has at least one session row (read-only, never raises)."""
    from gateway.run_shutdown import _log_suppressed

    with _log_suppressed(logging.DEBUG, f"session count for {name} failed", exc_info=True):
        import sqlite3
        from hermes_cli.profiles import get_profile_dir

        db = Path(get_profile_dir(name)) / "state.db"
        if not db.is_file():
            return False
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
            return bool(conn.execute("SELECT 1 FROM sessions LIMIT 1").fetchone())
    return False
