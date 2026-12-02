"""Owner scope for the session REST surface (МПД Т5 / П6).

The dashboard's session routes were written for a single-user host: the profile API key and the
cookie login authenticate a PROFILE, so ``GET /api/sessions`` and every ``/api/sessions/{id}``
sibling listed and opened every dialog in it. The store already knows the owner of a row
(``sessions.user_id``, plus ``_owner_scope_clause`` from step 0), so the fix is not a new
mechanism but ONE seam every read path goes through:

* :func:`session_scope` — the caller's owner stamps, resolved from the VERIFIED identity the
  request carries (``hermes_acl_scope.request_owner_scope``): ``None`` while ``acl.enabled`` is
  false, then every route keeps its exact previous behaviour; an empty list is the fail-closed
  "identity not established" case and matches nothing.
* :func:`visible_row` / :func:`require_row` — the decision for a row already fetched by id. A
  foreign row answers **404**, never 403: a 403 confirms the id exists and turns the surface into
  an id oracle. The refusal is indistinguishable from a genuine miss, exactly as
  ``gateway/platforms/api_server.py`` does for the same class.
* :func:`scoped_ids` — the filter for bulk selections (delete/prune/import): ids outside the
  scope are dropped rather than reported, so a bulk request cannot count its way into learning
  which ids exist.

Nothing here decides ownership by itself; it only routes the store's own comparison
(``hermes_acl_scope.row_outside_scope``) and the SQL arm (``_owner_scope_clause``) from one place.
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Optional, Sequence

from fastapi import HTTPException, Request

NOT_FOUND = "Session not found"

logger = logging.getLogger(__name__)

# The store a process launches with when nobody named a profile: ``default``. It belongs to no
# registry record, so it is the one name that a person's own roots may replace.
LAUNCH_STORE = "default"


def session_scope(request: Optional[Request]) -> Optional[list[str]]:
    """The caller's owner stamps for this request; ``None`` = unscoped (``acl.enabled`` false)."""
    if request is None:  # a route called without a request (unit tests, internal callers)
        from hermes_acl_scope import acl_enabled
        return None if not acl_enabled() else []
    from hermes_acl_scope import request_owner_scope
    return request_owner_scope(request)


def _own_root(owns: Sequence[str]) -> Optional[str]:
    """The first of *owns* that exists on disk (``None`` when none does)."""
    from hermes_cli.profiles import profile_exists

    for name in owns:
        if profile_exists(name):
            return name
    return None


def foreign_profile_redirect(request: Optional[Request], named: str) -> str:
    """The profile a NAMED session route should act on for a caller who may not use *named*.

    A client that kept a ``?profile=`` from a different session (a browser pinned to
    ``01-orchestrator``, a stale tab, a device that once saw the admin roster) asked for a store
    this person cannot read: the listing answered empty and the fan-out routes answered 404, so
    the person's own conversations were unreachable — an empty sidebar on every reload.

    So a name this caller may not use is replaced by THEIR own first existing root, which is the
    same answer they already get for an omitted ``?profile=``. Everything else is left alone:

    * ``acl.multi_user`` off, or the host owner — *named* unchanged;
    * nobody verified on the request — unchanged (the store scope already fails closed for it);
    * the caller owns no profile, or their root is not on disk — unchanged, for the same reason
      (a broken registry must not turn a sidebar into a 404);
    * *named* is one of the caller's own roots, or a registry-SHARED profile — unchanged: shared
      work is team material, and the shared store stays what was asked for.

    This only ever NARROWS: a store the caller may not read becomes a store the caller owns.
    """
    from hermes_acl_results import profile_names, request_subject, scoped

    if not scoped(request):
        return named
    owns = profile_names(request_subject(request))
    if not owns or named in owns or profile_is_shared(named):
        return named
    return _own_root(owns) or named


