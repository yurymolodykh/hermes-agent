"""Owner-facing delivery policy: three message classes, one classifier.

The owner's Telegram chat carries exactly three kinds of messages:

* ``session_reply``   — the assistant's reply inside a conversation that started in
  that chat (delivered by the chat loop, never by this policy's callers);
* ``final_artifact``  — the finished deliverables of a card/mission, from ANY origin
  channel (a mission's result belongs to the owner whoever started it);
* ``needs_attention`` — an alert, a question, a block that only a human can lift, a
  confirmation without which the work stands still.

Everything else — a card crashing, timing out, being commented on, moving through
review, a duty monitor's "nothing changed, here is what I looked at" digest, a
duplicate of a digest already sent — is machine flow: ``suppressed:<reason>``.

ONE seam (:func:`classify_message`) decides this for both producers — the Kanban
notifier and cron delivery — so the two can no longer disagree. Artifacts and
alerts are checked BEFORE every suppression rule: an extension whitelist or a
routine-digest rule must never be able to eat a deliverable or a question.

This module is the pure decision layer: no I/O except the best-effort journals and
the digest ledger, so callers (and their tests) can ask "would this reach this
recipient?" without an adapter, a database or a clock.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

# Deliverable file types the owner accepts in chat. Source, log and diff artifacts stay
# on disk: they are re-readable evidence for the board, not a message.
DEFAULT_ARTIFACT_EXTENSIONS = (
    ".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".html", ".htm",
    ".png", ".jpg", ".jpeg", ".svg", ".webp", ".zip", ".csv", ".txt",
)

# Block kinds that are a genuine owner decision: nobody else can move the card.
_DECISION_BLOCK_KINDS = frozenset({"needs_input", "capability"})

_SUPPRESSION_LOG_NAME = "delivery-policy-suppressed.log"
_DELIVERY_LOG_NAME = "delivery-journal.log"
_DIGEST_LEDGER_NAME = "cron-digest-seen.json"

#: The three classes a chat is allowed to receive. Anything else is ``suppressed:<reason>``.
CLASS_SESSION_REPLY = "session_reply"
CLASS_FINAL_ARTIFACT = "final_artifact"
CLASS_NEEDS_ATTENTION = "needs_attention"
CLASS_SUPPRESSED = "suppressed"

#: Machine-readable suppression reasons the owner's observability contract names.
REASON_ROUTINE_DIGEST = "routine_digest"
REASON_NO_ARTIFACT_COMPLETION = "no_artifact_completion"
REASON_DUPLICATE = "duplicate"
REASON_FOREIGN_USER = "foreign_user"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OwnerDeliveryConfig:
    """``kanban.owner_delivery_policy`` — applies to every covered chat, owner or not.

    ``platforms`` is the whole scoping rule: the policy is not tied to one chat id,
    so every Telegram user gets the same three classes and nobody's events leak into
    another chat. ``deliver_summary_only_completion`` is the escape hatch for a card
    that finishes with a text handoff and no file (off by default: that is the
    "step done" chatter rule 3 removes).
    """

    enabled: bool = True
    platforms: tuple[str, ...] = ("telegram",)
    artifact_extensions: tuple[str, ...] = DEFAULT_ARTIFACT_EXTENSIONS
    deliver_summary_only_completion: bool = False

    @classmethod
    def from_config(cls, kanban_cfg: Optional[Mapping[str, Any]]) -> OwnerDeliveryConfig:
        """Read the policy block; anything malformed degrades to the shipped defaults."""
        raw = (kanban_cfg or {}).get("owner_delivery_policy")
        if not isinstance(raw, Mapping):
            return cls()
        enabled = raw.get("enabled", True)
        enabled = bool(enabled) if isinstance(enabled, bool) else True
        platforms = _string_tuple(raw.get("platforms"), cls.platforms)
        extensions = _string_tuple(raw.get("artifact_extensions"), cls.artifact_extensions, normalize_ext=True)
        summary_only = raw.get("deliver_summary_only_completion", False)
        return cls(
            enabled=enabled,
            platforms=platforms,
            artifact_extensions=extensions,
            deliver_summary_only_completion=(summary_only if isinstance(summary_only, bool) else False),
        )

    def covers(self, platform: str) -> bool:
        """Whether this policy governs ``platform`` (case-insensitive)."""
        return self.enabled and (platform or "").strip().lower() in {
            p.strip().lower() for p in self.platforms if p and p.strip()
        }


def _string_tuple(value: Any, default: Sequence[str], *, normalize_ext: bool = False) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [part for part in value.replace(";", ",").split(",")]
    if not isinstance(value, (list, tuple)):
        return tuple(default)
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        if normalize_ext:
            text = text.lower()
            if not text.startswith("."):
                text = "." + text
        out.append(text)
    return tuple(out) or tuple(default)


def filter_artifacts(paths: Iterable[Any], extensions: Optional[Sequence[str]] = None) -> list[str]:
    """Keep only deliverable paths whose extension is whitelisted; order preserved.

    A DIAGNOSTIC, not a gate: :func:`classify_kanban_event` and the notifier no longer discard a
    card's artifact because of its suffix (a producer's ``.py`` script is a result like a PDF).
    This stays so the caller can name, in the delivery journal, exactly which files the owner's
    extension list would have dropped.
    """
    allowed = {ext.lower() for ext in (extensions if extensions is not None else DEFAULT_ARTIFACT_EXTENSIONS)}
    kept: list[str] = []
    for path in paths or ():
        if not isinstance(path, str) or not path.strip():
            continue
        suffix = Path(path.strip()).suffix.lower()
        if suffix in allowed and path not in kept:
            kept.append(path)
    return kept


def artifact_paths(paths: Iterable[Any]) -> list[str]:
    """Every usable artifact path, unfiltered by extension (order preserved, de-duplicated).

    The board's deliverable rule is about WHO the work belongs to, not about suffixes: a card's
    script, log, JSON or archive is team material exactly as a PDF is.
    """
    out: list[str] = []
    for path in paths or ():
        if not isinstance(path, str) or not path.strip():
            continue
        if path not in out:
            out.append(path)
    return out


def offlist_artifacts(paths: Iterable[Any], extensions: Optional[Sequence[str]] = None) -> list[str]:
    """The paths the owner's extension whitelist would have dropped — journalled, never hidden."""
    raw = artifact_paths(paths)
    kept = set(filter_artifacts(raw, extensions))
    return [path for path in raw if path not in kept]


