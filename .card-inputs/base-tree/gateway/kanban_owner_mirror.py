"""Mirror a finished card's artifacts to the owner's Telegram when the source channel cannot carry files.

A card created in a desktop (``local``) session has exactly one subscription, and that
channel has no native attachment transport: ``BasePlatformAdapter.send_document`` degrades
to a text notice, so the deliverable is announced and never attached. The owner's standing
rule is that a card's FINAL artifacts must also arrive in Telegram. That rule used to hold
only for cards a Telegram chat had created.

This module is the second seam: after the notifier delivered a card's ``completed`` event to a
channel that cannot attach files, the artifacts are re-sent to the owner's own Telegram chat.

Design constraints, each of which is a way this can go wrong:

* the owner's address comes from identity (the ``role: owner`` record in the dashboard users
  file), never from a hardcoded chat id;
* the mirror is driven by the CONFIRMED upload outcome reported by the source channel, not by a
  platform name: a channel whose ``send_document`` answered ``success=False`` (the base media
  fallback that merely announces the file) is exactly the case the mirror exists for, and a
  channel that confirmed the upload is left alone;
* a card whose OWNER already holds a Telegram subscription is NOT mirrored — that subscription's
  own tick delivers the file, and a second copy would be a duplicate. A colleague's Telegram
  subscription on the same card is a different person and does not suppress the owner's copy;
* the artifact set is the one the owner accepts in a Telegram chat
  (``owner_delivery_policy.deliverable_artifacts``), filtered HERE and not inherited from the
  source channel: the rule is about what lands in the owner's chat, so the gate belongs to the
  mirror's DESTINATION platform. A desktop-born card whose payload was never narrowed by the
  policy (``local`` is not a covered platform) must not ship its intermediate ``.py``/``.json``/
  ``.log`` files to Telegram; each suppressed file is journalled ``service:extension:<ext>``;
* a mirror attempt is journalled whether it succeeded, was skipped or failed
  (``notify-delivery.jsonl`` + ``delivery-journal.log``); a silent non-delivery is the bug
  this module exists to remove.

The transport itself reuses the platform adapter's own ``send_document`` — nothing here
touches ``LocalSessionAdapter``. The extension whitelist is applied here, on the mirror's own
path, for the destination reason above; the policy module stays the single source of it.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional, cast

logger = logging.getLogger(__name__)

#: Reason prefixes written to the delivery journals. Stable strings: a reader greps by them.
MIRROR_DELIVERED = "owner-mirror:delivered"
MIRROR_SKIPPED = "owner-mirror:skipped"
MIRROR_FAILED = "owner-mirror:failed"

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def _profile_users_file_path() -> Optional[Path]:
    """The active home's own sign-in table, resolved against THAT home, or ``None``.

    ``hermes_cli.user_admin.users_file_path`` is the wrong resolver here: it resolves a
    relative ``users_file`` against :func:`get_default_hermes_root`, so under a profile scope
    (``HERMES_HOME=~/.hermes/profiles/<name>``) ``users_file: users.jsonl`` was turned into
    ``~/.hermes/users.jsonl`` — a four-row file nobody signs in against — while the profile's
    own table sat unused one directory down. A relative value belongs to the home whose config
    names it, exactly like every other config-relative path.
    """
    try:
        from hermes_cli.config import cfg_get, load_config
        from hermes_constants import get_hermes_home

        raw = str(cfg_get(load_config(), "dashboard", "basic_auth", "users_file", default="") or "").strip()
        if not raw:
            return None
        path = Path(raw).expanduser()
        return path if path.is_absolute() else Path(get_hermes_home()) / path
    except Exception:  # health: allow BLE001 -- no profile table is a normal single-table install
        logger.debug("owner mirror: cannot resolve the active home's users_file", exc_info=True)
        return None


def owner_users_file_candidates() -> list[Path]:
    """Candidate sign-in tables, root install first, then the active home's own.

    The notifier tick runs bound to a profile scope (``get_hermes_home()`` is the profile the
    card belongs to), and a profile that names its own ``users_file`` — ``01-orchestrator``
    points at ``users.jsonl``, a four-row file with no ``role: owner`` at all — would answer
    "no owner" for every card. The owner's binding lives in the *root* install's table
    (``~/.hermes/dashboard-users.jsonl``, the one everybody signs in against), so the root
    config is consulted first and the profile's own resolution stays as a fallback for installs
    whose owner record lives in the profile file.
    """
    candidates: list[Path] = []
    try:
        from hermes_constants import get_default_hermes_root
        from hermes_cli.config_effective import load_user_config_effective

        root = Path(get_default_hermes_root())
        section = ((load_user_config_effective(root / "config.yaml") or {})
                   .get("dashboard") or {}).get("basic_auth") or {}
        raw = str(section.get("users_file") or "").strip()
        if raw:
            path = Path(raw).expanduser()
            candidates.append(path if path.is_absolute() else root / path)
    except Exception:  # health: allow BLE001 -- a missing root table falls through to the profile one
        logger.debug("owner mirror: cannot read the root install's users_file", exc_info=True)
    own = _profile_users_file_path()
    if own is not None:
        candidates.append(own)

    unique: list[Path] = []
    for path in candidates:
        if path not in unique:
            unique.append(path)
    return unique


def owner_telegram_chat_ids() -> list[str]:
    """Every Telegram chat id bound to a ``role: owner`` record (first table that has one wins).

    Identity, not configuration: the record with ``role: owner`` is the one person this host
    belongs to, and its ``telegram_id`` is the address every other path already uses. More than
    one owner record can exist (a second device, a re-issued login), so the list is returned
    whole and the mirror sends to each of them; a duplicate address is kept once. A file that
    cannot be read, or an owner with no Telegram binding, contributes nothing — the caller
    journals that as a skip instead of inventing an address.
    """
    from hermes_cli import dashboard_users as du

    for path in owner_users_file_candidates():
        found: list[str] = []
        try:
            result = du.load_users_file(path)
            if result is None or not result.ok:
                logger.debug("owner mirror: users file %s refused", path)
                continue
            for record in result.users:
                if (getattr(record, "role", "") or "").strip().lower() != "owner":
                    continue
                if getattr(record, "disabled", False):
                    continue
                chat_id = str(getattr(record, "telegram_id", "") or "").strip()
                if chat_id and chat_id not in found:
                    found.append(chat_id)
        except Exception:  # health: allow BLE001 -- an unreadable table falls through to the next one
            logger.debug("owner mirror: cannot read %s", path, exc_info=True)
            continue
        if found:
            return found
    return []


def owner_telegram_chat_id() -> str:
    """The host owner's single Telegram chat id (``""`` when unknown) — see the plural form."""
    ids = owner_telegram_chat_ids()
    return ids[0] if ids else ""