def session_profile(request: Optional[Request], profile: Optional[str]) -> Optional[str]:
    """The profile whose store a SESSION route acts on when the caller named none.

    Naming no ``?profile=`` used to mean "whichever home this process launched with", which on a
    shared host is the owner's ROOT store: a signed-in person's own conversations therefore never
    appeared, and their sidebar read somebody else's ``state.db`` (scoped to their stamps, so the
    page came back empty rather than foreign — the store was simply the wrong one).

    * a named profile the caller may use — returned as given, unchanged: this seam only
      supplies a default;
    * ``acl.multi_user`` off — unchanged (the launch profile, as always);
    * nobody verified on the request — unchanged: the store scope already fails closed for it;
    * a person whose registry record names no profile, or names one that is not on disk —
      unchanged, for the same reason (a broken registry must not turn a sidebar into a 404);
    * a person with their own orchestrator root — that root, which is what the profiles and
      results surfaces already answer for the same caller (``hermes_acl_results.resolve_profile``).

    The OWNER is a person too once their record names roots of their own (a host owner who works
    in ``01-orchestrator`` next to a personal root). They keep the admin roster and every store,
    but a list that names NONE — or names the launch store, which is ``default`` and theirs by no
    record — opens their registry's first root. Without this, a phone or web session kept reading
    whatever the app last selected, so the owner's own desktop conversations stayed out of sight.
    Naming a foreign or second root stays honoured: only the launch default is replaced.

    A NAMED profile is the caller's own, or one the registry declares shared — those two stay
    exactly as sent. Anything else (somebody else's root, a name that was never on disk, the
    launch store) is a client that kept a ``?profile=`` from a different session: a browser
    pinned to ``01-orchestrator``, a stale tab, a device that once saw the admin roster. Handing
    that name on answered an empty listing and, on the fan-out routes, a 404 — the person's own
    conversations were simply not reachable. So a non-owner gets their own first existing root
    instead, which is the answer the same caller already gets for an OMITTED profile.

    The redirect only ever NARROWS: it replaces a store the caller may not read with a store the
    caller owns, never with somebody else's, and it never widens what ``acl.enabled``'s row scope
    admits.
    """
    named = str(profile or "").strip()
    if named:
        from hermes_acl_results import _is_owner, profile_names, request_subject

        subject = request_subject(request)
        owns = profile_names(subject)
        if _is_owner(subject):
            # The admin roster keeps every name; only the launch store is theirs to replace.
            if owns and named == LAUNCH_STORE and named not in owns:
                return _own_root(owns) or profile
            return profile
        return foreign_profile_redirect(request, named)
    from hermes_acl_results import profile_names, request_subject, scoped

    if not scoped(request):
        return profile
    owns = profile_names(request_subject(request))
    if not owns:
        logger.debug("acl sessions: caller owns no profile — keeping the store's own fail-closed answer")
        return profile
    from hermes_cli.profiles import profile_exists

    if not profile_exists(owns[0]):
        logger.warning("acl sessions: the caller's own profile %r is not on disk — keeping the "
                       "launch store (row scope still applies)", owns[0])
        return profile
    return owns[0]


def profile_is_shared(profile: Optional[str]) -> bool:
    """Whether the ACL registry declares *profile* a SHARED one (``shared/service``).

    A shared profile is a runtime the whole team uses, so what was produced in it is team
    material: the owner's policy is "personal correspondence and personal profiles are isolated;
    everything the team produced is common". Its rows therefore are not one person's, even though
    each row carries the ``user_id`` stamp of whoever happened to run the turn.

    Fail-closed on every uncertain answer: no registry, ACL inactive, a broken registry
    (:class:`BindingsError`) or an unnamed profile all say "not shared", so the stamp filter stays
    exactly as strict as before instead of widening on a read failure.
    """
    text = str(profile or "").strip()
    if not text:
        return False
    try:
        from hermes_acl_bindings import BindingsError, load_cached
    except ImportError:  # registry module absent: nothing is declared shared
        return False
    try:
        registry = load_cached()
    except BindingsError as exc:
        logger.warning("acl sessions: bindings registry unusable — %r stays personal (%s)", text, exc)
        return False
    return bool(registry is not None and registry.is_shared(text))


def shared_access(scope: Optional[Sequence[str]], profile: Optional[str]) -> bool:
    """Whether *profile*'s rows are readable by this caller AS TEAM MATERIAL — every one of them.

    That is now reserved for the HOST OWNER (the shared runtime is theirs). Both halves are
    required: the profile must be registry-shared AND the caller must be the host owner. Any
    other verified person reads the shared store through
    :class:`~hermes_state_owner_scope.SharedRowScope` (own stamps, or machine rows whose stamp
    names no person — :func:`~hermes_state_owner_scope.is_human_stamp`), and an empty scope is
    "identity not established" — never team access.
    """
    if not scope or not profile_is_shared(profile):
        return False
    return scope_is_host_owner(scope)


def scope_is_host_owner(scope: Optional[Sequence[str]]) -> bool:
    """Whether *scope* is the host owner's stamp set (that caller is never narrowed)."""
    stamps = [str(stamp) for stamp in (scope or ()) if stamp]
    if not stamps:
        return False
    try:
        from gateway.owner_identity import host_owner_subject
    except Exception:  # CLI/script build without the gateway modules
        return False
    owner = str(host_owner_subject() or "")
    return bool(owner) and owner in stamps