def _payload_value(payload: Optional[Mapping[str, Any]], *keys: str) -> str:
    for key in keys:
        value = (payload or {}).get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _block_kind(payload: Optional[Mapping[str, Any]]) -> str:
    return _payload_value(payload, "kind", "block_kind").lower()


def classify_kanban_event(
    *,
    kind: str,
    payload: Optional[Mapping[str, Any]] = None,
    task: Any = None,
    has_open_ancestor: bool = False,
    artifacts: Optional[Iterable[Any]] = None,
    extensions: Optional[Sequence[str]] = None,
    deliver_summary_only: bool = False,
) -> tuple[Optional[str], str]:
    """``(category, reason)`` for one kanban event; category ∈ ``final_artifact|needs_attention|None``.

    Kept as the notifier's entry point; the decision itself lives in
    :func:`classify_message`, so a cron report and a card event answer to one rule set.
    ``reason`` is the machine-readable why, written to the suppression journal for every
    event that returns ``None`` so nothing disappears silently.
    """
    kind = (kind or "").strip()
    payload = payload or {}
    block_kind = _block_kind(payload)
    decision, reason = classify_message(
        source="kanban", kind=kind, payload=payload, task=task,
        has_open_ancestor=has_open_ancestor, artifacts=artifacts,
        extensions=extensions, deliver_summary_only=deliver_summary_only,
    )
    return (None, reason) if decision is None else (decision, reason)


