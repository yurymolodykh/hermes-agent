"""Who a kanban card was ordered by, and where that person is reached.

A card's ``created_by`` used to be the *surface* that made it (``"dashboard"``, a profile
name) instead of the person who asked for the work, so the delivery pipeline had nobody to
address: the notifier could only fan out to whatever chat the creating session happened to
be, and a card created in the web interface reached no one at all.

This module is the one policy both surfaces share:

* :func:`creator_label` — what to persist in ``created_by``: the caller's verified subject
  when multi-user identity is on and it resolves, else the legacy surface label. Multi-user
  OFF answers the legacy label byte for byte, so the flag stays additive.
* :func:`delivery_addresses` — the platform chats that subject is provably reachable on,
  taken from the ACL bindings registry (``subjects: ["tg:<id>"]``), never guessed from a
  display name or a header.
* :func:`notify_targets` — the ``add_notify_sub`` kwargs for that person, stamped with
  ``notifier_profile`` of the gateway that serves the transport. The orchestrator profile is
  the *second* address for the same card, never a replacement: its subscription is written
  by the caller's own session path, unchanged.

Nothing here writes a subscription: the two call sites decide whether one is allowed.
The one thing this module does write is a refusal row in the delivery journal when an
address has no owning profile (t_324c99a1) — a refused customer is a loud row naming
who was refused, never a silent ``default`` stamp that no notifier lane claims.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Registry subject stamps that name a reachable chat: ``tg:<telegram user id>``. A stamp with
# no chat behind it (``uid:<n>``, ``cron-owner``) is a scope label, not a destination.
_STAMP_PLATFORMS = (("tg:", "telegram"),)

# Telegram: a user id is also the DM chat id, so the stamp carries the whole address.
_DM_PLATFORM_PREFIX = {"telegram": ""}

LEGACY_DASHBOARD_LABEL = "dashboard"


def _multi_user() -> bool:
    try:
        from hermes_acl_identity import multi_user_enabled

        return bool(multi_user_enabled())
    except Exception:  # health: allow BLE001 -- an unreadable flag must not enable the boundary
        logger.debug("kanban customer: multi_user flag unreadable", exc_info=True)
        return False


def creator_label(surface: str, request: Any = None) -> str:
    """``created_by`` for a card created on *surface* by *request*'s caller.

    Multi-user ON with a verified subject: the subject. Anything else — the flag off, no
    request (CLI/cron/tests), or a request carrying no identity — keeps *surface*, which is
    the exact value the pre-multi-user build wrote.
    """
    if _multi_user():
        try:
            from hermes_acl_results import request_subject

            subject = str(request_subject(request) or "").strip()
        except Exception:  # health: allow BLE001 -- an identity lookup failure is "no identity"
            logger.debug("kanban customer: subject resolution failed", exc_info=True)
            subject = ""
        if subject:
            return subject
    return surface


def _stamp_address(stamp: str) -> Optional[tuple[str, str]]:
    text = str(stamp or "").strip()
    for prefix, platform in _STAMP_PLATFORMS:
        if not text.startswith(prefix):
            continue
        chat_id = text[len(prefix):].strip()
        if chat_id:
            return platform, chat_id
    # A bare numeric stamp is a Telegram chat id: the owner's bootstrap record
    # (``bootstrap-owner``) predates the ``tg:`` convention and stores the address
    # un-prefixed — ``125805788`` beside ``uid:1001``. Reading only ``tg:`` made
    # ``delivery_addresses('person/yury')`` answer [] while the human demonstrably
    # has Telegram (t_e9e14f27). Normalized at parse time; the registry file is not
    # rewritten. ``uid:<n>``/``cron-owner`` keep failing closed: they are scope labels.
    if text.isdigit():
        return "telegram", text
    return None


def telegram_addresses(subject: Any) -> list[str]:
    """The Telegram chat ids the person behind *subject* is reachable on.

    Same registry read as :func:`delivery_addresses`, narrowed to Telegram — the
    question the notifier's cross-platform gate asks ("is this chat a registered
    Telegram address of the card's author?") deserves one named answer.
    """
    return [chat_id for platform, chat_id in delivery_addresses(subject) if platform == "telegram"]


def person_subject(*stamps: Any) -> str:
    """The registry slug of the first stamp that names a person, else ``""``.

    Lets a card whose ``created_by`` is only a service label still find its customer:
    the origin stamps (``uid:1001``, a bare Telegram id) name the person the work was
    ordered for, and a child sliced by a worker inherits them from the tree root.
    The registry decides — a stamp no record names resolves to nothing, never a guess.
    """
    try:
        import hermes_acl_bindings as hb

        registry = hb.load_cached()
    except Exception:  # health: allow BLE001 -- an unusable registry names nobody
        logger.debug("kanban customer: bindings registry unusable for person lookup", exc_info=True)
        return ""
    if registry is None:
        return ""
    for stamp in stamps:
        text = str(stamp or "").strip()
        if not text:
            continue
        try:
            slug = registry.person_of(text)
        except Exception:  # health: allow BLE001 -- same refusal as an unusable registry
            logger.debug("kanban customer: person lookup failed for %r", text, exc_info=True)
            continue  # a broken stamp must not shadow the valid stamps behind it (t_106855bb)
        if slug:
            return slug
    return ""


def delivery_addresses(subject: Any) -> list[tuple[str, str]]:
    """``(platform, chat_id)`` pairs *subject* is reachable on, per the bindings registry.

    Fail closed: an absent/corrupt registry answers ``[]``. A subject no record names
    answers ``[]`` too — unless the subject itself parses as an address (a bare number,
    ``tg:<id>``): the ``(text,)`` fallback hands it out as its own address, which is how
    the owner's un-prefixed bootstrap stamp resolves. The subscription boundary
    (``kanban_db_notify.ensure_person_channels``) refuses such an address without a
    person behind it — a card with no provable person has no customer subscription,
    which is exactly today's behaviour.
    """
    text = str(subject or "").strip()
    if not text:
        return []
    try:
        import hermes_acl_bindings as hb

        registry = hb.load_cached()
    except Exception:  # health: allow BLE001 -- an unusable registry delivers nothing
        logger.warning("kanban customer: bindings registry unusable for %r", text, exc_info=True)
        return []
    if registry is None:
        return []
    try:
        stamps = registry.subjects_of(text) or (text,)
    except Exception:  # health: allow BLE001 -- same refusal as an unusable registry
        logger.warning("kanban customer: subject stamps unavailable for %r", text, exc_info=True)
        return []
    out: list[tuple[str, str]] = []
    for stamp in stamps:
        address = _stamp_address(stamp)
        if address and address not in out:
            out.append(address)
    return out


def _routing_configs() -> list[dict]:
    """Config layers that can carry ``gateway.profile_routes`` / ``kanban.orchestrator_profile``.

    The current profile's config first — a single-profile install keeps answering byte for
    byte — then the default home's config, the file the multiplex gateway actually routes
    with. A worker profile's own config carries neither key; reading only it is what made
    every worker-created subscription answer ``default`` (t_e3b108b2). The cross-home read
    is the same raw-file pattern ``profiles._read_config_model`` uses for another profile's
    config, because ``load_config()`` only ever sees the ACTIVE home.
    """
    configs: list[dict] = []
    try:
        from hermes_cli.config import load_config_readonly
        configs.append(load_config_readonly())
    except Exception:  # health: allow BLE001 -- an unreadable layer must not fail the stamp
        logger.debug("kanban customer: current config unreadable for route lookup", exc_info=True)
    try:
        from hermes_constants import get_default_hermes_root
        from hermes_cli.config import get_config_path, read_user_config_raw
        default_path = get_default_hermes_root() / "config.yaml"
        if default_path.resolve() != get_config_path().resolve():
            cfg = read_user_config_raw(default_path)
            if isinstance(cfg, dict):
                configs.append(cfg)
    except Exception:  # health: allow BLE001 -- same: an unreadable layer is "no route there"
        logger.debug("kanban customer: default-home config unreadable for route lookup", exc_info=True)
    return configs


def _route_profile(configs: list[dict], platform: str, user_id: str, chat_id: str) -> str:
    """The ``profile_routes`` profile pinned to THIS address: a user_id-specific route wins,
    then a chat_id-specific one. A route that merely shares the platform is not an answer —
    that was the old bug: the first route for the platform stamped every chat of every other
    user with that one user's personal profile."""
    user_id = str(user_id or "").strip()
    chat_id = str(chat_id or "").strip()
    chat_hit = ""
    for cfg in configs:
        for route in (cfg.get("gateway") or {}).get("profile_routes") or []:
            if not isinstance(route, dict) or route.get("enabled") is False:
                continue
            if str(route.get("platform") or "").strip().lower() != platform:
                continue
            profile = str(route.get("profile") or "").strip()
            if not profile:
                continue
            if user_id and str(route.get("user_id") or "").strip() == user_id:
                return profile
            if chat_id and str(route.get("chat_id") or "").strip() == chat_id and not chat_hit:
                chat_hit = profile
    return chat_hit


