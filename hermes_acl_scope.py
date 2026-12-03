"""Owner scope for session history: who may see which ``sessions.user_id`` row.

One switch, one rule, one place. ``acl.enabled`` (config.yaml, default ``false``) decides whether
session history is scoped to its owner at all:

* ``false`` — every read path keeps its exact previous behaviour: the listing, the HTTP API and
  ``session_search`` add no owner predicate, so a single-user installation (and every CLI / desktop
  / TUI surface of the host owner) is untouched.
* ``true`` — a read path resolves the subject of the CALLER and reduces it to the stored owner
  stamps that subject may hold (:func:`owner_stamps`); the store then filters rows by exact match
  against that set. A caller whose subject cannot be established gets an EMPTY scope, which the
  store turns into ``1 = 0`` (fail closed), never into "unrestricted".

Two caller surfaces, two sources of truth:

* HTTP (``/api/sessions*``) — the profile-scoped Bearer key authenticates the PROFILE, not a person
  inside it, so the identity must arrive from a channel the deployment declares trusted
  (``acl.identity_trust``). With the default ``untrusted`` the subject is never read: an unsigned
  header is a self-declaration, and honouring it would let anyone holding the shared key read
  anyone's history.
* The agent's own tools (``session_search``) — ``HERMES_SESSION_ACTOR_ID`` is who asked THIS turn.
  It is not ``HERMES_SESSION_USER_ID``: that one is the session ROUTE and is deliberately empty in
  a shared chat (Telegram observe mode). ``get_session_env`` re-reads the actor through the turn
  event, so a turn MERGED from two senders (``MessageEvent.absorb_turn_input``) reports no actor —
  and a merged turn has no single owner, so it sees no history.

Known limitation, stated rather than papered over: a group chat has no per-member history check.
The profile decides that a group chat is served (:func:`is_shared_chat`), and a member's own
sessions remain visible to the bot that serves the group; there is no channel-membership lookup
here (no live platform API in this path), so membership is NOT verified.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Sequence

if TYPE_CHECKING:  # the scope object lives in the store layer; import only for typing
    from hermes_state_owner_scope import SharedRowScope

logger = logging.getLogger(__name__)

ACL_SECTION = "acl"
#: Identity header the deployment may configure as trusted (``acl.identity_header``).
DEFAULT_IDENTITY_HEADER = "X-Hermes-User-Id"
#: ``acl.identity_trust`` values: only ``trusted-proxy`` admits a header identity.
TRUST_TRUSTED_PROXY = "trusted-proxy"


def _cfg(*keys: str, default: Any = None) -> Any:
    """``config.yaml`` value at *keys*, *default* on any failure (config is never fatal here)."""
    try:
        from hermes_cli.config import cfg_get, load_config
        return cfg_get(load_config(), *keys, default=default)
    except Exception:  # a broken config must not break a read path
        logger.debug("acl scope: config unavailable for %s", ".".join(keys), exc_info=True)
        return default


def _shipped_default(section: str, key: str) -> Any:
    """The value ``DEFAULT_CONFIG`` ships for ``section.key``, or a private sentinel."""
    try:
        from hermes_cli.config_defaults import DEFAULT_CONFIG
        return DEFAULT_CONFIG.get(section, {}).get(key, _UNSET)
    except Exception:
        return _UNSET


#: Keys whose shipped default is NOT a declaration about the deployment: they are inherited from
#: the root ``config.yaml`` unless the profile's own file says otherwise.
_INHERITED_DEPLOYMENT_KEYS = frozenset({("acl", "enabled"), ("acl", "multi_user")})
_UNSET = object()


def _user_layer_flag(section: str, key: str, config_path=None) -> Optional[bool]:
    """One config file's USER layer flag, or ``None`` when that file is silent about it.

    The user layer (not the merged config) is what distinguishes "off" from "unset": the
    shipped ``DEFAULT_CONFIG`` already carries the ``acl`` section, so a merged read answers
    ``False`` for every home that simply never mentioned it.

    A frozen-policy worker reads its OWN layer from the snapshot it bound, and the snapshot is
    built from the merged config — so it carries the shipped ``acl.enabled: false`` whether or
    not the profile ever mentioned it. For the deployment keys in
    :data:`_INHERITED_DEPLOYMENT_KEYS` such a value is not a profile decision: it is the
    default echoing back. Then the REAL file decides (``None`` when it is silent, so the root
    value is inherited). An explicit non-default value, or any value read from a real file,
    still wins.
    """
    from hermes_cli.config import get_config_path
    from hermes_cli.config_effective import load_user_config_effective

    path = config_path if config_path is not None else get_config_path()
    try:
        from agent.safe_worker_policy import worker_config_snapshot
        from hermes_cli.config_effective import _same_file

        frozen = (worker_config_snapshot() is not None
                  and _same_file(path, get_config_path()))
    except Exception:  # no agent package (installer tail): an ordinary file read is the answer
        frozen = False
    layer = load_user_config_effective(path)
    flag: Optional[bool]
    try:
        block = layer.get(section) if isinstance(layer, dict) else None
        flag = bool(block.get(key)) if isinstance(block, dict) and key in block else None
    except Exception:  # an unreadable layer is "silent", never "on"
        logger.debug("acl scope: user layer unreadable for %s.%s", section, key, exc_info=True)
        return None
    if not frozen or flag is None or (section, key) not in _INHERITED_DEPLOYMENT_KEYS:
        return flag
    shipped = _shipped_default(section, key)
    if shipped is _UNSET or flag != bool(shipped):
        return flag  # the snapshot says something the shipped default does not: a real choice
    try:
        from hermes_cli.config_backend import read_config_doc
    except ImportError:
        return flag
    try:
        raw = read_config_doc(Path(path))
    except FileNotFoundError:
        return None  # no real profile file at all: the profile is silent
    except Exception:
        logger.debug("acl scope: real user file unreadable for %s.%s", section, key, exc_info=True)
        return None
    real = raw.get(section) if isinstance(raw, dict) else None
    if isinstance(real, dict) and key in real:
        return bool(real.get(key))
    return None  # the profile is silent: inherit the root (the caller's next step)


def _deployment_flag(key: str, default: bool = False) -> bool:
    """An ACL flag that a profile home INHERITS from the root ``config.yaml``.

    ``acl.enabled`` / ``acl.multi_user`` are deployment decisions, not per-profile tastes. A
    profile home whose own ``config.yaml`` says nothing about them must answer what the root
    says — otherwise every per-profile process (a profile-scoped socket, an ``owner_scope``d
    worker, the sidebar fan-out that opens each profile's store) reports "off" and the
    owner-scoped listing silently degrades to "every row", which is the leak the ACL exists to
    prevent. An explicit value in the profile's own file still wins: that is a deliberate act.
    """
    own = _user_layer_flag(ACL_SECTION, key)
    if own is not None:
        return own
    try:
        from hermes_cli.config import get_config_path
        from hermes_constants import get_default_hermes_root

        root_config = Path(get_default_hermes_root()) / "config.yaml"
        if root_config != Path(get_config_path()):
            inherited = _user_layer_flag(ACL_SECTION, key, root_config)
            if inherited is not None:
                return inherited
    except Exception:  # no root resolvable: fall through to the merged read
        logger.debug("acl scope: root config unresolvable for %s", key, exc_info=True)
    return bool(_cfg(ACL_SECTION, key, default=default))


def acl_enabled() -> bool:
    """Whether session history is owner-scoped. Absent/false = the legacy unscoped behaviour.

    Inherited from the ROOT ``config.yaml`` exactly like ``acl.multi_user``
    (:func:`hermes_acl_identity.multi_user_enabled`): a profile home that does not set it must
    not switch owner scoping off for the store it serves.
    """
    return _deployment_flag("enabled", default=False)


def acl_enabled_is_inherited(hermes_home: Optional[Path] = None) -> bool:
    """True when ``hermes_home``'s effective ``acl.enabled`` comes from the ROOT, not its own file.

    This is exactly the condition under which inheritance changes behaviour: the profile states
    nothing (:data:`_user_layer_flag` is ``None``, so the old merged read answered ``false``) and
    the root answers ``true``. A profile that says ``enabled: false`` or ``true`` itself returns
    ``False`` — that is a deliberate act, and reporting it as an inherited flip would be a lie.

    Used by the gateway startup log (:func:`gateway.run_startup._start_log_acl_inheritance`) so a
    ``false → true`` flip is announced once at boot instead of being investigated after a restart.
    Never raises: an unreadable layer means "not an inherited flip".
    """
    try:
        from hermes_constants import get_default_hermes_root

        root_config = Path(get_default_hermes_root()) / "config.yaml"
        own_path = Path(hermes_home) / "config.yaml" if hermes_home is not None else _config_path()
        if own_path == root_config:
            return False
        if _user_layer_flag(ACL_SECTION, "enabled", own_path) is not None:
            return False
        return bool(_user_layer_flag(ACL_SECTION, "enabled", root_config))
    except Exception:  # an unreadable layer is never reported as a behaviour change
        logger.debug("acl scope: inheritance probe failed for %s", hermes_home, exc_info=True)
        return False


def _config_path() -> Path:
    from hermes_cli.config import get_config_path
    return Path(get_config_path())


def identity_trust() -> str:
    """How a header identity is trusted; only ``trusted-proxy`` (a verifying proxy in front) admits one."""
    return str(_cfg(ACL_SECTION, "identity_trust", default="untrusted") or "untrusted").strip().lower()


def identity_header() -> str:
    """Header carrying the caller's owner stamp when ``identity_trust`` declares one trusted."""
    return str(_cfg(ACL_SECTION, "identity_header", default=DEFAULT_IDENTITY_HEADER) or DEFAULT_IDENTITY_HEADER)


def owner_stamps(identity: Optional[str]) -> list[str]:
    """The stored ``sessions.user_id`` values that name *identity* — exact stamps, never prefixes.

    A gateway stores an owner as the sending user's platform id (``111`` for Telegram user 111,
    ``tg:111`` in a deployment that prefixes the transport) and, for a signed-in surface, the
    ``auth:v1:[provider, issuer, user]`` subject :func:`gateway.session_identity.authenticated_subject`
    mints. The same person therefore owns rows under more than one stamp, and the mapping is taken
    from the identity formats themselves rather than guessed:

    * the identity as given, and — in multi-user mode — the subject a *login* resolves to
      (``hermes_acl_identity.resolve_subject``: ``anna`` → ``person/anna``), so a proxy that names
      a person by their login scopes exactly as a dashboard sign-in does;
    * for an ``auth:v1:[provider, issuer, user]`` subject, the login label
      ``<provider>:<user>`` (what ``hermes serve`` stamps on a desktop row) and the bare ``user``
      (the platform id a messaging row keeps);
    * every stamp the bindings registry records for the SAME PERSON (``hermes_acl_bindings``):
      the owner's ``uid:<n>``, ``cron-owner`` and Telegram id live on their own record, which is
      what keeps the sessions created before step 3 visible to the person they belong to.

    Anything else contributes only itself. No wildcard, no prefix match: an unrecognised stamp
    simply does not match, which fails closed.
    """
    text = (identity or "").strip()
    if not text:
        return []
    stamps: list[str] = [text]
    stamps.extend(_identity_subject_stamps(text))
    try:
        from gateway.session_identity import parse_authenticated_subject
        parts = parse_authenticated_subject(text)
    except Exception:  # a non-gateway caller (CLI tool) has no session_identity
        parts = None
    if parts is not None:
        provider, _issuer, user = (part.strip() for part in parts)
        if provider and user:
            stamps.append(f"{provider}:{user}")
        if user:
            stamps.append(user)
            # The registry records a messaging person under its transport prefix (``tg:<id>``),
            # while the gateway's own subject form uses the provider name (``telegram:<id>``).
            # ``person_stamps`` keys on the RECORDED form, so without it the person's record is
            # never found and their own profile home never enters their download roots.
            recorded = _REGISTRY_PREFIX_BY_PROVIDER.get(provider.lower())
            if recorded:
                stamps.append(f"{recorded}:{user}")
            # A dashboard login labels the person by its login (``maksim.matrosov``) while the
            # registry and every row use ``person/maksim.matrosov``; resolving the LOGIN to its
            # subject is what keeps a signed-in person's own profile home in their roots.
            stamps.extend(_identity_subject_stamps(user))
    for stamp in list(stamps):
        stamps.extend(_binding_stamps(stamp))
    # A stored row and the registry record that owns it must name the SAME person in the same
    # FORM, or the owner's own Telegram chat is hidden from them. The registry records a messaging
    # person either prefixed (``tg:241213869``) or, for a bootstrapped owner, as the BARE id
    # (``125805788``); the gateway row carries whichever form was canonical when it was written.
    # Both directions are therefore derived — and ONLY from a stamp the registry itself recorded,
    # which keeps this exact (no prefix match) and leaves an identity the registry does not name
    # holding nothing but itself.
    for stamp in list(stamps):
        for recorded in _binding_stamps(stamp):
            for mirror in _platform_id_forms(recorded):
                stamps.append(mirror)
    seen: list[str] = []
    for stamp in stamps:
        if stamp and stamp not in seen:
            seen.append(stamp)
    return seen


# The transport prefix the ACL bindings registry records for a messaging provider. ``person_stamps``
# matches the RECORDED subject form, not the gateway's ``<provider>:<id>`` subject, so this mapping is
# what lets a Telegram person's own record (and therefore their profile home) be found.
_REGISTRY_PREFIX_BY_PROVIDER = {"telegram": "tg"}


def _platform_id_forms(stamp: str) -> list[str]:
    """The OTHER stored form of a Telegram stamp: ``tg:125805788`` → ``['125805788']`` and back.

    A registry record names its person in ONE form — prefixed (``tg:241213869``, what
    ``telegram_subject`` writes for a bound person) or bare (``125805788``, what the owner
    bootstrap wrote) — while a stored row carries whichever form was canonical when it was
    written (and, before that change, always the bare id). Folding both directions here is what
    keeps the owner's own rows visible whichever form either side happens to hold.

    Only the Telegram prefix is folded: it is the form this install's registry records
    (``telegram_subject``) while the gateway stamps the raw id on the row. A mirror is emitted
    only when the remaining/whole text is entirely digits, so an ``auth:v1:...`` or ``uid:1001``
    stamp never contributes a second, unrelated stamp. The input stamp itself is NOT returned —
    the caller already holds it.
    """
    text = (stamp or "").strip()
    if not text:
        return []
    prefix, sep, rest = text.partition(":")
    if sep and prefix.strip().lower() == "tg":
        bare = rest.strip()
        return [bare] if bare.isdigit() else []
    if ":" not in text and text.isdigit():
        return [f"tg:{text}"]
    return []


def _identity_subject_stamps(identity: str) -> list[str]:
    """The stamps a multi-user login resolves to (``anna`` → ``person/anna``); ``[]`` otherwise.

    Only consulted while ``acl.multi_user`` is on: with the flag off a login string is opaque, and
    turning it into a subject would change a scope nobody asked to change.
    """
    try:
        from hermes_acl_identity import multi_user_enabled, resolve_subject

        if not multi_user_enabled():
            return []
        subject = resolve_subject(identity, fallback="")
    except Exception:  # health: allow BLE001 -- a stripped build has no identity module; the
        # legacy stamp list is then the whole answer, which is the pre-step-3 behaviour.
        logger.debug("acl scope: login→subject resolution unavailable", exc_info=True)
        return []
    return [subject] if subject and subject != identity else []


def _binding_stamps(identity: str) -> list[str]:
    """Every stamp of *identity*'s person per the bindings registry.

    Propagates :class:`hermes_acl_bindings.BindingsError` while ``acl.enabled`` so the caller denies
    (see :func:`request_owner_scope`): a registry that cannot be validated must stop the rights
    check, not shrink the answer to one stamp and quietly hide the owner's history. With ACL off a
    broken file changes nothing, so the registry reports absence instead.
    """
    try:
        from hermes_acl_bindings import person_stamps
        return list(person_stamps(identity))
    except ImportError:  # a stripped-down build without the registry module
        logger.debug("acl scope: hermes_acl_bindings unavailable", exc_info=True)
        return []


def merged_scope(stamps: Sequence[str]) -> list[str]:
    """Dedupe an ordered owner-stamp collection, dropping empties (order preserved)."""
    out: list[str] = []
    for stamp in stamps:
        text = (stamp or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def caller_subject() -> str:
    """The subject of the running turn: ``HERMES_SESSION_ACTOR_ID`` (who asked), never the route id.

    ``get_session_env`` is the one reader that also consults the turn event, so a turn into which a
    second sender's input was folded reports an EMPTY actor here — exactly the case that must see
    nothing rather than "the first sender's" history.
    """
    try:
        from gateway.session_context import get_session_env
        return str(get_session_env("HERMES_SESSION_ACTOR_ID", "") or "").strip()
    except Exception:  # CLI / script context without the gateway modules
        import os
        return str(os.getenv("HERMES_SESSION_ACTOR_ID", "") or "").strip()


def _turn_platform() -> str:
    """The transport of the running turn (``telegram``/``discord``/…), else ``""``.

    Read alongside the actor because the OWNER-STAMP folding below is per transport: a bare
    numeric id means a Telegram person only on a Telegram turn, so the platform must come from
    the same bound context as the subject rather than be guessed from the id's shape.
    """
    try:
        from gateway.session_context import get_session_env
        return str(get_session_env("HERMES_SESSION_PLATFORM", "") or "").strip().lower()
    except Exception:  # CLI / script context without the gateway modules
        import os
        return str(os.getenv("HERMES_SESSION_PLATFORM", "") or "").strip().lower()


def turn_owner_scope(subject: str, platform: str) -> list[str]:
    """The owner stamps a turn's *subject* may hold, CANONICAL FORM INCLUDED, for *platform*.

    A Telegram turn binds its actor with the sender's BARE id (``543447681``), while the row the
    same turn writes carries the canonical stamp (``tg:543447681``, ``session_owner_stamp``). The
    registry names that person ``tg:<id>``, so :func:`owner_stamps` of the bare id resolves to
    nothing registered and the turn cannot read the row it just wrote. Both forms are therefore
    resolved and merged — the canonical one for the new row, the bare one for the rows written
    before the canonicalisation — which is what makes a turn's own history readable in both.

    The widening is deliberately PLATFORM-GATED and lives here rather than in
    :func:`owner_stamps`: a bare numeric id is a Discord/Slack id too, and folding it into a
    ``tg:`` stamp on those transports would let a Discord sender numerically equal to a
    registered Telegram id inherit that person's history. Only a Telegram turn folds.

    A subject that is not a bare numeric id (already ``tg:``-stamped, an ``auth:v1:[...]``
    dashboard subject, ``uid:1001``) is resolved exactly as before, so no other surface changes.
    """
    text = (subject or "").strip()
    if not text:
        return owner_stamps(text)
    if (platform or "").strip().lower() != "telegram" or not text.isdigit():
        return owner_stamps(text)
    merged: list[str] = []
    for stamp in [*owner_stamps(text), *owner_stamps(f"tg:{text}")]:
        if stamp and stamp not in merged:
            merged.append(stamp)
    return merged


def caller_owner_scope() -> Optional[list[str]]:
    """Owner scope for a tool read: ``None`` when unscoped, else the stamps (possibly empty).

    ``None`` (no filter at all) only while ``acl.enabled`` is false. With it on, the subject must be
    established: an empty subject yields ``[]``, which the store renders as ``1 = 0``. A bindings
    registry that cannot be validated also yields ``[]`` — the rights check refuses instead of
    falling back to the narrower stamp set.

    The subject is canonicalised for its own transport (:func:`turn_owner_scope`) so a Telegram
    turn compares the same ``tg:<id>`` form its row was written with.
    """
    if not acl_enabled():
        return None
    try:
        return turn_owner_scope(caller_subject(), _turn_platform())
    except _bindings_errors() as exc:
        logger.warning("acl scope: bindings registry unusable — DENYING session history (%s)", exc)
        return []


def request_owner_scope(request: Any) -> Optional[list[str]]:
    """Owner scope for one HTTP request: ``None`` when unscoped, else stamps (possibly empty).

    The caller is resolved from the STRONGEST identity the request already carries, in this order:

    * a verified native grant (``request.state.native_http_principal``) — the Desktop's own
      private one-use ticket;
    * a verified dashboard login (``request.state.session``) — the cookie/bearer session the
      auth gate attached, whose subject is the person who signed in;
    * ``acl.identity_trust``'s identity header — read ONLY when a trusted proxy is declared,
      because the profile key alone authenticates a profile and an unsigned header under a shared
      key is a self-declaration.

    Under the default trust level with no verified identity this returns ``[]`` (fail closed) as
    soon as scoping is on, which is deliberate: an installation that enables ``acl.enabled``
    without declaring how identities are trusted must not serve anyone's history, and must say so.
    A broken bindings registry is the same class of failure and returns ``[]`` as well.
    """
    if not acl_enabled():
        return None
    subject = request_identity_subject(request)
    if subject is not None:
        try:
            return owner_stamps(subject)
        except _bindings_errors() as exc:
            logger.warning("acl scope: bindings registry unusable — DENYING this request (%s)", exc)
            return []
    if identity_trust() != TRUST_TRUSTED_PROXY:
        logger.warning(
            "acl.enabled is true but acl.identity_trust is %r and the request carries no verified "
            "dashboard identity; refusing it (session history stays closed). Configure "
            "acl.identity_trust=trusted-proxy behind a proxy that sets %s.",
            identity_trust(), identity_header())
        return []
    headers = getattr(request, "headers", None)
    value = headers.get(identity_header(), "") if headers is not None else ""
    try:
        return owner_stamps(value)
    except _bindings_errors() as exc:
        logger.warning("acl scope: bindings registry unusable — DENYING this request (%s)", exc)
        return []


def request_identity_subject(request: Any) -> Optional[str]:
    """The verified subject a request acts as, or ``None`` when it carries no verified identity.

    Three stitched identities are compared: the native HTTP grant and the dashboard login, whose
    subjects must AGREE when both are present (a mismatch is not "one of them is right") — an
    ambiguous request is refused with ``""``, the fail-closed sentinel every scope resolver turns
    into "no rows". No header is read here: this is the verified half of
    :func:`request_owner_scope`.
    """
    state = getattr(request, "state", None)
    native = getattr(state, "native_http_principal", None)
    session = getattr(state, "session", None)
    subjects: list[str] = []
    if native is not None:
        subject = str((native or {}).get("subject") or "").strip()
        subjects.append(subject)
    if session is not None:
        from gateway.owner_identity import principal_subject
        subjects.append(str(principal_subject({
            "user_id": getattr(session, "user_id", ""),
            "provider": getattr(session, "provider", ""),
            "issuer": getattr(session, "issuer", "")}) or "").strip())
    if not subjects:
        return None
    first = subjects[0]
    if any(other != first for other in subjects[1:]):
        logger.warning("acl scope: native grant and dashboard login name different subjects — DENYING")
        return ""
    return first


def request_is_host_owner(request: Any) -> bool:
    """Whether the request's verified identity is the host owner ([] free access to nothing else)."""
    subject = request_identity_subject(request)
    if not subject:
        return False
    from gateway.owner_identity import is_host_owner
    return is_host_owner(subject)



def _bindings_errors() -> tuple[type[BaseException], ...]:
    """The exception tuple the registry raises for a file it cannot trust.

    Resolved at call time so a build without ``hermes_acl_bindings`` still imports this module; an
    always-match fallback keeps the ``except`` clause valid but never fires for that build.
    """
    try:
        from hermes_acl_bindings import BindingsError
        return (BindingsError,)
    except ImportError:
        return (_NeverRaised,)


class _NeverRaised(Exception):
    """Placeholder so the ``except`` clause stays valid when the registry module is absent."""


def row_outside_scope(session: Any, scope: Sequence[str] | "SharedRowScope") -> bool:
    """Whether a stored session row falls OUTSIDE an owner scope (``True`` = must not be served).

    Exact match against the row's ``user_id`` stamp — the same comparison the SQL listing makes
    (``COALESCE(s.user_id, '') IN (...)``), so the open/delete path and the listing cannot disagree.
    A row carrying NO owner stamp is outside every scope: an owner-scoped surface refuses to
    disclose a transcript nobody's identity claims.

    *scope* may be a :class:`hermes_state_owner_scope.SharedRowScope` (a registry-shared profile):
    then a row is inside when its stamp is the caller's OR its ``source`` is a machine one AND its
    stamp names no person — the same OR arm the SQL listing builds, so the detail route and the
    list cannot disagree either. The human stamp is the narrower claim and wins: a machine-source
    row carrying a person's stamp is that person's row, not team material.
    """
    from hermes_state_owner_scope import SharedRowScope, is_human_stamp

    if isinstance(scope, SharedRowScope):
        try:
            source = str((session or {}).get("source") or "")
            stored_stamp = str((session or {}).get("user_id") or "")
        except Exception:  # a non-mapping row is outside any scope
            return True
        stamps = set(scope.stamps)
        if source and source in set(scope.machine_sources) and not is_human_stamp(stored_stamp):
            return False
        if not stamps:
            return True
    else:
        stamps = set(scope)
    stored = ""
    try:
        stored = str((session or {}).get("user_id") or "")
    except Exception:  # a non-mapping row is outside any scope
        return True
    return not (stored and stored in stamps)


def is_shared_chat(chat_type: Optional[str]) -> bool:
    """Whether *chat_type* names a chat several people share (group / forum / channel).

    A membership check does not exist on this path (see the module docstring): this predicate says
    only that the transport delivers a shared chat, never that a given person belongs to it.
    """
    return str(chat_type or "").strip().lower() in {"group", "forum", "channel", "supergroup"}


def describe_scope(scope: Optional[list[str]]) -> str:
    """Short human/audit form of a scope for logs (never a transcript)."""
    if scope is None:
        return "unscoped(acl.disabled)"
    return "scope=" + json.dumps(scope, ensure_ascii=False)
