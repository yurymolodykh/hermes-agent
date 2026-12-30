"""Owner-facing kanban delivery policy: decisions, final deliverables and failures only.

The owner's Telegram chat carries exactly four kinds of messages: the assistant's
own reply inside a conversation, the finished deliverables of a card, requests
that need the owner's decision, and the explicit "не выполнено" outcome of a
terminal failure (crashed / timed_out / gave_up). Everything else the notifier can
observe — a card being commented on, moving through review, plain status moves — is
machine flow and stays on the board.

This module is the pure decision layer: no I/O except the best-effort suppression
journal, so the notifier (and its tests) can ask "would this event reach the owner?"
without an adapter, a database or a clock.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

# Deliverable file types the owner accepts in chat. Source, log and diff artifacts stay
# on disk: they are re-readable evidence for the board, not a message. Markdown is on the
# list because it is a report format, not a source file: a card's ``.md`` write-up is the
# deliverable itself. Everything else a run produces along the way (``.py``, ``.json``,
# ``.log``, ``.diff``, ``.jsonl``) is re-readable evidence for the board.
DEFAULT_ARTIFACT_EXTENSIONS = (
    ".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".html", ".htm",
    ".png", ".jpg", ".jpeg", ".svg", ".webp", ".zip", ".csv", ".txt",
    ".md", ".markdown",
)

# Block kinds that are a genuine owner decision: nobody else can move the card.
_DECISION_BLOCK_KINDS = frozenset({"needs_input", "capability"})

_SUPPRESSION_LOG_NAME = "delivery-policy-suppressed.log"
_DELIVERY_LOG_NAME = "delivery-journal.log"
#: Unified delivery journal (card t_2912af8e): one JSONL row per delivery event AND per
#: suppression, so "did the owner get their result, question or file" is one query instead
#: of a manual join of the two legacy logs across every profile home.
_DELIVERY_EVENTS_NAME = "delivery-events.jsonl"

#: Unified-journal outcomes. ``delivered``/``suppressed`` are written by
#: :func:`record_delivered`/:func:`record_suppressed`; ``failed`` marks a row whose reason
#: proves the event did not arrive (the mission-terminal fail spelling) and is reserved for
#: future writers that observe a send error directly.
OUTCOME_DELIVERED = "delivered"
OUTCOME_SUPPRESSED = "suppressed"
OUTCOME_FAILED = "failed"

_DIGEST_LEDGER_NAME = "cron-digest-seen.json"

#: Class names of the shared message-class contract. The kanban lane keeps its historical
#: spellings (``final`` / ``decision``) because the notifier's wake bookkeeping and
#: ``kanban_owner_mirror`` already compare against them; the aliases let the cron lane name
#: the same two classes without renaming a live contract.
CLASS_SESSION_REPLY = "session_reply"
CLASS_FINAL_ARTIFACT = "final"
CLASS_NEEDS_ATTENTION = "decision"
CLASS_SUPPRESSED = "suppressed"
#: Terminal failure outcome (card t_d854b5e4): ``crashed`` / ``timed_out`` / non-sticky
#: ``gave_up`` used to be journalled ``service:<kind>`` and the setting chat heard nothing —
#: 17 such rows in the 23.12 audit (``service:crashed`` 10, ``service:timed_out`` 7). The
#: owner waits for an итог that never comes. This class delivers an explicit "не выполнено"
#: line with the payload's reason and what happens next (dispatcher retry / human unblock).
CLASS_FAILED = "failed"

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
    another chat. A card that finishes with a text handoff and no file is a real
    ``final_artifact`` (that is what its summary IS, and losing it would be the safety
    failure rule 6 forbids); ``suppress_summary_only_completion`` is the explicit opt-out
    for an operator who wants file-only delivery.
    """

    enabled: bool = True
    platforms: tuple[str, ...] = ("telegram",)
    artifact_extensions: tuple[str, ...] = DEFAULT_ARTIFACT_EXTENSIONS
    suppress_summary_only_completion: bool = False
    suppress_terminal_assignees: tuple[str, ...] = ()
    #: Owner rule 20.12.2026: stop the author-duplicate Telegram message (the
    #: "Карточка t_… завершена — артефакты (дубль автору)" repeats). Off by default so an
    #: existing profile keeps the previous behaviour; the journal row is mandatory either way.
    suppress_author_duplicate: bool = False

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
        suppress_summary = raw.get("suppress_summary_only_completion", False)
        suppress_assignees = _string_tuple(raw.get("suppress_terminal_assignees"), ())
        suppress_duplicate = raw.get("suppress_author_duplicate", False)
        return cls(
            enabled=enabled,
            platforms=platforms,
            artifact_extensions=extensions,
            suppress_summary_only_completion=(
                suppress_summary if isinstance(suppress_summary, bool) else False),
            suppress_terminal_assignees=suppress_assignees,
            suppress_author_duplicate=(
                suppress_duplicate if isinstance(suppress_duplicate, bool) else False),
        )

    def covers(self, platform: str) -> bool:
        """Whether this policy governs ``platform`` (case-insensitive)."""
        return self.enabled and (platform or "").strip().lower() in {
            p.strip().lower() for p in self.platforms if p and p.strip()
        }


