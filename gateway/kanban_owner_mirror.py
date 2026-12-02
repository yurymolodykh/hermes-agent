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
* a card that already has a Telegram subscription is NOT mirrored — that subscription's own
  tick delivers the file, and a second copy would be a duplicate;
* a mirror attempt is journalled whether it succeeded, was skipped or failed
  (``notify-delivery.jsonl`` + ``delivery-journal.log``); a silent non-delivery is the bug
  this module exists to remove.

The transport itself reuses the platform adapter's own ``send_document`` — nothing here
touches ``LocalSessionAdapter`` or the extension list of the owner delivery policy.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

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


def owner_telegram_chat_id() -> str:
    """The host owner's Telegram chat id, from the dashboard users file (``""`` when unknown).

    Identity, not configuration: the record with ``role: owner`` is the one person this host
    belongs to, and its ``telegram_id`` is the address every other path already uses. A file
    that cannot be read, or an owner with no Telegram binding, returns ``""`` — the caller
    journals that as a skip instead of inventing an address.
    """
    from hermes_cli import dashboard_users as du

    for path in owner_users_file_candidates():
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
                if chat_id:
                    return chat_id
        except Exception:  # health: allow BLE001 -- an unreadable table falls through to the next one
            logger.debug("owner mirror: cannot read %s", path, exc_info=True)
    return ""


def owner_subject() -> str:
    """The owner's ACL subject, so the per-person delivery copy lands in their own folder."""
    try:
        from gateway.owner_identity import host_owner_subject

        return host_owner_subject()
    except Exception:  # health: allow BLE001 -- an unknown subject delivers as before
        return ""


def adapter_can_attach_files(adapter: Any) -> bool:
    """Whether *adapter* has a native file transport (i.e. ``send_document`` is not the base stub).

    The desktop channel inherits :meth:`BasePlatformAdapter.send_document`, which answers with a
    text notice and ``SendResult(success=False)`` — its "delivery" of a file is exactly the
    moment the file is lost. Checking the transport instead of a platform name keeps the rule
    honest for every channel that ships without attachments.
    """
    from gateway.platforms.base import BasePlatformAdapter

    cls = type(adapter)
    for name in ("send_document", "send_multiple_images", "send_image_file"):
        own = getattr(cls, name, None)
        base = getattr(BasePlatformAdapter, name, None)
        if own is not None and own is not base:
            return True
    return False


def has_telegram_subscription(*, board: Optional[str], task_id: str) -> bool:
    """Whether the card already has a ``telegram`` subscription (that tick delivers the file)."""
    if not task_id:
        return False
    from hermes_cli import kanban_db as _kb
    from hermes_cli import kanban_db_connect as _kbc
    from hermes_cli import kanban_db_notify as _kbn

    try:
        with _kb.pin_first_board_resolution():
            conn = _kbc.connect(board=board)
            try:
                subs = _kbn.list_notify_subs(conn, task_id=task_id)
            finally:
                conn.close()
    except Exception:  # health: allow BLE001 -- an unreadable board must not fake a delivery
        logger.debug("owner mirror: cannot read subscriptions for %s", task_id, exc_info=True)
        return False
    return any((row.get("platform") or "").lower() == "telegram" for row in subs)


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


def mirror_caption(task_id: str, title: str = "") -> str:
    """The note that makes the copy self-explaining in the owner's chat."""
    head = f"Итоговый артефакт карточки {task_id}"
    return f"{head} — {title}" if title else head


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
    an absent adapter is never papered over by another profile's bot beyond this list.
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