def owner_identity_stamps() -> set[str]:
    """Every stored stamp that names the host owner: ACL bindings ∪ the owner's chat ids.

    The ACL registry (``hermes_acl_scope.owner_stamps(host_owner_subject())``) is the predicate
    the rest of the gateway already uses to answer "is this row the owner's?" — ``uid:1001``,
    ``cron-owner``, ``person/yury`` and the bare Telegram id. The dashboard ``role: owner``
    addresses are unioned in because a host whose registry is absent must still recognise its
    own chat instead of silently treating the owner as a stranger. Empty set = no way to tell,
    which fails closed (nothing is claimed to be the owner's).
    """
    stamps: set[str] = set()
    try:
        from gateway.owner_identity import host_owner_subject
        from hermes_acl_scope import owner_stamps

        stamps.update(s for s in owner_stamps(host_owner_subject()) if s)
    except Exception:  # health: allow BLE001 -- no ACL registry keeps the address-based check
        logger.debug("owner mirror: cannot resolve the owner's ACL stamps", exc_info=True)
    stamps.update(owner_telegram_chat_ids())
    return stamps


def subscription_is_owner(sub: dict, *, stamps: Optional[set[str]] = None) -> bool:
    """Whether *sub* belongs to the host owner (its ``user_id`` or ``chat_id`` names them).

    The distinguishing fact is identity, not platform: the desktop subscription of the owner's
    own session (``user_id: uid:1001``) and the owner's Telegram DM (``chat_id: 125805788``)
    both answer True, while a colleague's chat does not — and a colleague's Telegram
    subscription is exactly the case where the blunt "some telegram subscription exists"
    rule used to withhold the file from the owner.
    """
    owner = stamps if stamps is not None else owner_identity_stamps()
    if not owner:
        return False
    return any(str(sub.get(key) or "").strip() in owner for key in ("user_id", "chat_id"))


