"""Owner-scope SQL arms shared by the session and message stores (МПД Т5 / §2.2 П6).

Two counters grew a ``user_id`` parameter when the dashboard's session surface became
owner-scoped: ``SessionDB.message_count`` (a store-wide message total per person) and
``SessionDB.count_empty_sessions`` / ``delete_empty_sessions`` (the "delete empty" sweep). Both
need the same two rules, and stating them twice is how the two arms drift apart:

* ``None`` means "unscoped" — the legacy single-user call, which must stay byte-identical;
* an EMPTY scope is the fail-closed "identity not established" case and must match NOTHING,
  never everything. ``1 = 0`` states that, where ``IN ()`` would be a syntax error and a
  skipped arm would be a leak.

The stamp column is ``sessions.user_id``; comparison uses ``COALESCE(user_id, '')`` so an unowned
legacy row is matched by an explicit empty stamp rather than silently escaping the filter.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

#: Matches no row. The fail-closed sentinel for "a scope was asked for and nobody is in it".
NOTHING = "1 = 0"

#: Sources whose rows are MACHINE work, not a person's conversation. The test is evidence, not
#: naming: a source is machine only when its rows carry NO human stamp and the producer is the
#: system itself. Counted across every live store on 2026-12-02 (root store + all profile
#: stores, ``sessions`` table, read-only; ``scripts/audit_session_sources.py``):
#:
#: * ``kanban``   1043 rows, every one stamped ``uid:1001`` — the dispatcher's worker account,
#:                never a person typing. MACHINE.
#: * ``cron``      108 rows, every one stamped ``cron-owner`` — the scheduler. MACHINE.
#: * ``oneshot``   125 rows, stamped ``uid:1001``: a finite ``hermes chat -q`` run the owner
#:                started by hand. A HUMAN conversation with a human stamp — it obeys the
#:                ordinary "own stamp" rule, never this list.
#: * ``api_server`` 46 rows, stamped ``api`` — the dashboard chat, and the stamp does not even
#:                identify the person. A human channel with no identity is the worst case to treat
#:                as machine. HUMAN.
#: * ``local`` / ``gui`` / ``tui`` / ``desktop`` / ``telegram`` — human surfaces, several people
#:                each. HUMAN.
#:
#: ``probe`` (1 row, empty stamp) is MACHINE, and by evidence rather than by name: the single
#: live row (``probe-ops13-note-1``, "PROBE-NOTE-A/B", started 2026-11-18) was minted by an
#: operational probe — a throwaway ``hermes chat -q`` the platform operator ran against this
#: profile's own store to read a metric back, not a person's conversation. Its ``user_id`` is
#: empty and it is never a channel anyone types into (no adapter mints a ``probe`` source), so
#: keeping it machine is what lets it stay hidden from colleagues. Treating it human would mean
#: an empty-stamp row that no identity can ever claim — permanently invisible and permanently
#: ambiguous. Anything a *person* runs by hand is minted as ``oneshot``/``local``, never ``probe``.
MACHINE_SOURCES = ("kanban", "cron", "probe")

#: Sources that LOOK machine-ish by name and must never be admitted here — pinned by a test so a
#: later "we forgot a source" edit cannot quietly re-open somebody's transcript.
HUMAN_SOURCES_NEVER_MACHINE = ("oneshot", "api_server", "local", "gui", "tui", "desktop", "telegram")


def classified_sources() -> frozenset[str]:
    """Every ``source`` the owner-scope policy has an opinion about.

    The two lists are meant to be COMPLETE: a source in neither is not "harmless by omission", it
    is a source whose visibility nobody decided. :func:`unclassified_sources` is the testable
    form: pass the sources a live store actually holds and get back the ones that fell through.
    """
    return frozenset(MACHINE_SOURCES) | frozenset(HUMAN_SOURCES_NEVER_MACHINE)


def unclassified_sources(sources: "set[str] | dict[str, object] | tuple[str, ...]") -> list[str]:
    """The *sources* NOT covered by either list, sorted — ``[]`` means the policy is complete.

    *sources* is any iterable of names (or a mapping, whose keys are used), e.g. the distinct
    ``sessions.source`` values read from the live stores. A source that appears here is the P3
    "neither machine nor human" case this card exists to close: add it to one list with the
    evidence for the choice.
    """
    known = classified_sources()
    return sorted({str(source) for source in sources if str(source) not in known})


@dataclass(frozen=True)
class SharedRowScope:
    """Row scope for a REGISTRY-SHARED profile: the caller's own stamps OR a machine row.

    A shared profile is a team runtime, but a transcript is still somebody's: a colleague may
    read the card runs and cron ticks done there, never another person's own conversation. So
    the SQL arm admits a row when

    * its ``user_id`` stamp is one of the caller's (their own chat in the common runtime), or
    * its ``source`` is a machine one (:data:`MACHINE_SOURCES`) — the row has no human author
      to protect, whoever's OS account happened to run it.

    Any other row (a human source with somebody else's stamp) stays outside and is covered by
    the next person's scope only. ``stamps`` empty is the fail-closed case: machine rows only,
    never "everything".
    """

    stamps: tuple[str, ...]
    machine_sources: tuple[str, ...] = MACHINE_SOURCES


def owner_values(user_id: str | Sequence[str] | "SharedRowScope" | None) -> list[str] | None:
    """``None`` for an unscoped call, else the non-empty stamps (possibly an empty list)."""
    if user_id is None:
        return None
    if isinstance(user_id, SharedRowScope):
        return [stamp for stamp in user_id.stamps if stamp]
    if isinstance(user_id, str):
        return [user_id] if user_id else []
    return [str(owner) for owner in user_id if owner]


def owner_arm(column: str, user_id: str | Sequence[str] | "SharedRowScope" | None,
              source_column: str = "source") -> tuple[str, list[Any]]:
    """A ``(sql, params)`` AND-arm for *column*; ``("", [])`` when the caller is unscoped.

    A :class:`SharedRowScope` yields the OR arm described on it; *source_column* names the
    source column of the same table (``s.source`` from a SQL caller).
    """
    if isinstance(user_id, SharedRowScope):
        machine = [str(src) for src in user_id.machine_sources if src]
        if not machine:
            return owner_arm(column, list(user_id.stamps))
        machine_sql = f"COALESCE({source_column}, '') IN ({', '.join('?' for _ in machine)})"
        stamps = [stamp for stamp in user_id.stamps if stamp]
        if not stamps:
            return machine_sql, list(machine)
        stamp_sql = f"COALESCE({column}, '') IN ({', '.join('?' for _ in stamps)})"
        return f"({stamp_sql} OR {machine_sql})", [*stamps, *machine]
    owners = owner_values(user_id)
    if owners is None:
        return "", []
    if not owners:
        return NOTHING, []
    placeholders = ", ".join("?" for _ in owners)
    return f"COALESCE({column}, '') IN ({placeholders})", list(owners)


def scoped_where(base: str, column: str, user_id: str | Sequence[str] | "SharedRowScope" | None,
                 source_column: str = "source") -> tuple[str, list[Any]]:
    """*base* WHERE clause narrowed by the owner arm (``base`` is assumed already non-empty)."""
    arm, params = owner_arm(column, user_id, source_column)
    if not arm:
        return base, params
    return f"{base} AND {arm}", params


def message_count_sql(session_id: str | None, user_id: str | Sequence[str] | None) -> tuple[str, list[Any]]:
    """The counting statement for ``SessionDB.message_count`` after owner scoping.

    A scoped count joins ``sessions`` so the owner stamp of the row's session decides — the same
    column the listing filters on, so a count can never disagree with the rows it counts.
    """
    arm, params = owner_arm("s.user_id", user_id, "s.source")
    if not arm:
        sql = "SELECT COUNT(*) FROM messages" + (" WHERE session_id = ?" if session_id else "")
        return sql, ([session_id] if session_id else [])
    sql = "SELECT COUNT(*) FROM messages m JOIN sessions s ON s.id = m.session_id"
    where = NOTHING if arm == NOTHING else arm
    params = list(params)
    if session_id:
        where += " AND m.session_id = ?"
        params.append(session_id)
    return f"{sql} WHERE {where}", params