def row_scope(scope: Optional[Sequence[str]], profile: Optional[str]) -> Optional[Any]:
    """The ``user_id`` scope for a LISTING of *profile*'s store.

    ``None`` (= no SQL owner predicate) when ACL is off — the legacy query, untouched — or when
    the caller is the HOST OWNER, whose shared runtime is not narrowed for them.

    A PERSONAL profile keeps *scope* verbatim: each row's own stamp decides, including the
    empty scope's ``1 = 0``.

    A REGISTRY-SHARED profile is a team runtime, not a container of one person's rows — but the
    transcripts in it are still somebody's. So its rows are admitted by
    :class:`~hermes_state_owner_scope.SharedRowScope`: the caller's own stamps OR a machine row
    whose stamp names no person (``source`` in ``MACHINE_SOURCES`` AND
    :func:`~hermes_state_owner_scope.is_human_stamp` is false). A human stamp is narrower than
    the machine source: a kanban/cron row carrying a concrete ``user_id`` belongs to that person
    and a colleague's conversation in the common runtime stays out. An empty scope yields
    machine rows only, never everything.
    """
    if scope is None:
        return scope
    if not profile_is_shared(profile):
        return scope
    if scope_is_host_owner(scope):
        # The shared runtime is the host owner's: nothing in it is somebody else's secret.
        return None
    from hermes_state_owner_scope import SharedRowScope

    return SharedRowScope(stamps=tuple(str(stamp) for stamp in (scope or ()) if stamp))


def row_outside(row: Any, scope: Optional[Sequence[str]], profile: Optional[str] = None) -> bool:
    """Whether a stored session row is OUTSIDE *scope* (``False`` for an unscoped caller).

    *profile* is the store the row came from; when it is registry-shared and the caller is the
    host owner, every row is team material and is in scope. Any other verified person reading a
    shared store is held to :func:`row_scope`'s rule — own stamps OR machine rows whose stamp
    names no person — so the detail route, the export route and the listing all answer from one
    comparison.
    """
    if scope is None:
        return False
    if shared_access(scope, profile):
        return False
    effective = scope if not profile_is_shared(profile) else row_scope(scope, profile)
    if effective is None:  # host owner over a shared store — everything is team material
        return False
    from hermes_acl_scope import row_outside_scope
    return row_outside_scope(row, effective)


def require_row(row: Any, scope: Optional[Sequence[str]], profile: Optional[str] = None) -> Any:
    """Return *row* when the caller may see it, else raise the same 404 a missing id gives.

    This is the CARD check: in a shared profile a machine-authored row (a kanban card run, a cron
    tick) whose stamp names no person is team work, so its row/status/metadata open for any
    verified person — a human stamp is the narrower claim and keeps the row its owner's. The
    transcript of that run is NOT part of the card — see :func:`transcript_scope`.
    """
    if row is None or row_outside(row, scope, profile):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return row


def transcript_scope(scope: Optional[Sequence[str]], profile: Optional[str] = None) -> Optional[Any]:
    """The scope deciding whether the BODY of a run may be read (its messages, files, snippets).

    Two levels, one seam: :func:`row_scope` answers "may I see this card", this answers "may I
    read what the run said". They differ for exactly one caller, and only in a REGISTRY-SHARED
    profile:

    * ``None`` (ACL off) — unscoped, the legacy single-user path, byte-identical.
    * the HOST OWNER of a shared profile — ``None``: the shared runtime is theirs.
    * a PERSONAL profile — *scope* verbatim (unchanged: already own stamps only).
    * any other verified person in a SHARED profile — their own stamps, with the machine arm
      DROPPED. A machine row whose stamp names no person stays visible as a card (it carries no
      human author to protect, and the team needs to see that a card ran), but its transcript is
      somebody's work product at best and often a credential at worst: a ``uid:1001`` kanban file
      holds tool output, and a cron row the scheduler's. Own stamps only means an empty scope
      reads no transcript at all.

    The result is a plain tuple (never a :class:`SharedRowScope`) so no store layer can widen it
    back to the machine arm by accident.
    """
    if scope is None:
        return None
    if not profile_is_shared(profile):
        return scope
    if scope_is_host_owner(scope):
        return None
    return tuple(str(stamp) for stamp in (scope or ()) if stamp)


def transcript_outside(row: Any, scope: Optional[Sequence[str]], profile: Optional[str] = None) -> bool:
    """Whether the TRANSCRIPT of *row* is outside the caller's read scope (``True`` = refuse)."""
    if scope is None:
        return False
    if shared_access(scope, profile):
        return False
    effective = transcript_scope(scope, profile)
    if effective is None:  # host owner over a shared store — the transcript is theirs too
        return False
    from hermes_acl_scope import row_outside_scope
    return row_outside_scope(row, effective)


