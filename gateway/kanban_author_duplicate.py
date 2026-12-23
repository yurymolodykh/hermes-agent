"""Duplicate a card's terminal artifact/questions to its AUTHOR's Telegram chat.

Owner rule 2026-12-14 (delivery by setting-chat): a card's final result goes ONLY to the
chat that placed it, and the author additionally gets a duplicate of the two classes that
need their attention — the final artifacts and the needs-attention questions/block reasons —
through their own Telegram chat. This module is that duplicate: a separate, address-routed
layer that never touches the subscription machinery (``kanban_notify_subs`` is the setting-chat
route and is left alone).

Design constraints, each a way this can go wrong:

* the AUTHOR is the person who ordered the card — not the assigning profile label. ``created_by``
  persists a verified person subject under multi-user identity; a Telegram-born card further
  names its own chat in the origin binding (``origin_platform == \"telegram\"`` → ``origin_chat_id``
  IS the author's chat). Resolution uses the Telegram origin or customer subject's ACL bindings;
  an unknown author never falls back to the host owner's address.
* only TWO classes ride the duplicate: ``final`` (a completion that produced deliverable artifacts)
  and ``decision`` (a block/question that needs attention), both from
  ``owner_delivery_policy.classify_kanban_event``. A routine completion with no artifacts is a
  journaled skip, and a card whose author has no Telegram is an honest ``no-telegram-for-author``
  row — silence is never the bug, a missing trace is.
* deduplication by RECIPIENT, not by platform: if the author's own Telegram chat already holds a
  subscription on this card, that subscription's own tick delivers to it, and a duplicate here
  would be a second copy. A colleague's Telegram subscription does not suppress the author's copy.
* the duplicate is always best-effort and journaled either way; it never rewinds a claim and never
  raises into the delivery tick.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

#: Stable reason prefixes for the delivery/suppression journals. Readers grep by these.
DUPLICATE_DELIVERED = "author-duplicate:delivered"
DUPLICATE_SKIPPED = "author-duplicate:skipped"
DUPLICATE_FAILED = "author-duplicate:failed"

#: Classes that may duplicate to the author's Telegram (from owner_delivery_policy).
_FINAL_CLASS = "final"
_DECISION_CLASS = "decision"


def duplicate_journal_path() -> Path:
    """``<HERMES_HOME>/logs/author-duplicate.jsonl`` — this layer's OWN journal (read at call time).

    Deliberately separate from ``delivery-journal.log`` / ``delivery-policy-suppressed.log``: those
    two are the owner-policy record of the SUBSCRIPTION delivery, and a reader that asserts "this
    card's decision was delivered, not suppressed" must not see another layer's skip rows. One
    layer, one journal — dedup reads the same file it writes.
    """
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "logs" / "author-duplicate.jsonl"


def _journal(
    *,
    task_id: str,
    event_kind: str,
    reason: str,
    chat_id: str,
    delivery: bool,
    artifacts: Sequence[str] = (),
    path: Optional[Path] = None,
) -> None:
    """Write one jsonl row (delivered / skipped / failed) to this layer's journal; never raises."""
    import json
    import time

    row: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "task_id": task_id,
        "event_kind": event_kind,
        "platform": "telegram",
        "chat_id": chat_id,
        "reason": reason,
        "delivered": bool(delivery),
    }
    if artifacts:
        row["artifacts"] = list(artifacts)
    target = Path(path) if path is not None else duplicate_journal_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        logger.debug("kanban author duplicate: journal write failed", exc_info=True)


def _telegram_origin_chat(task: Any) -> str:
    """The card's author Telegram chat when it was born in one (``\"\"`` otherwise)."""
    try:
        platform = str(getattr(task, "origin_platform", "") or "").strip().lower()
        chat_id = str(getattr(task, "origin_chat_id", "") or "").strip()
    except Exception:  # health: allow BLE001 -- an unreadable card is "unknown origin"
        return ""
    if platform == "telegram" and chat_id and chat_id != "unknown":
        return chat_id
    return ""


def _author_subject_from_subs(subs: list[dict]) -> str:
    """The author's person subject from the customer subscription trace (``\"\"`` when unknown)."""
    for sub in subs:
        meta = sub.get("delivery_metadata")
        if isinstance(meta, dict) and str(meta.get("customer_subject") or "").strip():
            return str(meta["customer_subject"]).strip()
    return ""