def owner_delivery_config() -> OwnerDeliveryConfig:
    """The active profile's ``kanban.owner_delivery_policy``, read at call time.

    Read per call (not at import) so flipping ``enabled`` is a live rollback: the next tick
    behaves the old way. An unreadable config keeps the shipped defaults — a config problem
    must never turn into a delivery problem.
    """
    try:
        from hermes_cli.config import load_config

        cfg = load_config()
        kanban_cfg = cfg.get("kanban", {}) if isinstance(cfg, dict) else {}
    except Exception:  # health: allow BLE001 -- config read is optional; defaults apply
        logger.debug("kanban owner policy: cannot read config; using defaults", exc_info=True)
        kanban_cfg = {}
    return OwnerDeliveryConfig.from_config(kanban_cfg)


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
    """Keep only paths whose extension is whitelisted; order preserved.

    This is the GATE for the owner's Telegram chat: the deliverable list says what the owner
    accepts as an attachment there, and everything else (scripts, logs, JSON, diffs) stays on the
    board. A file the card itself marks as final passes regardless (:func:`deliverable_artifacts`),
    so a per-unit artifact the list does not name is still deliverable when the card calls it final.
    """
    allowed = {ext.lower() for ext in (extensions if extensions is not None else DEFAULT_ARTIFACT_EXTENSIONS)}
    kept: list[str] = []
    for path in paths or ():
        path = _artifact_entry_path(path)
        if not path:
            continue
        suffix = Path(path).suffix.lower()
        if suffix in allowed and path not in kept:
            kept.append(path)
    return kept


def _artifact_entry_path(entry: Any) -> str:
    """The path named by one ``artifacts`` entry: a plain string or ``{"path": ..., "final": ...}``."""
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, Mapping):
        value = entry.get("path") or entry.get("file") or entry.get("source")
        if isinstance(value, str):
            return value.strip()
    return ""


def artifact_paths(paths: Iterable[Any]) -> list[str]:
    """Every usable artifact path, unfiltered by extension (order preserved, de-duplicated).

    Accepts both a plain path string and the annotated ``{"path": ..., "final": true}`` form, so
    one payload shape carries the artifact set and each artifact's own deliverable marking.
    """
    out: list[str] = []
    for path in paths or ():
        resolved = _artifact_entry_path(path)
        if resolved and resolved not in out:
            out.append(resolved)
    return out


def final_artifact_marks(payload: Optional[Mapping[str, Any]]) -> tuple[bool, tuple[str, ...]]:
    """``(whole_handoff_is_final, explicitly_final_paths)`` read off a completed payload.

    Three spellings, all on the payload the card already carries — no new field was invented:

    * ``final: true`` — the whole handoff is a final deliverable;
    * ``final_artifacts: [...]`` — these paths are final (rest of the set still gated);
    * an ``artifacts`` entry given as ``{"path": ..., "final": true}``.

    A final artifact is delivered regardless of its extension: a per-unit artifact the list does not
    name must not be dropped when the card itself calls it final.
    """
    payload = payload or {}
    whole = payload.get("final") is True or payload.get("is_final") is True
    marked: list[str] = []
    declared = payload.get("final_artifacts")
    if isinstance(declared, (list, tuple)):
        for item in declared:
            resolved = _artifact_entry_path(item)
            if resolved and resolved not in marked:
                marked.append(resolved)
    raw = payload.get("artifacts")
    if isinstance(raw, (list, tuple)):
        for entry in raw:
            if isinstance(entry, Mapping) and (entry.get("final") is True or entry.get("is_final") is True):
                resolved = _artifact_entry_path(entry)
                if resolved and resolved not in marked:
                    marked.append(resolved)
    return whole, tuple(marked)


def deliverable_artifacts(
    paths: Iterable[Any],
    extensions: Optional[Sequence[str]] = None,
    *,
    payload: Optional[Mapping[str, Any]] = None,
) -> tuple[list[str], list[str]]:
    """``(delivered, suppressed)`` artifact paths for one completed handoff.

    ``delivered`` = whitelisted extensions ∪ artifacts the card marks as final;
    ``suppressed`` = the rest, in input order. The caller journals ``suppressed`` with
    ``service:extension:<ext>`` — a file the owner does not get is never a silent loss.
    """
    raw = artifact_paths(paths)
    whole_final, marked = final_artifact_marks(payload)
    if whole_final:
        return raw, []
    allowed = {ext.lower() for ext in (extensions if extensions is not None else DEFAULT_ARTIFACT_EXTENSIONS)}
    marked_set = set(marked)
    delivered: list[str] = []
    suppressed: list[str] = []
    for path in raw:
        suffix = Path(path).suffix.lower()
        if suffix in allowed or path in marked_set:
            delivered.append(path)
        else:
            suppressed.append(path)
    return delivered, suppressed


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


def _is_terminal_assignee(task: Any, suppress_terminal_assignees: Sequence[str]) -> bool:
    """Whether a completed card belongs to a lane the owner names as terminal/analysis noise.

    Fail-open: an empty list suppresses nothing, so a subject-delivery card in the same
    profile is never silenced by accident (AC-6, owner decision 16.12).
    """
    if not suppress_terminal_assignees or task is None:
        return False
    assignee = str(getattr(task, "assignee", "") or "").strip().lower()
    return bool(assignee) and assignee in {a.strip().lower() for a in suppress_terminal_assignees}


#: A comment that carries a question mark (ASCII or fullwidth) asks the reader something and
#: is therefore a decision, not a service note.
_QUESTION_COMMENT_RE = re.compile(r"[?？]")

#: How much of a decision's question the delivery path must carry undamaged. The status ping
#: clips at 160 (a one-line status); a question the owner must ANSWER is not a status line —
#: the whole question travels (card t_778057f5: "блокировочный вопрос обрезается до 160 знаков").
DECISION_QUESTION_CLIP = 1200

