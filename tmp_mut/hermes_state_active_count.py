"""The dashboard's "active sessions" gauge: one COUNT over ``sessions``, never a row projection.

``/api/status`` is a PUBLIC liveness probe (``PUBLIC_API_PATHS``) and it reports how many sessions
are live right now. That number used to be derived by listing the 50 most recent sessions with
``list_sessions_rich`` and filtering them in Python: a row-returning read whose result happened to
be thrown away after counting. Counting rows out of a listing is exactly how a count quietly turns
into a disclosure — the day something next to it starts returning the rows it walked, the same call
hands a public, unscoped caller somebody's session rows, and nothing in the counter looks wrong.

So the gauge no longer has a row path at all: :meth:`count_active_sessions` is one ``COUNT(*)``
whose only output is an integer. ``user_id`` is accepted and forwarded to the same owner arm every
listing uses, so a scoped caller can ask for a scoped number; ``/api/status`` calls it unscoped on
purpose — it is a machine-level readiness figure, and its payload carries no session row.
"""
from __future__ import annotations

import time
from typing import Sequence

from hermes_state_common import _sql_session_last_active
from hermes_state_sessions import _session_filter_where, _where_sql

#: A session counts as "active" when it is still open and its freshest activity is inside this
#: window — the same 300 s the dashboard's busy indicator has always used.
ACTIVE_SESSION_WINDOW_S = 300.0


class SessionActiveCountMixin:
    """``SessionDB.count_active_sessions`` — the only read behind ``/api/status``'s gauge."""

    def count_active_sessions(self, window_s: float = ACTIVE_SESSION_WINDOW_S,
                              user_id: str | Sequence[str] | None = None) -> int:
        """How many open, non-archived sessions were active within the last *window_s* seconds.

        *user_id* is the ordinary owner scope (``None`` unscoped, empty = nothing); the row
        filters are the listing's own (``exclude_children``), so the gauge and the sidebar agree
        on what a session is. The result is a bare count — no row leaves this method.
        """
        where, params = _session_filter_where(exclude_children=True, user_id=user_id)
        where.append("s.ended_at IS NULL")
        activity = _sql_session_last_active("s")
        sql = (
            f"SELECT COUNT(*) FROM (SELECT {activity} AS la FROM sessions s{_where_sql(where, ' ')})"
            " WHERE la IS NOT NULL AND la >= ?"
        )
        row = self._read_one(sql, [*params, time.time() - float(window_s)])
        return int(row[0] or 0) if row is not None else 0