def _list_subs(*, board: Optional[str], task_id: str) -> list[dict]:
    """Every notification subscription of *task_id* (``[]`` when the board is unreadable)."""
    if not task_id:
        return []
    from hermes_cli import kanban_db as _kb
    from hermes_cli import kanban_db_connect as _kbc
    from hermes_cli import kanban_db_notify as _kbn

    try:
        with _kb.pin_first_board_resolution():
            conn = _kbc.connect(board=board)
            try:
                return list(_kbn.list_notify_subs(conn, task_id=task_id))
            finally:
                conn.close()
    except Exception:  # health: allow BLE001 -- an unreadable board must not fake a delivery
        logger.debug("owner mirror: cannot read subscriptions for %s", task_id, exc_info=True)
        return []


def owner_telegram_subscription_chats(*, board: Optional[str], task_id: str) -> list[str]:
    """The owner's OWN Telegram subscriptions on this card — their ticks attach the file.

    This is the deduplication fact: when one of these exists, the card already reaches the
    owner's Telegram through its own subscription, and a mirror copy would be a duplicate.
    A colleague's Telegram subscription deliberately does not appear here.
    """
    stamps = owner_identity_stamps()
    out: list[str] = []
    for sub in _list_subs(board=board, task_id=task_id):
        if (sub.get("platform") or "").strip().lower() != "telegram":
            continue
        if not subscription_is_owner(sub, stamps=stamps):
            continue
        chat_id = str(sub.get("chat_id") or "").strip()
        if chat_id and chat_id not in out:
            out.append(chat_id)
    return out


def owner_subject() -> str:
    """The owner's ACL subject, so the per-person delivery copy lands in their own folder."""
    try:
        from gateway.owner_identity import host_owner_subject

        return host_owner_subject()
    except Exception:  # health: allow BLE001 -- an unknown subject delivers as before
        return ""


def adapter_can_attach_files(adapter: Any) -> bool:
    """Whether *adapter* has a native file transport, by the transport's own contract.

    The contract is an explicit ``attaches_files: bool`` attribute. The desktop channel is the one
    notice-only transport in the tree: ``LocalSessionAdapter`` overrides ``send_document`` to
    publish a *text* line and answers ``success=True`` with ``failure_notice_sent`` — so "did it
    override the method" is the wrong question (D1). A transport declares ``attaches_files =
    False`` when its file send is only an announcement. Everything else keeps the historical rule:
    a real ``send_document``/``send_image_file``/``send_multiple_images`` override is a native
    transport. Checking the transport's contract instead of the platform name keeps the rule
    honest for every channel that ships without attachments.
    """
    if getattr(adapter, "attaches_files", None) is False:
        # A notice-only transport declares it cannot attach; an override that only posts a text
        # line must never count as a file channel.
        return False
    from gateway.platforms.base import BasePlatformAdapter

    cls = type(adapter)
    for name in ("send_document", "send_multiple_images", "send_image_file"):
        own = getattr(cls, name, None)
        base = getattr(BasePlatformAdapter, name, None)
        if own is not None and own is not base:
            return True
    return False


def has_telegram_subscription(*, board: Optional[str], task_id: str) -> bool:
    """Whether the card has ANY ``telegram`` subscription (kept for callers/diagnostics).

    The mirror's deduplication must not use this blunt form: a colleague's Telegram chat
    subscribed to the card is not a copy the OWNER receives, so suppressing the mirror on it
    silently withholds the file. :func:`owner_telegram_subscription_chats` is the fact the
    mirror actually needs.
    """
    return any((row.get("platform") or "").lower() == "telegram"
               for row in _list_subs(board=board, task_id=task_id))


def already_mirrored(task_id: str, *, journal: Optional[Path] = None) -> bool:
    """Whether this card's artifacts were already mirrored (one row survives a notifier retry)."""
    if not task_id:
        return False
    try:
        from gateway.owner_delivery_policy import delivery_log_path

        target = Path(journal) if journal is not None else delivery_log_path()
        if not target.exists():
            return False
        import json

        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or task_id not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("task_id") == task_id and str(row.get("reason") or "").startswith(MIRROR_DELIVERED):
                    return True
    except OSError:
        logger.debug("owner mirror: cannot read the delivery journal", exc_info=True)
    return False