#: Imperative decision-request markers for the commented lane (card t_d7fd3cb0): a worker
#: who needs an owner decision often writes an imperative WITHOUT any ``?`` ("подтвердите
#: выбор", "как поступим", "нужно ваше решение"), and the ``?``-only rule suppressed it as
#: ordinary service noise (146 ``service:commented`` rows in the 23.12 audit). Narrow by
#: design — do not widen this list and do not reuse the cron lane's prose markers
#: (``_CRON_QUESTION_MARKERS``): routine handoff notes that merely mention a choice must
#: not be reclassified as owner questions. The markers count ONLY on a card already
#: awaiting a human (``_DECISION_AWAITING_STATUSES``); elsewhere they only mark a candidate.
DECISION_REQUEST_MARKERS: tuple[str, ...] = (
    "подтвердите",
    "согласны ли",
    "как поступим",
    "нужно ваше решение",
    "выберите",
    "разрешите",
)

#: Card statuses that await a human decision. An imperative marker in a comment on a card
#: in one of these states IS the question the card is waiting for; on any other status the
#: same comment is at most a ``candidate:question`` (journalled, not delivered).
_DECISION_AWAITING_STATUSES = frozenset({"blocked", "triage", "review"})


def comment_has_decision_marker(payload: Mapping[str, Any] | None) -> bool:
    """Whether the comment text carries an imperative decision-request marker.

    Recognition-agnostic on purpose: the classifier calls this only when the full question
    rules did NOT fire, so the suppression journal records ``candidate:question`` instead
    of a generic ``service:commented`` — the audit can then spot a possible lost question.
    """
    p = payload if isinstance(payload, dict) else {}
    text = str(p.get("question") or p.get("preview") or p.get("body") or "").lower()
    return any(marker in text for marker in DECISION_REQUEST_MARKERS)


def comment_is_question(
    payload: Mapping[str, Any] | None, *, awaiting_decision: bool = False
) -> bool:
    """Whether a ``commented`` event payload asks the reader something.

    Three signals, in order of trust:

    * explicit — the payload carries a non-empty ``question`` field (the comment tool's own
      marker; trusted outright, no text heuristics needed);
    * a question mark (ASCII or fullwidth) anywhere in the text (card t_778057f5: a
      question written as a plain comment must not vanish into the suppression journal);
    * an imperative decision-request marker (``DECISION_REQUEST_MARKERS``) without any
      ``?`` — but ONLY when ``awaiting_decision`` says the card itself already waits for a
      human (blocked / triage / review). The status gate is what keeps ordinary comments
      on a running card from flooding the owner chat: a worker who needs an answer on a
      running card must block it (the KANBAN_GUIDANCE contract), and until they do the
      marker is journalled as ``candidate:question``, not delivered.

    Comments matching none of the three keep the old ``service:commented`` behaviour.
    """
    p = payload if isinstance(payload, dict) else {}
    q = p.get("question")
    if q is True or (isinstance(q, str) and q.strip()):
        return True
    text = str(p.get("preview") or p.get("body") or "")
    if _QUESTION_COMMENT_RE.search(text):
        return True
    if not awaiting_decision:
        return False
    lowered = text.lower()
    return any(marker in lowered for marker in DECISION_REQUEST_MARKERS)


def decision_question_text(payload: Mapping[str, Any] | None) -> str:
    """The full question text a decision event carries, read from ONE structured place.

    Priority: an explicit ``question`` field (the canonical name the author-duplicate lane
    already recognises) → the block ``reason`` → a comment's ``preview``/``body``. Capped at
    :data:`DECISION_QUESTION_CLIP`, never raises, ``""`` when the event carries no question.
    """
    p = payload if isinstance(payload, dict) else {}
    for key in ("question", "reason", "preview", "body"):
        value = str(p.get(key) or "").strip()
        if value:
            return " ".join(value.split())[:DECISION_QUESTION_CLIP]
    return ""