def _env_declares_chat(env_path: Any, key: str, chat_id: str) -> bool:
    """True when a profile's .env declares *chat_id* as its ``<PLATFORM>_HOME_CHANNEL``
    (the value may carry a ``:thread`` suffix)."""
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[len("export "):].strip()
            name, sep, value = line.partition("=")
            if sep and name.strip() == key:
                if value.strip().strip('"').strip("'").split(":", 1)[0].strip() == chat_id:
                    return True
    except OSError:
        pass
    return False


def _home_channel_profile(platform: str, chat_id: str) -> str:
    """A served profile whose home channel for *platform* IS this chat.

    The home channel is the profile's own statement "my credential owns this chat" —
    ``platforms.<platform>.home_channel.chat_id`` in its config.yaml or
    ``<PLATFORM>_HOME_CHANNEL`` in its .env — the same fact
    ``kanban_owner_mirror.owner_home_channel_profiles`` reads at runtime for the owner's
    fallback. The orchestrator's ``TELEGRAM_HOME_CHANNEL`` is what answers the owner's chat
    here; a personal profile that set its own home channel answers its own chat.
    """
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return ""
    try:
        from hermes_constants import get_default_hermes_root
        from hermes_cli.config import read_user_config_raw
        default_home = get_default_hermes_root()
        homes: list[tuple[Any, str]] = [(default_home, "default")]
        profiles_root = default_home / "profiles"
        if profiles_root.is_dir():
            homes.extend(
                (p, p.name) for p in sorted(profiles_root.iterdir()) if p.is_dir()
            )
    except Exception:  # health: allow BLE001 -- an unreadable home tree means "no home match"
        return ""
    env_key = platform.upper().replace("-", "_") + "_HOME_CHANNEL"
    for home, name in homes:
        try:
            cfg = read_user_config_raw(home / "config.yaml")
            home_cfg = ((cfg.get("platforms") or {}).get(platform) or {}).get("home_channel") or {}
            if isinstance(home_cfg, dict) and str(home_cfg.get("chat_id") or "").strip() == chat_id:
                return name
            if _env_declares_chat(home / ".env", env_key, chat_id):
                return name
        except Exception:  # health: allow BLE001 -- one unreadable profile must not hide the rest
            continue
    return ""