def classify_message(
    *,
    source: str,
    kind: str = "",
    payload: Optional[Mapping[str, Any]] = None,
    task: Any = None,
    has_open_ancestor: bool = False,
    artifacts: Optional[Iterable[Any]] = None,
    extensions: Optional[Sequence[str]] = None,
    deliver_summary_only: bool = False,
    text: str = "",
    is_digest: bool = False,
    digest_key: Optional[str] = None,
    already_delivered: Optional[bool] = None,
) -> tuple[Optional[str], str]:
    """THE classifier: ``(class, reason)`` for one message on its way to a chat.

    ``class`` is ``final_artifact`` or ``needs_attention`` when the message must go,
    ``None`` when it must be suppressed (with ``reason`` saying why). ``session_reply``
    is returned for a conversational turn so the caller can recognise it, but this
    function is never the delivery path for one.

    ``source`` selects the shape of the input:

    * ``"kanban"`` — a card event (``kind``/``payload``/``task``);
    * ``"cron"``   — a finished job's report (``text``/``is_digest``/``digest_key``).

    ORDER IS THE SAFETY CONTRACT. Alerts and artifacts are tested before any
    suppression rule, so no digest heuristic, dedupe key or extension list can eat a
    question or a deliverable.
    """
    src = (source or "").strip().lower()
    if src == "cron":
        return _classify_cron_message(
            text=text, is_digest=is_digest, digest_key=digest_key,
            already_delivered=already_delivered,
        )
    return _classify_kanban_message(
        kind=kind, payload=payload, task=task, has_open_ancestor=has_open_ancestor,
        artifacts=artifacts, extensions=extensions,
        deliver_summary_only=deliver_summary_only,
    )


def _classify_kanban_message(
    *,
    kind: str,
    payload: Mapping[str, Any],
    task: Any,
    has_open_ancestor: bool,
    artifacts: Optional[Iterable[Any]],
    extensions: Optional[Sequence[str]],
    deliver_summary_only: bool,
) -> tuple[Optional[str], str]:
    """Card-event half of :func:`classify_message` (unchanged decisions, new names)."""
    kind = (kind or "").strip()
    block_kind = _block_kind(payload)

    # --- needs_attention first: a question never depends on anything below. ---
    if kind == "blocked":
        if block_kind in _DECISION_BLOCK_KINDS:
            return CLASS_NEEDS_ATTENTION, f"blocked:{block_kind}"
        if not block_kind:
            # Untyped block (legacy generic ``kanban_block()``): nothing auto-continues it.
            # Only ``dependency`` is re-queued by the core (``_route_block`` in
            # hermes_cli/kanban_db.py sends it back to ``todo``); every other block —
            # including one with no kind at all — waits for a human. That is a decision.
            return CLASS_NEEDS_ATTENTION, "blocked:untyped"
        return None, f"service:blocked:{block_kind}"
    if kind == "block_loop_detected":
        if block_kind == "needs_input":
            return CLASS_NEEDS_ATTENTION, "block_loop_detected:needs_input"
        return None, "service:block_loop_detected"
    if kind == "status":
        status = _payload_value(payload, "status").lower()
        if status == "blocked" and block_kind in _DECISION_BLOCK_KINDS:
            return CLASS_NEEDS_ATTENTION, f"status:blocked:{block_kind}"
        return None, f"service:status:{status or 'unknown'}"
    if kind == "gave_up":
        if payload.get("sticky") is True:
            # A sticky give-up is parked on purpose (``bounded_continue`` writes
            # ``sticky`` when it applied its own policy) and ``recompute_ready`` holds it
            # for an operator forever. ``spawn_auto_blocked`` lands here too. Nobody
            # resumes it automatically — the owner has to.
            return CLASS_NEEDS_ATTENTION, "gave_up:sticky_park"
        return None, "service:gave_up"
    if kind in {"crashed", "timed_out"}:
        # A crash is not silently swallowed: it is a *machine* failure the dispatcher
        # retries. When retries are exhausted the card lands as ``gave_up``/sticky, which
        # IS delivered. So a bare crash/timed-out row stays on the board.
        return None, f"service:{kind}"

    # --- final_artifact: a completed card with files OUTRANKS every suppression rule. ---
    if kind == "completed":
        raw_artifacts = artifacts
        if raw_artifacts is None:
            # Accept the paths straight off the event payload: that is where the handoff
            # writes them, and a caller that has the payload must not also have to unwrap it.
            raw_artifacts = (payload or {}).get("artifacts") or ()
        paths = raw_artifacts if isinstance(raw_artifacts, (list, tuple)) else ()
        # An artifact's SUFFIX is not a delivery gate: the card's script/log/JSON is team
        # material exactly as a PDF is. The owner's extension list no longer decides whether a
        # completion carries a deliverable; it only annotates the journal (:func:`offlist_artifacts`).
        kept = artifact_paths(paths)
        if kept:
            offlist = offlist_artifacts(paths, extensions)
            reason = f"final:{len(kept)}_artifact(s)"
            if offlist:
                # Not a drop — the file still rides out — but the journal should say that the
                # owner's "deliverables only" list would have hidden it, so a future tightening
                # has the evidence rather than silence.
                reason = f"{reason}:offlist={len(offlist)}"
            # An intermediate card's file is still a result the origin asked for; the
            # ancestor rule only silences empty/text-only handoffs.
            return CLASS_FINAL_ARTIFACT, reason
        summary = _payload_value(payload, "summary")
        if not summary and task is not None:
            summary = str(getattr(task, "result", "") or "").strip()
        if has_open_ancestor:
            return None, "service:intermediate_card"
        if summary and deliver_summary_only:
            return CLASS_FINAL_ARTIFACT, "final:summary"
        # Rule 3: a card that finished without producing a file and without asking for a
        # decision is exactly the "step done" chatter the owner removed.
        return None, f"{REASON_NO_ARTIFACT_COMPLETION}:empty_completed" if not summary \
            else f"{REASON_NO_ARTIFACT_COMPLETION}:summary_only"

    if kind in {"review_requested", "changes_requested", "commented", "archived", "unblocked"}:
        return None, f"service:{kind}"
    return None, f"service:{kind or 'unknown'}"