def _artifact_paths(event_payload: Any) -> list[str]:
    """Usable artifact paths from the ``completed`` payload, deduplicated and existing."""
    from gateway.owner_delivery_policy import artifact_paths

    raw = event_payload.get("artifacts") if isinstance(event_payload, dict) else None
    out: list[str] = []
    for path in artifact_paths(raw if isinstance(raw, (list, tuple)) else ()):
        expanded = os.path.expanduser(path)
        if expanded and expanded not in out and os.path.isfile(expanded):
            out.append(expanded)
    return out


def _apply_owner_artifact_gate(
    actual: list[str],
    *,
    task_id: str,
    chat_id: str,
    event_kind: str,
    event_payload: Any,
    suppression_journal: Optional[Path],
) -> tuple[list[str], list[str]]:
    """``(deliverable, suppressed)`` for the mirror's Telegram copy.

    The gate belongs to the DESTINATION, not to the source subscription: the owner's rule is
    about what lands in their Telegram chat, and the mirror always sends there. A ``local``
    subscription is not a covered platform, so the notifier never narrowed its payload — the
    desktop-born card's ``.py``/``.json``/``.log`` files would ride straight out. Re-filtering
    here (with the same whitelist and the same ``final: true`` escape hatch) closes that bypass.
    Every suppressed file is journalled ``service:extension:<ext>``: a file the owner does not
    get is never a silent loss.
    """
    from gateway.owner_delivery_policy import deliverable_artifacts, record_suppressed

    config = _owner_delivery_config()
    if not config.covers("telegram"):
        # Policy rollback (``enabled: false`` / telegram removed from ``platforms``): the
        # documented pre-policy behaviour is to ship the payload as-is.
        return list(actual), []
    raw = event_payload.get("artifacts") if isinstance(event_payload, dict) else None
    entries = raw if isinstance(raw, (list, tuple)) else ()
    delivered, suppressed = deliverable_artifacts(
        entries, config.artifact_extensions, payload=event_payload)
    wanted = {os.path.expanduser(p) for p in delivered}
    blocked = {os.path.expanduser(p) for p in suppressed}
    kept = [p for p in actual if p in wanted]
    dropped = [p for p in actual if p in blocked]
    for path in dropped:
        record_suppressed(
            task_id=task_id,
            event_kind=event_kind,
            platform="telegram",
            chat_id=chat_id,
            reason=f"service:extension:{Path(path).suffix.lower() or '<none>'}",
            artifacts=[Path(path).name],
            path=suppression_journal,
        )
    return kept, dropped


def _owner_delivery_config() -> Any:
    """``kanban.owner_delivery_policy`` as it applies to the mirror's destination.

    Imported lazily and kept as a module attribute so a test (and an operator) can pin it
    without touching the notifier's own per-tick read.
    """
    from gateway.owner_delivery_policy import owner_delivery_config

    return owner_delivery_config()


def mirror_caption(task_id: str, title: str = "", *, board: Optional[str] = None) -> str:
    """The note that makes the copy self-explaining in the owner's chat.

    A one-line end-state for the *artifact*, stamped against the card's live state — the
    owner must be able to tell an accepted result from a working version without looking
    the card up. Read-only on the board, never an invented verdict.
    """
    from gateway.kanban_stamp import stamp_text
    return stamp_text(task_id, title=title, board=board)


def _record(*, task_id: str, platform: str, chat_id: str, reason: str, verdict: str,
            subject: str, event_kind: str, artifacts: int,
            journal: Optional[Path], notify_journal: Optional[Path]) -> None:
    """Write BOTH journals (never raises): the delivery log and the handoff journal.

    Two files on purpose — ``delivery-journal.log`` is the owner-policy record of what WAS
    delivered, ``notify-delivery.jsonl`` the per-recipient handoff record; a reader scans one
    without the other's noise, and both must carry the mirror's outcome.
    """
    from gateway.kanban_delivery import record_delivery
    from gateway.owner_delivery_policy import record_delivered

    record_delivered(task_id=task_id, event_kind=event_kind, platform=platform,
                     chat_id=chat_id, reason=reason, path=journal)
    try:
        record_delivery(task_id=task_id, platform=platform, chat_id=chat_id, verdict=verdict,
                        reason=reason, subject=subject, event_kind=event_kind, artifacts=artifacts,
                        path=notify_journal)
    except Exception:  # health: allow BLE001 -- a journal failure is never a delivery failure
        logger.debug("owner mirror: handoff journal write failed", exc_info=True)