# health: allow CC -- AC-6 (owner decision 16.12) adds the named-lane terminal branch
def classify_kanban_event(
    *,
    kind: str,
    payload: Optional[Mapping[str, Any]] = None,
    task: Any = None,
    has_open_ancestor: bool = False,
    artifacts: Optional[Iterable[Any]] = None,
    extensions: Optional[Sequence[str]] = None,
    suppress_summary_only: bool = False,
    platform: str = "",
    suppress_terminal_assignees: Sequence[str] = (),
) -> tuple[Optional[str], str]:
    """``(category, reason)`` for one kanban event; category ∈ ``decision|final|failed|None``.

    ``suppress_summary_only`` is the explicit opt-out of a summary-only completion (a card
    that finished with text and no file); by default that text handoff IS the card's result
    on every platform of the policy — ``local`` and ``telegram`` alike (owner rule
    23.12.2026). The opt-out is uniform: no platform keeps it while another is exempt.

    ``platform`` is the delivery platform the event would reach (e.g. ``local`` for the
    desktop chat, ``telegram``); it scopes the policy and names the destination in journals.

    ``reason`` is the machine-readable why, written to the suppression journal for every
    event that returns ``None`` so nothing disappears silently.

    A ``commented`` event whose text asks a question is a ``decision`` (``commented:question``)
    — a question the setting chat must answer; a plain comment stays machine flow. The status
    of ``task`` gates the imperative-without-``?`` recognition (see :func:`comment_is_question`),
    and an unrecognised marker-bearing comment returns ``candidate:question`` as its
    suppression reason.
    """
    kind = (kind or "").strip()
    payload = payload or {}
    block_kind = _block_kind(payload)

    if kind == "blocked":
        if block_kind in _DECISION_BLOCK_KINDS:
            return "decision", f"blocked:{block_kind}"
        if not block_kind:
            # Untyped block (legacy generic ``kanban_block()``): nothing auto-continues it.
            # Only ``dependency`` is re-queued by the core (``_route_block`` in
            # hermes_cli/kanban_db.py sends it back to ``todo``); every other block —
            # including one with no kind at all — waits for a human. That is a decision.
            return "decision", "blocked:untyped"
        return None, f"service:blocked:{block_kind}"
    if kind == "claim_loop_detected":
        # Repeated start refusals for one cause (t_32a7df41): a terminal failure outcome —
        # the card never ran and will not run until the cause is fixed.
        return "failed", "failed:claim_loop_detected"
    if kind == "block_loop_detected":
        if block_kind == "needs_input":
            return "decision", "block_loop_detected:needs_input"
        return None, "service:block_loop_detected"
    if kind == "status":
        status = _payload_value(payload, "status").lower()
        if status == "blocked" and block_kind in _DECISION_BLOCK_KINDS:
            return "decision", f"status:blocked:{block_kind}"
        return None, f"service:status:{status or 'unknown'}"
    if kind == "gave_up":
        if payload.get("sticky") is True:
            # A sticky give-up is parked on purpose (``bounded_continue`` writes
            # ``sticky`` when it applied its own policy) and ``recompute_ready`` holds it
            # for an operator forever. ``spawn_auto_blocked`` lands here too. Nobody
            # resumes it automatically — the owner has to.
            return "decision", "gave_up:sticky_park"
        # Non-sticky: the breaker tripped and the card is blocked waiting for a human.
        # That is a terminal failure outcome, not service noise (card t_d854b5e4).
        return "failed", "failed:gave_up"
    if kind in {"crashed", "timed_out"}:
        # The attempt died; the dispatcher retries it, but the setting chat still has to
        # learn the run ended "не выполнено" and why (card t_d854b5e4: 17 suppressed rows).
        return "failed", f"failed:{kind}"
    if kind == "failure_escalated":
        # Measure 9.1 (t_57495f72): the hourly failure summary («выполнено X, сбой Y,
        # следующий шаг Z») is a failure outcome — it must reach the owner even under a
        # policy that suppresses diagnostics.
        return "failed", "failed:escalation"
    if kind == "completed":
        if has_open_ancestor:
            return None, "service:intermediate_card"
        if _is_terminal_assignee(task, suppress_terminal_assignees):
            # The owner's lane rule: terminal/artifact notifications of analytical and
            # operational analysis cards (postmortems, incident investigations, review
            # breakdowns) are machine flow for a class of cards the operator names.
            return None, "service:analysis_card"
        raw_artifacts = artifacts
        if raw_artifacts is None:
            # Accept the paths straight off the event payload: that is where the handoff
            # writes them, and a caller that has the payload must not also have to unwrap it.
            raw_artifacts = (payload or {}).get("artifacts") or ()
        entries = raw_artifacts if isinstance(raw_artifacts, (list, tuple)) else ()
        # The owner's whitelist is the gate: intermediate scripts/logs/JSON stay on the board.
        # An artifact the card marks final passes regardless of suffix, so a per-unit file the list
        # does not name is not lost when the card calls it final. Off-list files are counted and
        # named, never dropped silently: the ``offlist`` suppression reason carries their names.
        delivered, suppressed = deliverable_artifacts(entries, extensions, payload=payload)
        summary = _payload_value(payload, "summary")
        if not summary and task is not None:
            summary = str(getattr(task, "result", "") or "").strip()
        if delivered:
            reason = f"final:{len(delivered)}_artifact(s)"
            if suppressed:
                reason = f"{reason}:suppressed={len(suppressed)}"
            return "final", reason
        if summary and not suppress_summary_only:
            return "final", "final:summary"
        if suppressed:
            # Every declared artifact sits outside the whitelist (and the card marked none of
            # them final), so under file-only delivery this card's real output is being hidden.
            # This is a DIFFERENT event from a card that declared nothing — the reason must say
            # so, and it must name the dropped files, or a silenced report is indistinguishable
            # from an honest "there was no report". Names are the on-disk basenames, so the
            # operator sees exactly what the owner did not.
            names = ",".join(Path(p).name for p in suppressed)
            return None, f"{REASON_NO_ARTIFACT_COMPLETION}:offlist:{len(suppressed)}:{names}"
        if summary:
            # No artifacts were declared at all on the handoff — the card finished with text
            # and a summary. Owner rule 23.12.2026: «итоги работы — тот текст, который
            # пишется по итогам выполнения работы» — the text handoff IS the result on every
            # platform of the policy (local and telegram alike). The explicit operator opt-out
            # ``suppress_summary_only`` applies uniformly to all platforms: no per-platform
            # asymmetry, so enabling it on the desktop ``local`` no longer hides the whole
            # outcome while Telegram keeps it. Shipped default is false (new installs talk).
            return None, f"{REASON_NO_ARTIFACT_COMPLETION}:no_artifacts:summary_only"
        # HEAD's spelling stays untouched: the suppression journal is already written with it.
        return None, "service:empty_completed"
    if kind == "commented":
        # A comment that ASKS something is a question requiring a decision — it must reach the
        # setting chat like any other decision (card t_778057f5: a question written as a plain
        # comment used to vanish into the suppression journal as ``service:commented``).
        # An imperative decision request WITHOUT "?" counts while the card itself awaits a
        # human (t_d7fd3cb0); a marker-bearing comment the rules still do not recognise is
        # journalled ``candidate:question`` so the audit sees the possible loss, never a
        # silent ``service:commented``. Comments matching nothing keep the old suppression.
        status = str(getattr(task, "status", "") or "").strip().lower()
        if comment_is_question(payload, awaiting_decision=status in _DECISION_AWAITING_STATUSES):
            return "decision", "commented:question"
        if comment_has_decision_marker(payload):
            return None, "candidate:question"
        return None, "service:commented"
    if kind in {"review_requested", "changes_requested", "archived", "unblocked"}:
        return None, f"service:{kind}"
    return None, f"service:{kind or 'unknown'}"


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