# --- cron-report classification -------------------------------------------------------

#: A report that announces its own failure/alert is ``needs_attention`` regardless of shape.
_CRON_ALERT_MARKERS = (
    "[cron_failure]",
    "⚠",
    "failed",
    "failure",
    "провал",
    "ошибка",
    "не удалось",
    "alert",
    "требует внимания",
)

#: Phrases a duty monitor writes when it looked and found nothing needing a human.
_CRON_NOACTION_MARKERS = (
    "changed: false",
    '"changed": false',
    "hard: []",
    '"hard": []',
    "ничего не изменил",
    "ничего не делал",
    "без действий",
    "no change",
    "ничего не найдено",
)

#: Machine extension list — a cron report that is only a file path with these suffixes is a
#: deliverable, and the whitelist gate must not be able to call it a digest.
_CRON_ARTIFACT_SUFFIXES = DEFAULT_ARTIFACT_EXTENSIONS


def _text_has_any(text: str, markers: Iterable[str]) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in markers)


def _report_names_artifact(text: str) -> bool:
    """True when the report itself is (or explicitly hands over) a deliverable file."""
    low = (text or "").lower()
    return any(f".{ext.lstrip('.')}" in low for ext in _CRON_ARTIFACT_SUFFIXES)


def _classify_cron_message(
    *, text: str, is_digest: bool, digest_key: Optional[str],
    already_delivered: Optional[bool],
) -> tuple[Optional[str], str]:
    """Cron half of :func:`classify_message`.

    A finished job's report reaches the chat only when it (a) asks for a decision or
    announces a failure — ``needs_attention`` — or (b) hands over a final artifact.
    A digest of an unchanged state, or a report that says in its own words that it took
    no action, is a routine digest: it stays in ``cron/output/``. A digest key that was
    already delivered is a duplicate.
    """
    body = (text or "").strip()
    if not body:
        return None, f"{REASON_ROUTINE_DIGEST}:empty"

    # (a) An alert always wins, digest flag or not.
    if _text_has_any(body, _CRON_ALERT_MARKERS):
        return CLASS_NEEDS_ATTENTION, "cron:alert"

    # (b) A deliverable handed over by the report itself.
    if _report_names_artifact(body):
        return CLASS_FINAL_ARTIFACT, "cron:artifact"

    # (c) Dedupe AFTER the two allowed classes: the same digest must not go twice, but a
    # repeat of a real alarm is not a duplicate to hide.
    if digest_key and already_delivered:
        return None, f"{REASON_DUPLICATE}:{digest_key}"

    # (d) Everything else that is a digest, or admits it changed nothing, is routine.
    if is_digest or _text_has_any(body, _CRON_NOACTION_MARKERS):
        return None, REASON_ROUTINE_DIGEST

    # (e) A short, substantive report with no artifact and no alert is still the
    # "here is what I looked at" class the owner removed — suppress and name it.
    return None, f"{REASON_ROUTINE_DIGEST}:report_without_artifact"