def author_telegram_addresses(task: Any, subs: list[dict]) -> list[str]:
    """The card author's Telegram chats (deduplicated, provable addresses only).

    ``subs`` is the card's ``kanban_notify_subs`` rows (read by the caller so one connection serves
    both the notifier and this module). Empty when the author is unknown or has no Telegram binding
    — the caller journals ``no-telegram-for-author`` rather than guess.

    The author is read from ``created_by`` first, then from the card's inherited
    ``origin_user_id`` — a child sliced by a worker names the worker as creator but carries
    the tree root's requester in its origin binding. A bare numeric stamp counts as a
    Telegram address (the owner's bootstrap record predates the ``tg:`` convention; the
    same normalization ``kanban_customer._stamp_address`` applies, t_e9e14f27).
    """
    try:
        import hermes_acl_bindings as bindings
        from hermes_cli.kanban_customer import telegram_addresses

        registry = bindings.load_cached()
        if registry is None:
            return []
        for subject in (getattr(task, "created_by", ""), getattr(task, "origin_user_id", "")):
            person = registry.person_of(str(subject or "").strip())
            record = registry.record(person) if person else None
            if not record or record.shared:
                continue
            # Only stamps explicitly stored on the creator's personal registry record
            # qualify — a bare subject or a subscription is not evidence of a binding.
            found = telegram_addresses(person)
            if found:
                return list(dict.fromkeys(found))
        return []
    except Exception:  # health: allow BLE001 -- an unreadable registry contributes nothing
        logger.debug("kanban author duplicate: bindings registry unavailable", exc_info=True)
        return []


def author_own_telegram_subscription_chats(subs: list[dict]) -> set[str]:
    """The AUTHOR's OWN Telegram subscription chats on the card — the dedup fact.

    When the author's Telegram chat already holds a subscription on this card, its own tick
    delivers the terminal events there, and a duplicate here would be a second copy. A colleague's
    Telegram chat does not appear here and does not suppress the author's copy.
    """
    own = {
        str(sub.get("chat_id") or "").strip() for sub in subs
        if str(sub.get("platform") or "").strip().lower() == "telegram"
        and str(sub.get("chat_id") or "").strip()
    }
    return {c for c in own if c}


def _existing_artifact_paths(event_payload: Any) -> list[str]:
    """Deliverable artifact paths from a ``completed`` payload, existing files only (``test -f``)."""
    from gateway.owner_delivery_policy import artifact_paths

    raw = event_payload.get("artifacts") if isinstance(event_payload, dict) else None
    entries = raw if isinstance(raw, (list, tuple)) else ()
    out: list[str] = []
    for path in artifact_paths(entries):
        expanded = os.path.expanduser(path)
        if expanded and expanded not in out and os.path.isfile(expanded):
            out.append(expanded)
    return out


def classify_duplicate_event(kind: str, payload: Any, task: Any,
                            has_open_ancestor: bool, *,
                            suppress_summary_only: bool = False,
                            platform: str = "",
                            suppress_terminal_assignees: Sequence[str] = (),
                            extensions: Optional[Sequence[str]] = None) -> tuple[Optional[str], str]:
    """``(class, reason)`` for the duplicate gate: only ``final``/``decision`` ride it.

    The owner-policy settings of the profile are forwarded so its exceptions
    (``suppress_terminal_assignees``, ``suppress_summary_only_completion``) apply to the
    duplicate exactly as they do to the subscription delivery.
    """
    try:
        from gateway.owner_delivery_policy import classify_kanban_event

        return classify_kanban_event(
            kind=kind, payload=payload, task=task, has_open_ancestor=has_open_ancestor,
            extensions=extensions,
            suppress_summary_only=suppress_summary_only,
            platform=platform,
            suppress_terminal_assignees=suppress_terminal_assignees,
        )
    except Exception:  # health: allow BLE001 -- an unclassifiable event skips, not fails
        logger.debug("kanban author duplicate: cannot classify %s", kind, exc_info=True)
        return None, f"service:{kind}"