def delivery_events_log_path() -> Path:
    """``<hermes-root>/logs/delivery-events.jsonl`` — the unified delivery journal.

    One file at the ROOT, not one per profile, on purpose: the audit question "did the owner
    get their result, question or file" is asked once for the whole fleet, and the per-profile
    split of the two legacy journals is exactly the manual three-way join this journal removes
    (card t_2912af8e). Every profile's notifier appends here and names itself in
    ``notifier_profile``; the legacy journals keep being written for their existing readers.
    """
    from hermes_constants import get_default_hermes_root

    return get_default_hermes_root() / "logs" / _DELIVERY_EVENTS_NAME


def _notifier_profile() -> str:
    """The profile whose scope is writing the row — read at call time, never at import."""
    from hermes_constants import get_hermes_home, profile_name_for_home

    try:
        return profile_name_for_home(get_hermes_home()) or "default"
    except Exception:  # health: allow BLE001 -- a naming problem must not lose the row
        return "unknown"


def unified_outcome(written_by: str, reason: str) -> str:
    """Map the writing function plus the reason to the unified ``outcome`` enum.

    A ``record_delivered`` row whose reason proves nothing arrived (``mission_terminal:fail``,
    the one fail spelling that travels through the delivery journal) is ``failed``, not
    ``delivered`` — the journal must not claim a delivery the sender already disowned.
    """
    if written_by == OUTCOME_DELIVERED and (reason == "fail" or reason.endswith(":fail")):
        return OUTCOME_FAILED
    return written_by


def _record_unified_event(
    *,
    outcome: str,
    task_id: str,
    event_kind: str,
    platform: str,
    chat_id: str,
    reason: str,
    detail: str = "",
    artifacts: Sequence[str] = (),
    now: Optional[float] = None,
) -> bool:
    """Append one row to the unified journal; never raises (logging problem, not delivery).

    Exactly one row per :func:`record_delivered`/``record_suppressed`` call: the callers
    already journal once per event (claims and dedup ledgers live upstream), so a retried
    delivery cannot duplicate a unified row any more than it duplicates a legacy one.
    """
    row: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time())),
        "task_id": task_id,
        "event_kind": event_kind,
        "category": reason.split(":", 1)[0],
        "platform": platform,
        "chat_id": chat_id,
        "notifier_profile": _notifier_profile(),
        "outcome": outcome,
        "reason": reason,
    }
    if detail:
        row["detail"] = detail
    if artifacts:
        row["artifacts"] = list(artifacts)
    try:
        target = delivery_events_log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except OSError as exc:
        logger.debug("kanban owner policy: cannot append unified delivery journal: %s", exc)
        return False


def record_delivered(
    *,
    task_id: str,
    event_kind: str,
    platform: str,
    chat_id: str,
    reason: str,
    path: Optional[Path] = None,
    now: Optional[float] = None,
    artifacts: Sequence[str] = (),
    outcome: str = "",
) -> bool:
    """Append one jsonl row to the DELIVERY journal; never raises.

    Same shape as :func:`record_suppressed` so one reader can scan both, and the same rule: a
    journal failure is a logging problem, never a delivery problem. ``artifacts`` is the
    optional list of file names this row concerns, kept for the observability digests.
    ``outcome`` is an optional free-text cause/outcome detail (e.g. why a delivery fell back or
    failed) kept for the observability digests; a reader greps by ``reason`` and never depends on
    ``outcome`` being present. Every call also lands one row in the unified journal
    (:func:`delivery_events_log_path`) with ``outcome=delivered`` (or ``failed`` for a fail
    reason); the return value still reports only the legacy journal write, the contract
    mission-terminal callers use as proof of delivery.
    """
    row: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time())),
        "task_id": task_id,
        "event_kind": event_kind,
        "platform": platform,
        "chat_id": chat_id,
        "reason": reason,
    }
    if outcome:
        row["outcome"] = outcome
    if artifacts:
        row["artifacts"] = list(artifacts)
    landed = False
    try:
        target = Path(path) if path is not None else delivery_log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        landed = True
    except OSError as exc:
        logger.debug("kanban owner policy: cannot append delivery journal: %s", exc)
    _record_unified_event(
        outcome=unified_outcome(OUTCOME_DELIVERED, reason),
        task_id=task_id, event_kind=event_kind, platform=platform, chat_id=chat_id,
        reason=reason, detail=outcome, artifacts=artifacts, now=now,
    )
    return landed