def _orchestrator_profile(configs: list[dict]) -> str:
    """The configured orchestrator profile (``kanban.orchestrator_profile``), if any."""
    for cfg in configs:
        try:
            from hermes_cli.config import cfg_get
            name = str(cfg_get(cfg, "kanban", "orchestrator_profile", default="") or "").strip()
        except Exception:  # health: allow BLE001 -- optional setting
            name = ""
        if name:
            return name
    return ""


def _profile_acceptable(name: str) -> bool:
    """A stamp naming a dead profile is a silent dead row (no notifier lane claims it), so
    configured names are checked against the live profile tree. An uncheckable name is
    trusted — the config is the operator's statement, not a guess."""
    if name == "default":
        return True
    try:
        from hermes_cli.profiles import profile_exists
        return bool(profile_exists(name))
    except Exception:  # health: allow BLE001 -- see docstring
        return True


def notifier_profile_for(platform: str, user_id: str = "", chat_id: str = "") -> str:
    """The profile that owns a delivery address — resolved by destination, not by platform.

    The stamp says which notifier lane may claim the row; the recipient is the
    ``chat_id``/``user_id`` written beside it. Stamping ``default`` on a multiplex host whose
    platform bot lives in another profile's adapter map leaves the row claimed by nobody and
    the personal chat silent (t_e3b108b2: 87 telegram rows stamped ``default`` delivered
    nothing to their personal chats). Resolution order, most specific first:

    1. a ``gateway.profile_routes`` entry pinned to this address — ``platform`` + ``user_id``
       wins, then ``platform`` + ``chat_id`` — the same table the gateway re-homes inbound
       traffic with, so the stamp and the inbound route can never disagree;
    2. a served profile whose ``home_channel`` for this platform IS this chat;
    3. the orchestrator profile (``kanban.orchestrator_profile``) — the deployment's catch-all;
    4. ``"default"`` — only when nothing personal owns the chat. That answer is a
       SENTINEL for "no owner found", never a stamp to persist: a ``default`` row on a
       multiplex host is claimed by no notifier lane (t_324c99a1). Callers treat it as
       "no answer"; :func:`notify_targets` journals the refusal and skips the target.
    """
    wanted = str(platform or "").strip().lower()
    if not wanted:
        return "default"
    configs = _routing_configs()
    for candidate in (
        _route_profile(configs, wanted, user_id, chat_id),
        _home_channel_profile(wanted, chat_id),
        _orchestrator_profile(configs),
    ):
        if candidate and _profile_acceptable(candidate):
            return candidate
    return "default"