def _telegram_adapter(runner: Any, profile: Optional[str] = None) -> Any:
    """The live Telegram transport this gateway can send the owner's copy through, or ``None``.

    Under a multiplexing gateway (``gateway.multiplex_profiles: true``) ``runner.adapters`` is the
    LAUNCH profile's map and nothing else: a host whose bot credential lives in
    ``profiles/01-orchestrator/.env`` has an empty ``runner.adapters`` while
    ``runner._profile_adapters["01-orchestrator"][TELEGRAM]`` is the connected adapter. Asking only
    ``runner.adapters`` (and ``_authorization_adapter(TELEGRAM, None)``, which resolves to that same
    primary map) answered "no transport" for every mirror attempt on such a host — a journalled
    ``telegram-adapter-unavailable`` skip and no owner copy, exactly the loss this module exists to
    remove.

    Resolution order, most specific first: the card's own subscription profile, then the notifier's
    launch profile, then the primary map. A profile's bot is that profile's credential boundary, so
    an absent adapter is never papered over by another profile's bot.
    """
    from gateway.config import Platform

    # The gateway's own resolver already implements the multiplex rule (own map for a served
    # profile, primary map for the launch profile); it is the same seam every other cross-profile
    # send uses, so use it rather than reading the two maps by hand.
    resolver = getattr(runner, "_authorization_adapter", None)
    for candidate in _adapter_profile_candidates(runner, profile):
        if resolver is not None:
            try:
                adapter = resolver(Platform.TELEGRAM, candidate)
            except Exception:  # health: allow BLE001 -- a resolver miss means "not connected"
                adapter = None
            if adapter is not None:
                return adapter
    adapters = getattr(runner, "adapters", None) or {}
    return adapters.get(Platform.TELEGRAM)


def owner_home_channel_profiles(runner: Any, owner_chats: Optional[list[str]] = None) -> list[str]:
    """Served profiles that declare one of the owner's chat ids as their OWN Telegram home channel.

    The owner's address and the bot that may carry it are two different facts: on a multiplexing
    host the launch profile is ``default`` (no bot at all) while the connected adapter lives under
    ``_profile_adapters["01-orchestrator"]`` *and* that profile's ``.env`` declares
    ``TELEGRAM_HOME_CHANNEL=<owner chat>``. Nothing in ``_kanban_notifier_profile`` says that;
    the served home channels do, and they are the gateway's own statement of "this profile's
    credential owns this chat". Matching on the chat id keeps the credential boundary intact — a
    profile that merely happens to have a bot is not asked to write into a chat it does not own.

    Empty list when the runner cannot enumerate served homes (single-profile gateways answer
    through ``runner.adapters`` anyway) or when no served home names an owner chat.
    """
    served = getattr(runner, "_served_home_channel_transports", None)
    if not callable(served):
        return []
    chats = {str(c).strip() for c in (owner_chats if owner_chats is not None
                                      else owner_telegram_chat_ids()) if str(c).strip()}
    if not chats:
        return []
    found: list[str] = []
    try:
        rows = list(cast(Any, served)() or [])
    except Exception:  # health: allow BLE001 -- enumeration is an optimisation, not a contract
        logger.debug("owner mirror: cannot enumerate served home channels", exc_info=True)
        return []
    for profile, platform, _cfg, home, _transport in rows:
        if getattr(platform, "value", platform) != "telegram":
            continue
        if str(getattr(home, "chat_id", "") or "").strip() not in chats:
            continue
        name = (str(profile).strip() if profile else "") or None
        if name and name not in found:
            found.append(name)
    return found