def record_suppressed(
    *,
    task_id: str,
    event_kind: str,
    platform: str,
    chat_id: str,
    reason: str,
    path: Optional[Path] = None,
    now: Optional[float] = None,
    artifacts: Sequence[str] = (),
) -> bool:
    """Append one jsonl row to the suppression journal; never raises.

    Returns whether the row landed — a journal failure is a logging problem and must
    not turn into a delivery problem. ``artifacts`` is the optional list of dropped file
    names this row concerns, kept for the observability digests; the ``reason`` above it
    already carries the names when the classifier dropped them (``offlist``), so a silenced
    report is never indistinguishable from "there was no report". Every call also lands one
    row in the unified journal (:func:`delivery_events_log_path`) with ``outcome=suppressed``;
    the return value still reports only the legacy journal write.
    """
    row: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time())),
        "task_id": task_id,
        "event_kind": event_kind,
        "platform": platform,
        "chat_id": chat_id,
        "reason": reason,
    }
    if artifacts:
        row["artifacts"] = list(artifacts)
    landed = False
    try:
        target = Path(path) if path is not None else suppression_log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        landed = True
    except OSError as exc:  # journal unavailable is a logging problem, not a delivery one
        logger.debug("kanban owner policy: cannot append suppression journal: %s", exc)
    _record_unified_event(
        outcome=OUTCOME_SUPPRESSED,
        task_id=task_id, event_kind=event_kind, platform=platform, chat_id=chat_id,
        reason=reason, artifacts=artifacts, now=now,
    )
    return landed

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

#: Phrases a monitor writes when it found something a HUMAN must act on. Matched before the
#: digest heuristics: a duty report that asks a question or announces a decision is not a digest
#: just because it also says ``changed: false``.
_CRON_QUESTION_MARKERS = (
    "нужно решение",
    "требуется решение",
    "нужен ответ",
    "нужна помощь",
    "нужно подтверждение",
    "подтверди",
    "решите",
    "решение за вами",
    "не решается без",
    "без вас",
    "needs_input",
    "needs input",
    "blocked",
    "заблокирован",
    "manual_review",
    "прошу выбрать",
    "какой вариант",
)

#: A ``hard`` list that is NOT empty is a real failure, whatever else the report says.
_CRON_HARD_FAILURE_RE = re.compile(r"""hard["']?\s*[:=]\s*\[\s*[^\]\s]""", re.IGNORECASE)

#: A report ending in a question is asking the reader something.
_CRON_TRAILING_QUESTION_RE = re.compile(r"\?\s*$", re.MULTILINE)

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

    # (a2) A non-empty ``hard`` list is a real failure: the monitor found something broken.
    # Checked before every digest/no-action marker, because the same report may also print
    # ``soft: []`` and look routine in every other line.
    if _CRON_HARD_FAILURE_RE.search(body):
        return CLASS_NEEDS_ATTENTION, "cron:hard_failure"

    # (a3) A question or a pending decision is attention even in a monitor's digest.
    if _text_has_any(body, _CRON_QUESTION_MARKERS) or _CRON_TRAILING_QUESTION_RE.search(body):
        return CLASS_NEEDS_ATTENTION, "cron:question"

    # (b) Dedupe BEFORE the artifact class: a byte-identical report that already went out is a
    # duplicate even when it names a file — the same file, delivered twice, is exactly the noise
    # this rule removes. Real alarms (a) still repeat: they were matched above, before this gate.
    if digest_key and already_delivered:
        return None, f"{REASON_DUPLICATE}:{digest_key}"

    # (c) A deliverable handed over by the report itself.
    if _report_names_artifact(body):
        return CLASS_FINAL_ARTIFACT, "cron:artifact"

    # (d) Everything else that is a digest, or admits it changed nothing, is routine.
    if is_digest or _text_has_any(body, _CRON_NOACTION_MARKERS):
        return None, REASON_ROUTINE_DIGEST

    # (e) A short, substantive report with no artifact and no alert is still the
    # "here is what I looked at" class the owner removed — suppress and name it.
    return None, f"{REASON_ROUTINE_DIGEST}:report_without_artifact"


# --- assistant session-reply classification (AC-5) -----------------------------------

#: Machine-reason tag for a card-creation bookkeeping wrapper the owner asked to silence.
REASON_CARD_CREATION_WRAPPER = "session_reply:card_creation_wrapper"

#: Verbs and nouns that mark an assistant reply as the *bookkeeping wrapper of posting a card*:
#: it announces the kanban_create / kanban_link step the model just performed. These are the
#: exact phrases the owner named (16.12) as managerial noise. Matched case-insensitively as
#: substrings, so the list is short and every entry is a real phrase, never a lone word that
#: could appear in substantive prose.
_CARD_CREATION_WRAPPER_MARKERS = (
    "body now pass",
    "creating the card via kanban_create",
    "card t_",  # "Card t_b3fed3b1 created (ready, …)"
    " card created (ready",
    "created (ready,",
    "now link it as the",
    "enforces the same form gate",
    "form gate",
    "sanity passed",
    "and notify that card",
)


def classify_session_reply(text: str) -> tuple[Optional[str], str]:
    """``(class, reason)`` for one *assistant* reply on its way to a covered chat.

    The owner's Telegram channel is not only fed card events and cron reports — it is the live
    chat where a worker narrates its own steps. A reply that is PURE card-creation bookkeeping
    ("Body now PASS… creating the card via kanban_create…", "Card t_… created (ready, …). Now
    link it …") is managerial noise the owner asked to keep out of the chat (AC-5, 16.12): it
    returns ``None`` and the caller journals it as suppressed.

    **Fail-open by construction:** the classifier returns the delivered class (``CLASS_SESSION_REPLY``
    = keep current behaviour) unless the message (a) is short, (b) names a card-creation/link
    phrase, and (c) carries no deliverable and no decision/question content. Any substantive reply,
    any question, any artifact path, or a long report passes through untouched. An empty message
    is never suppressed by this rule (it is handled elsewhere) — it just gets the delivered class so
    this function alone can never blank a chat.
    """
    body = (text or "").strip()
    if not body:
        return CLASS_SESSION_REPLY, "session_reply:empty"
    if len(body) > 600:
        # A long reply is a real deliverable/answer, not a one-line wrapper.
        return CLASS_SESSION_REPLY, "session_reply:long"
    # (a) A decision/question is never wrapper noise.
    if _text_has_any(body, _CRON_QUESTION_MARKERS) or _CRON_TRAILING_QUESTION_RE.search(body):
        return CLASS_SESSION_REPLY, "session_reply:question"
    if _CRON_HARD_FAILURE_RE.search(body) or _report_names_artifact(body):
        return CLASS_SESSION_REPLY, "session_reply:attention"
    low = body.lower()
    if not any(m in low for m in _CARD_CREATION_WRAPPER_MARKERS):
        return CLASS_SESSION_REPLY, "session_reply:ordinary"
    return None, REASON_CARD_CREATION_WRAPPER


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