def digest_key_for(job_id: str, text: str) -> str:
    """Stable key of one cron report's *content* — dedupe by digest, not by run.

    The key is the job id plus the normalized-digest hash of the report, so a rerun that
    produces a byte-identical report collides (``duplicate``) while a materially changed
    report does not. Caller passes the stored ``digest_key`` back in as
    ``already_delivered`` once it has actually sent it.
    """
    import hashlib
    import re
    norm = re.sub(r"\s+", " ", (text or "").strip())
    return f"{job_id}:{hashlib.sha256(norm.encode('utf-8', 'replace')).hexdigest()[:16]}"


def digest_ledger_path() -> Path:
    """``<HERMES_HOME>/cron/cron-digest-seen.json`` — what was already delivered, per job."""
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "cron" / _DIGEST_LEDGER_NAME



# --- suppression journal -------------------------------------------------------------


def suppression_log_path() -> Path:
    """``<HERMES_HOME>/logs/delivery-policy-suppressed.log`` (read at call time, profile-aware)."""
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "logs" / _SUPPRESSION_LOG_NAME


def delivery_log_path() -> Path:
    """``<HERMES_HOME>/logs/delivery-journal.log`` — what WAS delivered, and why.

    Separate from the suppression log on purpose: a file that rode out is not a suppressed event,
    and counting it as one would make the "how much did we hide" figure a lie.
    """
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "logs" / _DELIVERY_LOG_NAME


def record_delivered(
    *,
    task_id: str,
    event_kind: str,
    platform: str,
    chat_id: str,
    reason: str,
    path: Optional[Path] = None,
    now: Optional[float] = None,
) -> bool:
    """Append one jsonl row to the DELIVERY journal; never raises.

    Same shape as :func:`record_suppressed` so one reader can scan both, and the same rule: a
    journal failure is a logging problem, never a delivery problem.
    """
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time())),
        "task_id": task_id,
        "event_kind": event_kind,
        "platform": platform,
        "chat_id": chat_id,
        "reason": reason,
    }
    try:
        target = Path(path) if path is not None else delivery_log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except OSError as exc:
        logger.debug("kanban owner policy: cannot append delivery journal: %s", exc)
        return False


def record_suppressed(
    *,
    task_id: str,
    event_kind: str,
    platform: str,
    chat_id: str,
    reason: str,
    path: Optional[Path] = None,
    now: Optional[float] = None,
) -> bool:
    """Append one jsonl row to the suppression journal; never raises.

    Returns whether the row landed — a journal failure is a logging problem and must
    not turn into a delivery problem.
    """
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time())),
        "task_id": task_id,
        "event_kind": event_kind,
        "platform": platform,
        "chat_id": chat_id,
        "reason": reason,
    }
    try:
        target = Path(path) if path is not None else suppression_log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except OSError as exc:  # journal unavailable is a logging problem, not a delivery one
        logger.debug("kanban owner policy: cannot append suppression journal: %s", exc)
        return False