def _decision_line(payload: Any, task_id: str, reason: str) -> str:
    """One line naming WHY the card needs attention: the human reason when the block carried one."""
    detail = ""
    if isinstance(payload, dict):
        for key in ("reason", "block_reason", "question", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                detail = value.strip()
                break
    if detail:
        detail = " ".join(detail.split())
        if len(detail) > 300:
            detail = detail[:297] + "..."
        return f"Карточка {task_id} требует внимания: {detail} ({reason})"
    return f"Карточка {task_id} требует внимания: {reason}"


def duplicate_text_for_event(ev: Any, cls: str, *, task: Any, reason: str) -> Optional[str]:
    """The one message for the duplicate: artifact path list (``final``) or reason line (``decision``)."""
    task_id = str(getattr(task, "id", "") or "")
    if cls == _FINAL_CLASS:
        paths = _existing_artifact_paths(getattr(ev, "payload", None))
        if not paths:
            return None
        lines = [f"Карточка {task_id} завершена — артефакты (дубль автору):"]
        lines.extend(f"  {p}" for p in paths)
        return "\n".join(lines)
    return _decision_line(getattr(ev, "payload", None), task_id, reason)


def _already_duplicated(task_id: str, journal: Optional[Path]) -> bool:
    """Whether this card's terminal event was already duplicated (dedup across a retry tick)."""
    if not task_id:
        return False
    target = Path(journal) if journal is not None else duplicate_journal_path()
    if not target.exists():
        return False
    import json

    try:
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or task_id not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("task_id") == task_id and str(row.get("reason") or "").startswith(DUPLICATE_DELIVERED):
                    return True
    except OSError:
        logger.debug("kanban author duplicate: cannot read the duplicate journal", exc_info=True)
    return False


async def deliver_author_duplicate(
    *,
    runner: Any,
    task: Any,
    events: list,
    subs: list[dict],
    board: Optional[str] = None,
    profile: Optional[str] = None,
    has_open_ancestor: bool = False,
    journal: Optional[Path] = None,
    policy: Any = None,
) -> str:
    """Send the two author-facing classes to the author's Telegram; returns the journalled reason.

    Never raises into the delivery tick. ``events`` is the subscription's already-claimed terminal
    events; ``subs`` the card's ``kanban_notify_subs`` rows. Only ``final`` (with existing artifact
    paths) and ``decision`` (block/question) events produce a message; every other terminal event is
    a journaled skip and an author with no Telegram is ``no-telegram-for-author``. ``board`` is
    accepted for signature parity with the artifact mirror; the address comes from the card, not
    the board path.

    ``policy`` is the tick's ``kanban.owner_delivery_policy`` (``OwnerDeliveryConfig``); when
    ``suppress_author_duplicate`` is true the duplicate is not sent and the suppression is
    journalled. The same policy's ``suppress_terminal_assignees`` and
    ``suppress_summary_only_completion`` reach the classifier so the profile's exceptions hold
    for duplicates too.
    """
    task_id = str(getattr(task, "id", "") or "")
    if not task_id or not events:
        return ""
    kinds = ",".join(str(getattr(ev, "kind", "") or "") for ev in events)

    if policy is None:
        try:
            from gateway.owner_delivery_policy import owner_delivery_config

            policy = owner_delivery_config()
        except Exception:  # health: allow BLE001 -- an unreadable policy keeps the old behaviour
            logger.debug("kanban author duplicate: policy unavailable", exc_info=True)
            policy = None

    if policy is not None and getattr(policy, "suppress_author_duplicate", False):
        reason = f"{DUPLICATE_SKIPPED}:suppressed:suppress_author_duplicate"
        _journal(task_id=task_id, event_kind=kinds, delivery=False, reason=reason,
                 chat_id="", path=journal)
        logger.info("kanban author duplicate: suppressed by owner_delivery_policy for %s", task_id)
        return reason

    suppress_summary_only = bool(getattr(policy, "suppress_summary_only_completion", False))
    assignee_suppression = tuple(getattr(policy, "suppress_terminal_assignees", ()) or ())
    extensions = getattr(policy, "artifact_extensions", None)

    deliverables: list[str] = []
    for ev in events:
        cls, reason = classify_duplicate_event(
            str(getattr(ev, "kind", "") or ""), getattr(ev, "payload", None), task,
            has_open_ancestor=has_open_ancestor,
            suppress_summary_only=suppress_summary_only,
            platform="telegram",
            suppress_terminal_assignees=assignee_suppression,
            extensions=extensions,
        )
        if cls not in (_FINAL_CLASS, _DECISION_CLASS):
            # A routine terminal event (start, a service give-up, an empty completion) is not a
            # duplicate class: journal why, keep the cursor truth, stay silent to Telegram.
            _journal(task_id=task_id, event_kind=str(getattr(ev, "kind", "") or ""), delivery=False,
                     reason=f"{DUPLICATE_SKIPPED}:{cls or reason or 'not-a-duplicate-class'}",
                     chat_id="", path=journal)
            continue
        text = duplicate_text_for_event(ev, cls, task=task, reason=reason)
        if text:
            deliverables.append(text)
        elif cls == _FINAL_CLASS:
            # Classified as a final result but no deliverable file exists on disk: there is
            # nothing to list, so the author gets no copy — journaled, never a silent drop.
            _journal(task_id=task_id, event_kind=str(getattr(ev, "kind", "") or ""), delivery=False,
                     reason=f"{DUPLICATE_SKIPPED}:no_artifact_completion:{reason}",
                     chat_id="", path=journal)

    if not deliverables:
        return ""

    author_chats = author_telegram_addresses(task, subs)
    if not author_chats:
        _journal(task_id=task_id, event_kind=kinds, delivery=False,
                 reason="no-telegram-for-author", chat_id="", path=journal)
        logger.info("kanban author duplicate: no Telegram address for author of %s", task_id)
        return "no-telegram-for-author"

    if _already_duplicated(task_id, journal=journal):
        _journal(task_id=task_id, event_kind=kinds, delivery=False,
                 reason=f"{DUPLICATE_SKIPPED}:already-duplicated", chat_id=", ".join(author_chats), path=journal)
        return f"{DUPLICATE_SKIPPED}:already-duplicated"

    own_subs = author_own_telegram_subscription_chats(subs)
    targets = [chat for chat in author_chats if chat not in own_subs]
    if not targets:
        _journal(task_id=task_id, event_kind=kinds, delivery=False,
                 reason=f"{DUPLICATE_SKIPPED}:telegram-subscription-exists",
                 chat_id=", ".join(author_chats), path=journal)
        return f"{DUPLICATE_SKIPPED}:telegram-subscription-exists"

    from gateway.kanban_owner_mirror import _telegram_adapter

    adapter = _telegram_adapter(runner, profile)
    if adapter is None:
        _journal(task_id=task_id, event_kind=kinds, delivery=False,
                 reason=f"{DUPLICATE_SKIPPED}:telegram-adapter-unavailable",
                 chat_id=", ".join(targets), path=journal)
        return f"{DUPLICATE_SKIPPED}:telegram-adapter-unavailable"

    text = "\n\n".join(deliverables)
    errors: list[str] = []
    sent = 0
    for chat_id in targets:
        try:
            result = await adapter.send(chat_id, text, metadata={"notification_category": "result",
                                                                "kanban_author_duplicate": True})
            if getattr(result, "success", True) is False:
                errors.append(f"{chat_id}: {getattr(result, 'error', None) or 'send failed'}")
            else:
                sent += 1
        except Exception as exc:  # health: allow BLE001 -- report, never raise into the tick
            errors.append(f"{chat_id}: {exc}")

    if errors:
        reason = (f"{DUPLICATE_FAILED}:{sent}/{len(targets)}; " + "; ".join(errors))[:400]
        _journal(task_id=task_id, event_kind=kinds, delivery=False, reason=reason,
                 chat_id=", ".join(targets), path=journal)
        logger.warning("[Telegram] kanban author duplicate FAILED for %s to %s: %s", task_id, targets, reason)
        return reason

    reason = f"{DUPLICATE_DELIVERED}:{len(targets)}_recipient(s)"
    _journal(task_id=task_id, event_kind=kinds, delivery=True, reason=reason,
             chat_id=", ".join(targets), path=journal)
    logger.info("[Telegram] kanban author duplicate delivered %s event(s) of %s to %s",
                len(deliverables), task_id, targets)
    return reason