# --- one seam for both producers ------------------------------------------------------

def classify_message(
    *,
    source: str,
    kind: str = "",
    payload: Optional[Mapping[str, Any]] = None,
    task: Any = None,
    has_open_ancestor: bool = False,
    artifacts: Optional[Iterable[Any]] = None,
    extensions: Optional[Sequence[str]] = None,
    text: str = "",
    is_digest: bool = False,
    digest_key: Optional[str] = None,
    already_delivered: Optional[bool] = None,
) -> tuple[Optional[str], str]:
    """``(class, reason)`` for one message on its way to a chat — cron or kanban.

    ``source="cron"`` classifies a finished job's report; any other source is a card event
    and delegates to :func:`classify_kanban_event`, so the two lanes cannot drift apart.
    """
    if (source or "").strip().lower() == "cron":
        return _classify_cron_message(
            text=text, is_digest=is_digest, digest_key=digest_key,
            already_delivered=already_delivered,
        )
    return classify_kanban_event(
        kind=kind, payload=payload, task=task, has_open_ancestor=has_open_ancestor,
        artifacts=artifacts, extensions=extensions,
    )

# --- per-recipient scoping ------------------------------------------------------------

def foreign_recipient(
    *,
    origin_platform: str,
    origin_chat_id: str,
    target_platform: str,
    target_chat_id: str,
) -> bool:
    """True when ``target`` is a DIFFERENT conversation of the same messaging platform.

    The rule is narrow on purpose. A card created from a desktop/CLI session has no
    messaging origin at all, and its subscriber chat is the person who asked for the work —
    suppressing there would hide exactly the artifacts rule 2 protects. A different platform
    is likewise legitimate (a desktop session's card delivered to the owner's Telegram). Only
    "same platform, another chat" is a leak: that is one user's session traffic landing in
    somebody else's chat.

    Note this is *chat* scope, not "is this the owner": the policy has no owner concept, so
    every Telegram user is judged by the same rule.
    """
    op = (origin_platform or "").strip().lower()
    tp = (target_platform or "").strip().lower()
    if not op or not tp or op != tp:
        return False
    return str(origin_chat_id or "").strip() != str(target_chat_id or "").strip()


# --- digest ledger: one digest cannot go out twice ------------------------------------

def _read_digest_ledger(path: Optional[Path] = None) -> dict:
    target = Path(path) if path is not None else digest_ledger_path()
    try:
        with target.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def digest_was_delivered(digest_key: str, *, path: Optional[Path] = None) -> bool:
    """Whether this exact report content was already sent to a chat."""
    return bool(digest_key) and digest_key in _read_digest_ledger(path)


def mark_digest_delivered(digest_key: str, *, path: Optional[Path] = None, now: Optional[float] = None,
                          keep: int = 500) -> bool:
    """Record ``digest_key`` after a successful send; never raises.

    Bounded on purpose: the ledger keeps the newest ``keep`` keys so it cannot grow without
    limit on a chatty job. Dedupe only needs to span a reboot or two, not a quarter.
    """
    if not digest_key:
        return False
    target = Path(path) if path is not None else digest_ledger_path()
    ledger = _read_digest_ledger(target)
    ledger[digest_key] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time()))
    if len(ledger) > keep:
        ordered = sorted(ledger.items(), key=lambda kv: kv[1])
        ledger = dict(ordered[-keep:])
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(ledger, fh, ensure_ascii=False)
        tmp.replace(target)
        return True
    except OSError as exc:
        logger.debug("kanban owner policy: cannot write digest ledger: %s", exc)
        return False


# --- observability: what was suppressed, by reason ------------------------------------

def summarize_suppressed(*, hours: int = 24, path: Optional[Path] = None,
                        now: Optional[float] = None) -> dict:
    """Counts of suppressed messages in the last ``hours``, grouped by reason class + chat.

    This is the "is the filter eating real messages?" answer the task asks for: one call,
    one table, no log archaeology. ``by_reason`` keys are the reason prefix before the first
    ``:`` (``routine_digest``, ``no_artifact_completion``, ``duplicate``, ``foreign_user``,
    ``service``); ``by_chat`` shows who stopped being spammed.
    """
    target = Path(path) if path is not None else suppression_log_path()
    cutoff = (now if now is not None else time.time()) - hours * 3600
    by_reason: dict[str, int] = {}
    by_chat: dict[str, int] = {}
    total = 0
    try:
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                ts = row.get("ts") or ""
                try:
                    stamp = time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
                except ValueError:
                    continue
                if stamp < cutoff:
                    continue
                reason = str(row.get("reason") or "unknown").split(":", 1)[0]
                by_reason[reason] = by_reason.get(reason, 0) + 1
                chat = f"{row.get('platform', '?')}:{row.get('chat_id', '?')}"
                by_chat[chat] = by_chat.get(chat, 0) + 1
                total += 1
    except OSError:
        return {"window_hours": hours, "total": 0, "by_reason": {}, "by_chat": {},
                "journal": str(target), "note": "journal not found or unreadable"}
    return {"window_hours": hours, "total": total, "by_reason": by_reason,
            "by_chat": by_chat, "journal": str(target)}