def notify_targets(subject: Any, *, platform: str = "", task_id: str = "") -> list[dict[str, Any]]:
    """``add_notify_sub`` kwargs for every chat *subject* is reachable on.

    ``delivery_mode="notify"``: the person is told the card finished, they are not woken as an
    agent — a customer address is a destination, not a worker slot. The subject itself rides in
    ``delivery_metadata.customer_subject`` so the delivery journal can name who was served
    without inventing a second identity column.

    An address no profile owns is REFUSED, never stamped ``default``: on a multiplex host a
    ``default`` row is claimed by no notifier lane, so the customer hears nothing and the
    refusal is indistinguishable from silence (t_324c99a1, owner rule 23.12: a ``default``
    stamp is undeliverable for every platform). The refusal is one explicit row in the
    delivery journal naming the subject, the platform and the chat; *task_id* is carried so
    the row can be tied back to the card that was being subscribed.
    """
    text = str(subject or "").strip()
    if not text:
        return []
    wanted = str(platform or "").strip().lower()
    targets: list[dict[str, Any]] = []
    for found_platform, chat_id in delivery_addresses(text):
        if wanted and found_platform != wanted:
            continue
        profile = notifier_profile_for(found_platform, user_id=chat_id, chat_id=chat_id)
        if profile == "default":
            _journal_unroutable(task_id, text, found_platform, chat_id)
            continue
        targets.append(dict(
            platform=found_platform,
            chat_id=chat_id,
            user_id=chat_id,
            chat_type="dm",
            notifier_profile=profile,
            delivery_mode="notify",
            delivery_metadata={"customer_subject": text},
        ))
    return targets


def _journal_unroutable(task_id: str, subject: str, platform: str, chat_id: str) -> None:
    """One loud refusal row for an address no profile owns; never raises.

    The delivery journal (``logs/notify-delivery.jsonl``) is where "nothing arrived" must
    stay distinguishable from "refused on purpose" — a refused customer subscription is a
    row naming who was refused and why, not silence.
    """
    logger.warning(
        "kanban customer: no notifier profile owns %s chat %s for %r — subscription refused",
        platform, chat_id, subject,
    )
    try:
        from gateway.kanban_delivery import VERDICT_REFUSED, record_delivery

        record_delivery(
            task_id=str(task_id or ""),
            platform=platform,
            chat_id=chat_id,
            verdict=VERDICT_REFUSED,
            reason="no-notifier-profile-for-address: no route, home channel or orchestrator owns this chat",
            subject=subject,
            event_kind="subscription",
        )
    except Exception:  # health: allow BLE001 -- a journal failure must never fail the create
        logger.debug("kanban customer: refusal journal unavailable", exc_info=True)