def require_transcript(row: Any, scope: Optional[Sequence[str]], profile: Optional[str] = None) -> Any:
    """Return *row* when its transcript may be read, else raise the same 404 a missing id gives.

    Same body as :func:`require_row`'s refusal: a card that is visible but whose transcript is
    not must not become a directory of ids (404 indistinguishable from "no such session").
    """
    if row is None or transcript_outside(row, scope, profile):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return row


def strip_foreign_previews(rows: Iterable[Any], scope: Optional[Sequence[str]],
                           profile: Optional[str] = None) -> Iterable[Any]:
    """Blank the ``preview`` of every row whose transcript the caller may not read.

    A list row's ``preview`` is the first human prompt of the conversation — body, not card. It
    rides the same rule as :func:`transcript_outside`; the row itself stays in the page (its id,
    title, source, counters are the card). *profile* defaults to the row's own ``profile`` stamp,
    which is what the cross-profile fan-out routes set on every row.
    """
    if scope is None:
        return rows
    out = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("preview"):
            out.append(row)
            continue
        if transcript_outside(row, scope, profile or row.get("profile")):
            # Copy, never mutate: the row may be a cached slice shared by another caller's scope.
            row = {**row, "preview": ""}
        out.append(row)
    return out


def visible_row(row: Any, scope: Optional[Sequence[str]], profile: Optional[str] = None) -> bool:
    """``True`` when *row* exists and is inside *scope*."""
    return row is not None and not row_outside(row, scope, profile)


def scoped_ids(ids: Iterable[str], db, scope: Optional[Sequence[str]],
               profile: Optional[str] = None) -> list[str]:
    """Keep only the *ids* whose stored row is inside *scope* (unscoped callers keep all)."""
    wanted = [str(value) for value in ids if value]
    if scope is None:
        return wanted
    kept: list[str] = []
    for session_id in wanted:
        if visible_row(db.get_session(session_id), scope, profile):
            kept.append(session_id)
    return kept


def refuse_writes(request: Request) -> None:
    """A NON-owner may not run a store-wide destructive session route.

    ``POST /api/sessions/prune``, ``DELETE /api/sessions/empty``, ``POST /api/sessions/bulk-delete``
    and ``POST /api/sessions/owner-backfill`` act on rows of every owner by construction. Their
    per-row filter is a weaker promise than their wording, so the store-wide ones stop at the
    owner; a non-owner simply does not get that affordance (the sidebar's per-session delete,
    which IS owner-scoped, stays). ``403`` here is right: nothing about a session id leaks.
    """
    from hermes_acl_scope import acl_enabled, request_is_host_owner
    if not acl_enabled():
        return
    if request_is_host_owner(request):
        return
    raise HTTPException(status_code=403, detail="owner_only")



# ────────────────────────────────────────────────────────────────────────────
# ``?profile=`` on the NON-session dashboard surfaces (config / analytics /
# cron) — the same ONE policy, applied where the profile arrives from the
# REQUEST instead of from a session row.
#
# The seams above scope ROWS of a store. A different class of route picks a
# profile's HOME (``?profile=``): the raw-config editor reads and WRITES
# ``profiles/<name>/config.yaml``, the analytics pages open that profile's
# ``state.db``, and the cron routes list/create jobs in its ``cron/jobs.json``.
# Those routes were written for a single-user host and took the name on trust,
# so one login could read another person's YAML and cron prompts and OVERWRITE
# their config. Every one of them now asks this one seam.
#
# The rule is ``hermes_acl_profiles`` (step 5), not a second policy:
#   * ``acl.multi_user`` off, or the host OWNER        — unchanged (legacy host);
#   * a profile the caller's record names, or a
#     registry-SHARED one (``shared/service``)         — allowed;
#   * anybody else's personal root                     — **404**, byte-identical
#     to a name that does not exist, so the refusal is not a roster oracle.
# ``None``/``""`` (no name sent) is always allowed: that is the caller's own
# effective home, and the profile-scope helper resolves it exactly as before.
# A WRITE also needs ``hermes_acl_profiles.require_writable``: using a SHARED
# runtime never means reconfiguring it (403 profile_read_only).
#
# The routes call these helpers directly rather than declaring
# ``profile: str = Depends(...)``: the raw-config editor takes its target in the
# BODY as well as the query string (both must be gated), and several existing
# tests ``await`` the handlers directly with no request object — a signature that
# keeps ``profile`` where it was and only ADDS ``request: Request = None``
# preserves both. It is still ONE seam: every route ends up in this module.
_ACL_ALL = "all"