def suppression_digest(*, hours: float = 24, path: Optional[Path] = None,
                      now: Optional[float] = None) -> dict:
    """Per-card look at suppressed deliveries in the last ``hours`` for the owner digest.

    Unlike :func:`summarize_suppressed` (counts by reason/chat), this keeps the per-card
    rows that a daily digest needs: what the owner did NOT get. ``rows`` is the in-window
    journal entries with their ``ts``, ``task_id``, ``event_kind``, ``platform`` and
    ``artifacts`` (the dropped file names, when the row recorded them). ``extensions`` is
    the union of dropped-file suffixes over the window. A caller runs this once a day and
    stays quiet when ``count`` is 0 — silence is the good outcome, this is the negative
    feedback loop that turns "the owner never asked" into a reportable number.
    """
    target = Path(path) if path is not None else suppression_log_path()
    cutoff = (now if now is not None else time.time()) - hours * 3600
    rows: list[dict[str, Any]] = []
    count = 0
    try:
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                ts = row.get("ts") or ""
                try:
                    stamp = time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
                except ValueError:
                    continue
                if stamp < cutoff:
                    continue
                arts = list(row.get("artifacts") or ())
                if not arts:
                    arts = _reason_artifact_names(str(row.get("reason") or ""))
                rows.append({
                    "ts": ts,
                    "task_id": str(row.get("task_id") or ""),
                    "event_kind": str(row.get("event_kind") or ""),
                    "platform": str(row.get("platform") or ""),
                    "reason": str(row.get("reason") or ""),
                    "artifacts": arts,
                })
                count += 1
    except OSError:
        return {"window_hours": hours, "count": 0, "rows": [], "extensions": [],
                "journal": str(target), "note": "journal not found or unreadable"}
    ext_set: set[str] = set()
    for row in rows:
        ext_set.update(_row_extensions(row))
    return {"window_hours": hours, "count": count, "rows": rows,
            "extensions": sorted(ext_set), "journal": str(target)}


def _row_extensions(row: Mapping[str, Any]) -> list[str]:
    """Suffixes of a suppression row's dropped artifacts (from its ``artifacts`` list)."""
    out: list[str] = []
    for name in row.get("artifacts") or ():
        ext = Path(str(name)).suffix.lower()
        if ext:
            out.append(ext)
    return out


def _reason_artifact_names(reason: str) -> list[str]:
    """Basenames embedded in an ``offlist`` suppression reason, as a digest fallback.

    The classifier writes ``no_artifact_completion:offlist:<N>:<basenames>``, so a row that for
    any reason lacks the structured ``artifacts`` field can still name what the owner did not get.
    Returns the names as-is (might be empty when the reason is not an ``offlist`` one).
    """
    marker = "no_artifact_completion:offlist:"
    idx = reason.find(marker)
    if idx < 0:
        return []
    names = reason[idx + len(marker):]
    # strip ``<N>:`` count prefix if present
    first_colon = names.find(":")
    if first_colon >= 0 and names[:first_colon].isdigit():
        names = names[first_colon + 1:]
    return [n for n in names.split(",") if n]


def format_suppression_digest(data: Mapping[str, Any]) -> str:
    """Human line for the owner digest from :func:`suppression_digest`.

    Empty result -> empty string, so the caller can skip the send entirely (a quiet day is
    the point). Otherwise one line per suppressed card naming its platform, id and dropped
    files, with a count and the dropped-extension union up front.
    """
    count = int(data.get("count") or 0)
    if count == 0:
        return ""
    lines = [f"За сутки подавлено доставок владельцу: {count}"]
    exts = [str(e) for e in (data.get("extensions") or ())]
    if exts:
        lines.append("расширения отброшенных файлов: " + ", ".join(exts))
    for row in (data.get("rows") or []):
        arts = ", ".join(str(a) for a in (row.get("artifacts") or ()))
        lines.append(f"- {row.get('platform') or '?'} {row.get('task_id') or '?'}"
                     f" ({row.get('event_kind') or '?'})" + (f": {arts}" if arts else ""))
    return "\n".join(lines)


def _main(argv: Optional[Sequence[str]] = None) -> int:
    """``python -m gateway.owner_delivery_policy suppressed|suppressed-digest [--hours N]``."""
    import argparse
    parser = argparse.ArgumentParser(prog="gateway.owner_delivery_policy")
    sub = parser.add_subparsers(dest="cmd")
    p_sup = sub.add_parser("suppressed", help="what the policy suppressed in the recent window")
    p_sup.add_argument("--hours", type=int, default=24)
    p_dig = sub.add_parser("suppressed-digest", help="daily digest text of suppressed deliveries")
    p_dig.add_argument("--hours", type=int, default=24)
    p_cls = sub.add_parser("classify", help="classify one synthetic cron report (debug)")
    p_cls.add_argument("text")
    p_cls.add_argument("--digest", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "suppressed":
        print(json.dumps(summarize_suppressed(hours=args.hours), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "suppressed-digest":
        data = suppression_digest(hours=args.hours)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        print("--- digest text ---")
        print(format_suppression_digest(data))
        return 0
    if args.cmd == "classify":
        print(json.dumps(classify_message(source="cron", text=args.text, is_digest=args.digest),
                         ensure_ascii=False))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(_main())