def _adapter_profile_candidates(runner: Any, profile: Optional[str]) -> list[Optional[str]]:
    """Profiles to ask for the Telegram adapter, most specific first (``None`` = primary map)."""
    candidates: list[Optional[str]] = []
    for name in (profile, getattr(runner, "_kanban_notifier_profile", None)):
        name = (str(name).strip() if name else "") or None
        if name and name not in candidates:
            candidates.append(name)
    candidates.append(None)  # the launch/primary map, the historical lookup
    # A profile whose map really holds a Telegram adapter wins over a primary map that does not,
    # but only when it is one of the served profiles — never an arbitrary third-party bot.
    profile_adapters = getattr(runner, "_profile_adapters", None)
    if isinstance(profile_adapters, dict):
        for name, entry in profile_adapters.items():
            if not isinstance(entry, dict):
                continue
            try:
                from gateway.config import Platform

                holds_telegram = Platform.TELEGRAM in entry
            except Exception:  # health: allow BLE001 -- a malformed map is simply not a candidate
                holds_telegram = False
            if holds_telegram and name not in candidates:
                candidates.append(name)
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
    source_profile: Optional[str] = None,
) -> Optional[str]:
    """Re-send *task*'s artifacts to the owner's Telegram; returns the journalled reason.

    ``None`` means the mirror never applied (the source channel attaches files itself, the card
    already has a Telegram subscription, or there is nothing to send) — every one of those
    outcomes except "nothing to send" leaves a journal row, and "nothing to send" is not a loss
    because there was no file.
    """
    task_id = str(getattr(task, "id", "") or "")
    title = str(getattr(task, "title", "") or "")[:120]

    def _skip(reason: str, artifacts: int = 0, subject: str = "") -> Optional[str]:
        _record(task_id=task_id, platform="telegram", chat_id="", reason=reason, verdict="refused",
                subject=subject, event_kind=event_kind, artifacts=artifacts,
                journal=journal, notify_journal=notify_journal)
        logger.info("kanban owner mirror: %s for %s (%s)", reason, task_id or "?", source_platform or "?")
        return reason

    if adapter_can_attach_files(source_adapter):
        # The source channel delivers the file itself; a mirror would be a duplicate.
        return None

    paths = _artifact_paths(event_payload)
    if not paths:
        return None
    if not task_id:
        return _skip(f"{MIRROR_SKIPPED}:no-card-context", len(paths))

    if has_telegram_subscription(board=board, task_id=task_id):
        return _skip(f"{MIRROR_SKIPPED}:telegram-subscription-exists", len(paths))
    if already_mirrored(task_id, journal=journal):
        return _skip(f"{MIRROR_SKIPPED}:already-mirrored", len(paths))

    chat_id = owner_telegram_chat_id()
    if not chat_id:
        return _skip(f"{MIRROR_SKIPPED}:no-owner-telegram-address", len(paths))
    adapter = _telegram_adapter(runner, source_profile)
    if adapter is None:
        return _skip(f"{MIRROR_SKIPPED}:telegram-adapter-unavailable", len(paths))

    subject = owner_subject()
    caption = mirror_caption(task_id, title)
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
    if images:
        try:
            batch = [(f"file://{_quote(p)}", "") for p in images]
            result = await adapter.send_multiple_images(chat_id=chat_id, images=batch)
            if getattr(result, "success", True) is False:
                errors.append(f"images: {getattr(result, 'error', None) or 'upload failed'}")
            else:
                sent += len(images)
        except Exception as exc:  # health: allow BLE001 -- one file failing must not skip the rest
            errors.append(f"images: {exc}")
    for path in others:
        try:
            result = await adapter.send_document(chat_id=chat_id, file_path=path, caption=caption)
            if getattr(result, "success", True) is False:
                errors.append(f"{Path(path).name}: {getattr(result, 'error', None) or 'upload failed'}")
            else:
                sent += 1
        except Exception as exc:  # health: allow BLE001 -- report it, never raise into the tick
            errors.append(f"{Path(path).name}: {exc}")

    if errors:
        reason = f"{MIRROR_FAILED}:{sent}/{len(candidates)}-artifact(s); " + "; ".join(errors)[:400]
        _record(task_id=task_id, platform="telegram", chat_id=chat_id, reason=reason, verdict="failed",
                subject=subject, event_kind=event_kind, artifacts=len(candidates),
                journal=journal, notify_journal=notify_journal)
        logger.warning("[Telegram] kanban owner mirror FAILED for %s to %s: %s", task_id, chat_id, reason)
        return reason

    reason = f"{MIRROR_DELIVERED}:{sent}_artifact(s)"
    _record(task_id=task_id, platform="telegram", chat_id=chat_id, reason=reason, verdict="delivered",
            subject=subject, event_kind=event_kind, artifacts=sent,
            journal=journal, notify_journal=notify_journal)
    logger.info("[Telegram] kanban owner mirror delivered %d artifact(s) of card %s to %s (source %s/%s)",
                sent, task_id, chat_id, source_platform or "?", source_chat_id or "?")
    return reason