def request_profile_allowed(request: Optional[Request], profile: Optional[str]) -> bool:
    """Whether this request may act on *profile* (see the module note above)."""
    if request is None:
        # No request = an in-process call (unit tests, internal callers), never an
        # attacker-supplied one: the same "unscoped" answer ``session_scope`` gives.
        return True
    name = str(profile or "").strip()
    if not name or name.lower() == _ACL_ALL:
        # No name = the caller's own effective home; ``all`` is narrowed by the
        # listing itself (see scoped_profile_names), never opened wholesale.
        return True
    from hermes_acl_profiles import request_allows

    return bool(request_allows(request, name))


def require_request_profile(request: Optional[Request], profile: Optional[str]) -> Optional[str]:
    """Refuse a ``?profile=`` the caller may not use, with the 404 a bad name gets.

    Returns *profile* unchanged when allowed, so a route can write
    ``profile = require_request_profile(request, profile)`` and keep one value.
    """
    if request_profile_allowed(request, profile):
        return profile
    from hermes_acl_profiles import require_visible

    require_visible(request, str(profile or "").strip())  # raises the shared 404
    return profile  # pragma: no cover - require_visible always raises here


def require_request_profile_write(request: Optional[Request], profile: Optional[str]) -> Optional[str]:
    """Like :func:`require_request_profile`, and then refuse a SHARED profile.

    Reconfiguring a shared runtime is the host owner's alone: a person USES
    ``02-hermes-platform``, they do not rewrite its ``config.yaml`` or plant cron
    jobs in it. Two distinct refusals (both from ``hermes_acl_profiles``): an
    invisible profile answers 404 like a bad name; a visible-but-shared one
    answers 403 ``profile_read_only``.
    """
    require_request_profile(request, profile)
    name = str(profile or "").strip()
    if not name or name.lower() == _ACL_ALL:
        return profile
    from hermes_acl_profiles import require_writable

    require_writable(request, name)
    return profile


def scoped_profile_names(request: Optional[Request]) -> Optional[tuple[str, ...]]:
    """The profiles this request may LIST, or ``None`` when it is unscoped.

    ``None`` (``acl.multi_user`` off, or the host owner) means the legacy
    cross-profile answer, unchanged. A person gets exactly the profiles their
    registry record names plus the SHARED ones — the same set
    ``hermes_acl_profiles.visible_profiles`` answers for the roster.
    """
    from hermes_acl_profiles import multi_user_enabled, request_is_owner, visible_profiles
    from hermes_acl_results import request_subject

    if request is None or not multi_user_enabled() or request_is_owner(request):
        return None
    from hermes_cli.profiles import list_profile_names

    return tuple(visible_profiles(request_subject(request), list_profile_names()))


def narrow_listing_profile(
    request: Optional[Request], profile: Optional[str],
) -> tuple[Optional[str], Optional[tuple[str, ...]]]:
    """Resolve a LISTING route's ``?profile=`` to ``(requested, allowed_names)``.

    * a NAMED profile — the visibility check runs (foreign -> 404), and the
      answer is ``(name, None)``: the handler lists exactly that store;
    * ``all``/none with the owner or ``acl.multi_user`` off — ``(profile, None)``,
      the legacy fan-out unchanged;
    * ``all``/none for a person — ``(profile, <their visible names>)`` so the
      fan-out visits only the stores the caller may read (a narrowed ``all``),
      never widening it.
    """
    name = str(profile or "").strip()
    if name and name.lower() != _ACL_ALL:
        return require_request_profile(request, profile), None
    return profile, scoped_profile_names(request)


def resolve_scoped_profile(request: Optional[Request], profile: Optional[str]) -> Optional[str]:
    """The home a SINGLE-profile route acts on (config raw, usage, models).

    * a NAMED profile — :func:`require_request_profile` (foreign -> 404);
    * NONE — ``hermes_acl_results.resolve_profile``: a person's own first root
      instead of the process's launch home (the launch home is the owner's, so
      leaving it in place let a person read the owner's ``config.yaml`` and
      ``state.db`` aggregates by simply omitting ``?profile=``).

    Unscoped (``acl.multi_user`` off, or the owner) is byte-for-byte the legacy
    answer: the name as sent, ``None`` included.
    """
    if request is None:
        return profile
    name = str(profile or "").strip()
    if name and name.lower() != _ACL_ALL:
        return require_request_profile(request, profile)
    from hermes_acl_results import resolve_profile

    return resolve_profile(request, name or None)