def _adapter_profile_candidates(runner: Any, profile: Optional[str]) -> list[Optional[str]]:
    """Profiles to ask for the Telegram adapter, most specific first (``None`` = primary map).

    Deliberately short, and every entry is a *credential* answer, not a guess: the card's
    subscription profile, then the notifier's launch profile, then the served profiles whose own
    home channel IS an owner chat (``owner_home_channel_profiles`` — the multiplex case this
    used to lose: the launch profile has no bot while the bot's profile owns the owner's chat),
    then the primary map. No sweep over profiles that do not own the destination chat —
    ``_adapters_for_profile`` is fail-closed by design (a secondary whose bot did not connect must
    not deliver out the default bot), so an unrelated profile's bot stays out of reach.
    """
    candidates: list[Optional[str]] = []
    for name in (profile, getattr(runner, "_kanban_notifier_profile", None),
                 *owner_home_channel_profiles(runner)):
        name = (str(name).strip() if name else "") or None
        if name and name not in candidates:
            candidates.append(name)
    candidates.append(None)  # the launch/primary map, the historical lookup
    return candidates


async def mirror_final_artifacts(
    *,
    runner: Any,
    task: Any,
    source_adapter: Any,
    source_platform: str,
    source_chat_id: str,
    event_payload: Any,
    event_kind: str = "completed",
    board: Optional[str] = None,
    journal: Optional[Path] = None,
    notify_journal: Optional[Path] = None,
    suppression_journal: Optional[Path] = None,
    source_profile: Optional[str] = None,
    source_attachment_outcome: Optional[str] = None,
) -> Optional[str]:
    """Re-send *task*'s artifacts to the owner's Telegram; returns the journalled reason.

    Two independent ways to know the source channel did NOT carry the file:

    * ``source_attachment_outcome`` — the notifier's own report of the upload attempt
      (``delivered:<n>``, ``unconfirmed:<failed>/<n>``, ``refused:<reason>``,
      ``error:<exc>``, ``no-artifacts``). This is the authoritative signal: on a ``local``
      subscription the base media fallback answers ``success=False`` while it "sends" a text
      notice, so an attempt that reported failure is precisely "announced, not attached".
      ``None`` (a direct caller that does not track it) falls back to the transport shape;
    * :func:`adapter_can_attach_files` — the structural check, kept for that fallback.

    ``None`` is returned only when the mirror genuinely does not apply: the source confirmed
    the attachment, or there is nothing to attach. Every skipped or failed mirror attempt
    leaves a journal row naming its reason.
    """
    task_id = str(getattr(task, "id", "") or "")
    title = str(getattr(task, "title", "") or "")[:120]
    outcome = (str(source_attachment_outcome or "").strip() or None)
    confirmed = bool(outcome and outcome.startswith(("delivered:", "refused:")))
    unattempted = outcome == "no-artifacts"

    def _skip(reason: str, artifacts: int = 0, subject: str = "") -> Optional[str]:
        # ``platform`` names the MIRROR's transport (telegram) and ``chat_id`` stays empty
        # until an address is known; the source channel is in the reason and the log line,
        # so a reader can tell a desktop-born mirror from a Telegram-born one.
        _record(task_id=task_id, platform="telegram", chat_id="", reason=reason, verdict="refused",
                subject=subject, event_kind=event_kind, artifacts=artifacts,
                journal=journal, notify_journal=notify_journal)
        logger.info("kanban owner mirror: %s for %s (source %s/%s)",
                    reason, task_id or "?", source_platform or "?", outcome or "-")
        return reason

    if confirmed:
        # The source channel confirmed the upload; a mirror would be a second copy.
        return None
    if unattempted:
        return None

    # No outcome was reported: fall back to the transport shape. An adapter that HAS a native
    # file transport is assumed to have delivered unless told otherwise.
    if outcome is None and adapter_can_attach_files(source_adapter):
        return None

    paths = _artifact_paths(event_payload)
    if not paths:
        return None
    if not task_id:
        return _skip(f"{MIRROR_SKIPPED}:no-card-context", len(paths))

    owner_chats = owner_telegram_chat_ids()
    if not owner_chats:
        return _skip(f"{MIRROR_SKIPPED}:no-owner-telegram-address", len(paths))

    # Deduplication, by recipient and not by platform name: a Telegram subscription the OWNER
    # holds already delivers the file on its own tick. A colleague's Telegram subscription on
    # this card does not — their tick sends it to THEM.
    owner_subs = set(owner_telegram_subscription_chats(board=board, task_id=task_id))
    targets = [chat for chat in owner_chats if chat not in owner_subs]
    if not targets:
        return _skip(f"{MIRROR_SKIPPED}:telegram-subscription-exists", len(paths))
    if already_mirrored(task_id, journal=journal):
        return _skip(f"{MIRROR_SKIPPED}:already-mirrored", len(paths))

    # The destination gate: this copy lands in the owner's Telegram, so the owner's artifact
    # whitelist applies HERE regardless of what the source subscription's platform was. Without
    # it a desktop-born card ships its intermediate ``.py``/``.json``/``.log`` files.
    recipients = ",".join(targets)
    paths, suppressed_paths = _apply_owner_artifact_gate(
        paths,
        task_id=task_id,
        chat_id=recipients,
        event_kind=event_kind,
        event_payload=event_payload,
        suppression_journal=suppression_journal,
    )
    if not paths:
        return _skip(f"{MIRROR_SKIPPED}:no-deliverable-artifact", 0)

    adapter = _telegram_adapter(runner, source_profile)
    if adapter is None:
        return _skip(f"{MIRROR_SKIPPED}:telegram-adapter-unavailable", len(paths))

    subject = owner_subject()
    caption = mirror_caption(task_id, title, board=board)
    # Same per-person rule as the shared artifact path: an accepted host file still has to be
    # readable by the recipient (a copy into their delivery folder, else a reasoned drop).
    try:
        from gateway.platforms.base import BasePlatformAdapter

        candidates = BasePlatformAdapter.filter_local_delivery_paths(paths, subject=subject)
    except Exception:  # health: allow BLE001 -- filter is a hardening step, not a gate
        candidates = paths
    if not candidates:
        return _skip(f"{MIRROR_SKIPPED}:no-deliverable-path", len(paths), subject)

    from urllib.parse import quote as _quote

    sent = 0
    errors: list[str] = []
    images = [p for p in candidates if Path(p).suffix.lower() in _IMAGE_EXTS]
    others = [p for p in candidates if Path(p).suffix.lower() not in _IMAGE_EXTS]
    for chat_id in targets:
        if images:
            try:
                batch = [(f"file://{_quote(p)}", caption) for p in images]
                result = await adapter.send_multiple_images(chat_id=chat_id, images=batch)
                if getattr(result, "success", True) is False:
                    errors.append(f"{chat_id}: images: {getattr(result, 'error', None) or 'upload failed'}")
                else:
                    sent += len(images)
            except Exception as exc:  # health: allow BLE001 -- one file failing must not skip the rest
                errors.append(f"{chat_id}: images: {exc}")
        for path in others:
            try:
                result = await adapter.send_document(chat_id=chat_id, file_path=path, caption=caption)
                if getattr(result, "success", True) is False:
                    errors.append(f"{chat_id}: {Path(path).name}: "
                                  f"{getattr(result, 'error', None) or 'upload failed'}")
                else:
                    sent += 1
            except Exception as exc:  # health: allow BLE001 -- report it, never raise into the tick
                errors.append(f"{chat_id}: {Path(path).name}: {exc}")

    if errors:
        reason = (f"{MIRROR_FAILED}:{sent}/{len(candidates) * len(targets)}-artifact(s); "
                  + "; ".join(errors)[:400])
        _record(task_id=task_id, platform="telegram", chat_id=recipients, reason=reason, verdict="failed",
                subject=subject, event_kind=event_kind, artifacts=len(candidates),
                journal=journal, notify_journal=notify_journal)
        logger.warning("[Telegram] kanban owner mirror FAILED for %s to %s: %s", task_id, recipients, reason)
        return reason

    reason = f"{MIRROR_DELIVERED}:{sent}_artifact(s)"
    _record(task_id=task_id, platform="telegram", chat_id=recipients, reason=reason, verdict="delivered",
            subject=subject, event_kind=event_kind, artifacts=sent,
            journal=journal, notify_journal=notify_journal)
    logger.info("[Telegram] kanban owner mirror delivered %d artifact(s) of card %s to %s "
                "(source %s/%s, source outcome %s, suppressed %d service file(s))",
                sent, task_id, recipients, source_platform or "?", source_chat_id or "?",
                outcome or "-", len(suppressed_paths))
    return reason
