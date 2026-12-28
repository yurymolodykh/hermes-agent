"""Card-status stamp for files that leave to the owner.

A file attached to the owner's Telegram must say whether it is an *independently
accepted result* or a *working version a review still has to look at* — on the card
state, never on the closure event. The old caption ``Итоговый артефакт карточки …``
was stamped on every closure and so lied (closure by the implementer is not
independent acceptance).

This module owns the ONE stamp function and the reason line. It is read-only on the
board (never a schema/backfill writer, never a write lock). Every delivery path
(owner mirror, artifact watcher, mission terminal) composes the same stamp so the
wording is identical everywhere.

The stamp has exactly four states, verbatim (they are for the owner, not for us):

* ``ИТОГ · ПРОВЕРЕНО`` — card closed AND a positive independent verdict;
* ``ИТОГ · БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ`` — card closed, no verdict;
* ``РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО`` — card not closed, or verdict negative/ambiguous;
* ``СТАТУС НЕ ОПРЕДЕЛЁН`` — the card state could not be read.

The second line says why: closure time, who closed, the verdict link (comment id or the
``VERDICT-*`` attachment name); a working version says its state in words.

Source of truth for the verdict, read never guessed, in this order: (1) structured
fields of the latest run's ``task_runs.metadata`` (``verdict``, ``review_verdict``,
``review_outcome``, ``verdict_status``); (2) a ``VERDICT-*`` attachment;
(3) ``classify_review_verdict()`` for textual verdicts.

The hard rule dominates everything: an absent proof of verification is NEVER
``ПРОВЕРЕНО``. An unrecognised verdict is ``ИТОГ · БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ``; an
unreadable card is ``СТАТУС НЕ ОПРЕДЕЛЁН``. A false "проверено" is a heavier failure
than a missed one.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The four states, verbatim — these exact strings are what the owner reads.
STAMP_CHECKED = "ИТОГ · ПРОВЕРЕНО"
STAMP_NO_VERDICT = "ИТОГ · БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ"
STAMP_WORKING = "РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО"
STAMP_UNKNOWN = "СТАТУС НЕ ОПРЕДЕЛЁН"

#: Card statuses that mean "closed" for the stamp.
_CLOSED_STATUSES = frozenset({"done", "archived"})

#: State words for a working version ("РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО").
_STATE_WORDS = {
    "blocked": "заблокировано",
    "review": "на проверке",
    "running": "в работе",
    "ready": "в работе",
    "todo": "в работе",
    "scheduled": "в работе",
    "done": "закрыто без независимой приёмки",
    "archived": "закрыто без независимой приёмки",
}

# Structured-verdict keyword sets. Matched on lowercased text; a refusal phrasing
# first, then an approval — the same shape as ``classify_review_verdict``.
_NEG = (
    "revision_required", "revise", "rejected", "not_accepted", "not accepted",
    "changes_requested", "need changes", "fail", "не принято", "не принят",
    "не засчитано", "на доработку", "отклонено", "не пройдено", "не проверено",
    "needs_source", "not_ready", "not ready", "not proven", "blocked_as_expected",
    "do_not_rollout", "declined", "returned", "refused", "rejected",
)
_NEG_NEGATIONS = (
    "не принято", "не принят", "не засчитано", "не готово", "не проверено",
    "не пройдено", "не подтверждено",
)
_POS = (
    "approved", "approve", "accepted", "accept", "pass", "проверено",
    "принято", "засчитано", "ок", "зачтено", "approved_with_limitations",
    "release_allowed", "released", "deployed", "publish", "done", "implemented",
    "fixed", "persistence_works", "accepted_with_one_defect", "confirmed",
)

# Verdict-level outcomes.
_POSITIVE = "positive"
_NEGATIVE = "negative"
_AMBIGUOUS = "ambiguous"
_UNRECOGNIZED = "unrecognized"
_NONE = "none"

# Word-boundary patterns for every positive token. ``\b`` is Unicode-aware, so it
# also fences Cyrillic tokens ("заблокировано" no longer matches "ок"). Underscored
# multiword tokens (approved_with_limitations) are matched whole.
_POS_BOUNDARY_PATTERNS = tuple(
    re.compile(rf"\b{re.escape(p)}\b", re.IGNORECASE) for p in _POS
)
# "un"-prefixed forms of positive tokens (unapproved, unreleased, ...). There is no
# word boundary between "un" and the token, so these need a dedicated pattern. They
# are always a rejection — never counted as positive.
_POS_UN_PATTERNS = tuple(
    re.compile(rf"un{re.escape(p)}\b", re.IGNORECASE)
    for p in _POS
    if p and p[0].isascii()
)

# Negation prefixes that immediately precede a positive token and flip it to a
# non-acceptance. Matched as a suffix of the text just before the token.
_NEG_PREFIX_ENDINGS = (
    # Russian
    "не ", "недостаточно ", "неудачно ", "частично ", "почти ", "едва ",
    "недо-", "без ", "небез-",
    # English / transliterated
    "not ", "no ", "never ", "without ", "non ", "un", "partially ", "mostly ",
    "barely ",
)


def _scan_positive(low: str) -> tuple[bool, bool]:
    """Scan ``low`` for positive tokens -> ``(unnegated, any_match)``.

    ``unnegated`` is True when a positive token appears WITHOUT a negation prefix
    immediately before it (the only case that may be a real acceptance). ``any_match``
    is True when at least one positive token appears in any form (so a string that is
    all-negated, e.g. "not approved", is detected as present-but-not-accepted rather
    than silently "unrecognized"). Conservative: a token that appears only negated
    never sets ``unnegated``.
    """
    unnegated = False
    any_match = False
    for pat in _POS_BOUNDARY_PATTERNS:
        for m in pat.finditer(low):
            any_match = True
            if not _is_negated(low, m.start()):
                unnegated = True
    for pat in _POS_UN_PATTERNS:
        if pat.search(low):
            any_match = True
    return unnegated, any_match


def _is_negated(low: str, start: int) -> bool:
    """True when the token at ``start`` is immediately preceded by a negation prefix."""
    before = low[:start]
    return any(before.endswith(np) for np in _NEG_PREFIX_ENDINGS)


def _classify_structured(value: Optional[str]) -> str:
    """Classify a structured verdict value -> positive/negative/ambiguous/unrecognized.

    Conservative by design: only a recognised approval yields ``positive``; anything
    else is never ``positive``. A positive token is recognised ONLY on a word boundary
    and ONLY when it is not negated ("не ок", "not approved", "unapproved",
    "заблокировано", "частично ок" are never ``positive``).
    """
    low = (value or "").lower()
    if not low:
        return _UNRECOGNIZED
    # A refusal term expresses a non-acceptance: never positive. A coexisting positive
    # word makes it ambiguous rather than a flat negative.
    if any(n in low for n in _NEG):
        _, any_match = _scan_positive(low)
        return _AMBIGUOUS if any_match else _NEGATIVE
    unnegated, any_match = _scan_positive(low)
    if unnegated:
        return _POSITIVE
    if any_match:
        # Only negated/qualified positives present ("not approved", "частично ок") —
        # not an acceptance.
        return _AMBIGUOUS
    return _UNRECOGNIZED


def classify_stamp_verdict(text: Optional[str]) -> str:
    """Classify a *textual* verdict through the board's own classifier into the stamp levels.

    Returns ``positive`` | ``negative`` | ``ambiguous`` | ``none``. Empty/``None`` is
    ``none`` (no proof of verification — NEVER ``positive``).
    """
    if not text or not str(text).strip():
        return _NONE
    from hermes_cli.kanban_db import classify_review_verdict
    cls = classify_review_verdict(str(text))
    if cls == "negative":
        return _NEGATIVE
    if cls == "ambiguous":
        return _AMBIGUOUS
    return _POSITIVE


def _latest_run(conn: sqlite3.Connection, task_id: str) -> Optional[sqlite3.Row]:
    try:
        return conn.execute(
            "SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
    except sqlite3.Error:  # health: allow BLE001 -- a board without task_runs has no structured verdict
        return None


def _structured_verdict(conn: sqlite3.Connection, task_id: str) -> Optional[str]:
    """The first present of ``verdict``/``review_verdict``/``review_outcome``/``verdict_status``
    on the latest run. ``verdict_status`` is the key acceptance cards write (with a
    ``verdict_file`` path next to it); it is classified by the same ``_classify_structured``."""
    run = _latest_run(conn, task_id)
    if run is None:
        return None
    try:
        md = json.loads(run["metadata"]) if isinstance(run["metadata"], str) else (run["metadata"] or {})
    except (ValueError, TypeError):
        md = {}
    if not isinstance(md, dict):
        md = {}
    for key in ("verdict", "review_verdict", "review_outcome", "verdict_status"):
        val = md.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _verdict_attachment(conn: sqlite3.Connection, task_id: str) -> Optional[sqlite3.Row]:
    """The ``VERDICT-*`` attachment (by filename), or ``None``."""
    try:
        rows = conn.execute(
            "SELECT filename, stored_path FROM task_attachments WHERE task_id = ?", (task_id,),
        ).fetchall()
    except sqlite3.Error:  # health: allow BLE001 -- a board without task_attachments has no verdict file
        return None
    for row in rows:
        name = str(row["filename"] or "")
        if name.upper().startswith("VERDICT") or "вердикт" in name.lower():
            return row
    return None


def _verdict_of(conn: sqlite3.Connection, task_id: str) -> tuple[str, dict]:
    """Resolve the card's verdict over the source-of-truth order.

    Returns ``(level, info)`` where ``level`` is one of ``positive | negative |
    ambiguous | unrecognized | none`` and ``info`` carries ``source`` and the evidence
    (used for the reason line).
    """
    structured = _structured_verdict(conn, task_id)
    if structured is not None:
        level = _classify_structured(structured)
        return level, {"source": "структурированный вердикт", "value": structured}
    attach = _verdict_attachment(conn, task_id)
    if attach is not None:
        name = str(attach["filename"] or "")
        text = ""
        path = attach["stored_path"] or ""
        if path:
            try:
                text = Path(path).read_text(encoding="utf-8", errors="replace")
            except Exception:  # health: allow BLE001 -- unreadable attachment degrades, never raises
                text = ""
        if text and text.strip():
            level = classify_stamp_verdict(text)
        else:
            # The filename only proves a verdict file EXISTS, not that it is positive. An
            # unreadable/empty VERDICT-* file is no proof of verification — never ПРОВЕРЕНО.
            level = _NONE
        return level, {"source": f"вложение {name}", "value": name}
    return _NONE, {"source": "", "value": ""}


def _has_positive_successor(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when a closed child card (``task_links``) carries a positive verdict.

    A returned card whose defect was fixed and re-accepted by a child acceptance card is
    no longer an open rejection for the mission summary — the child's positive verdict
    supersedes it. Read-only and conservative: a board without ``task_links``, a missing
    or still-open child, or an unreadable verdict never clears the rejection.
    """
    if not task_id:
        return False
    try:
        rows = conn.execute(
            "SELECT child_id FROM task_links WHERE parent_id = ?", (task_id,),
        ).fetchall()
    except sqlite3.Error:  # health: allow BLE001 -- a board without task_links has no successors
        return False
    for row in rows:
        child = str(row["child_id"] or "")
        if not child:
            continue
        try:
            st = conn.execute("SELECT status FROM tasks WHERE id = ?", (child,)).fetchone()
        except sqlite3.Error:  # health: allow BLE001 -- an unreadable child keeps the rejection
            continue
        if st is None or str(st["status"] or "").lower() not in _CLOSED_STATUSES:
            continue
        level, _ = _verdict_of(conn, child)
        if level == _POSITIVE:
            return True
    return False


def _done_run(conn: sqlite3.Connection, task_id: str) -> Optional[sqlite3.Row]:
    """The run that closed the card (status ``done``), else the latest run — the closer."""
    try:
        row = conn.execute(
            "SELECT id, profile, ended_at FROM task_runs "
            "WHERE task_id = ? ORDER BY (status = 'done') DESC, id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
    except sqlite3.Error:  # health: allow BLE001 -- a board without task_runs has no closer record
        return None
    return row


def _fmt_ts(epoch: Optional[object]) -> str:
    if not epoch:
        return ""
    try:
        if isinstance(epoch, (int, float)):
            from datetime import datetime as _dt
            dt = _dt.fromtimestamp(int(epoch))
        else:
            from datetime import datetime as _dt
            txt = str(epoch).strip()
            for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
                try:
                    dt = _dt.strptime(txt, fmt)
                    break
                except ValueError:
                    continue
            else:
                return str(epoch)
        from hermes_time import safe_strftime
        return safe_strftime(dt, "%d.%m %H:%M")
    except Exception:  # health: allow BLE001 -- a bad timestamp never breaks the stamp
        return str(epoch)


def card_status(conn: sqlite3.Connection, task_id: str) -> dict:
    """Compute the stamp state and reason for one card, from an open read-only connection.

    Returns ``{"state": <one of STAMP_*>, "closed": bool, "verdict_level": ...,
    "verdict_link": str, "closed_at": int|None, "closer": str, "reason": str}``.
    Never raises; on any read failure it returns ``СТАТУС НЕ ОПРЕДЕЛЁН``.
    """
    row = conn.execute("SELECT status, completed_at FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return {"state": STAMP_UNKNOWN, "closed": False, "verdict_level": _NONE,
                "verdict_link": "", "closed_at": None, "closer": "",
                "reason": "карточка не прочитана"}
    status = str(row["status"] or "").lower()
    closed = status in _CLOSED_STATUSES
    closed_at = row["completed_at"]
    level, info = _verdict_of(conn, task_id)
    closer = ""
    if closed:
        done = _done_run(conn, task_id)
        if done is not None:
            closer = str(done["profile"] or "") if hasattr(done, "keys") else str(done[1] or "")
    if status == "blocked":
        state = STAMP_WORKING
        reason = "заблокировано"
    elif level in (_NEGATIVE, _AMBIGUOUS):
        state = STAMP_WORKING
        reason = "вердикт отрицательный" if level == _NEGATIVE else "вердикт неоднозначный"
        if closed:
            reason += f" — закрыто {_fmt_ts(closed_at)}"
            if closer:
                reason += f", закрыл {closer}"
    elif closed and level == _POSITIVE:
        state = STAMP_CHECKED
        reason = f"закрыто {_fmt_ts(closed_at)}"
        if closer:
            reason += f", закрыл {closer}"
        link = _verdict_link(conn, task_id, level, info)
        if link:
            reason += f"; {link}"
    elif closed:
        state = STAMP_NO_VERDICT
        reason = f"закрыто {_fmt_ts(closed_at)} без независимой приёмки"
        if closer:
            reason += f", закрыл {closer}"
    else:
        state = STAMP_WORKING
        reason = _STATE_WORDS.get(status) or "в работе"
    return {"state": state, "closed": closed, "verdict_level": level,
            "verdict_link": _verdict_link(conn, task_id, level, info),
            "closed_at": closed_at, "closer": closer, "reason": reason}


def _verdict_link(conn: sqlite3.Connection, task_id: str, level: str, info: dict) -> str:
    value = info.get("value") or ""
    source = info.get("source") or ""
    if not value:
        return ""
    # Prefer the identifiable link: the VERDICT-* attachment name or the verdict value.
    if source.startswith("вложение"):
        return source
    if len(value) <= 40:
        return f"вердикт «{value}»"
    return "вердикт зафиксирован"


def stamp_text(task_id: str, *, conn: Optional[sqlite3.Connection] = None,
              title: str = "", board: Optional[str] = None) -> str:
    """The two-line text caption for an owner-bound file. Never raises.

    ``conn`` — an open board connection (reused inside a delivery tick). When ``None``,
    one is opened read-only from ``board`` (:func:`hermes_cli.kanban_db.kanban_db_path`)
    and closed here. An unreadable/unopenable board is ``СТАТУС НЕ ОПРЕДЕЛЁН`` — never
    a raise and never a guessed verdict. The first line names the card: the stamp state
    plus the card id and (when given) the title.
    """
    owns = conn is None
    if conn is None:
        try:
            from hermes_cli import kanban_db
            path = Path(str(kanban_db.kanban_db_path(board=board)))
            conn = sqlite3.connect(str(path.resolve().as_uri()) + "?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
        except Exception as exc:  # health: allow BLE001 -- an unreadable board is STAMP_UNKNOWN
            logger.warning("kanban stamp: cannot open board for %s: %s", task_id, exc)
            return _line(STAMP_UNKNOWN, "состояние карточки не прочитано", title)
    try:
        status = card_status(conn, task_id)
        return _line(status["state"], status["reason"], title, task_id)
    except Exception as exc:  # health: allow BLE001 -- a failed read is STAMP_UNKNOWN
        logger.warning("kanban stamp: cannot read card %s: %s", task_id, exc)
        return _line(STAMP_UNKNOWN, "состояние карточки не прочитано", title, task_id)
    finally:
        if owns:
            try:
                conn.close()
            except Exception:  # health: allow BLE001 -- close failure is not a stamp failure
                pass


def mission_first_line(conn: sqlite3.Connection, cards: list, *, task_id: str = "") -> str:
    """First line of a mission's terminal end summary + the same stamp.

    ``cards`` is ``collect_mission()['cards']`` — each has ``id`` and ``status``. Counts the
    closed cards (``done``/``archived``) and how many carry a positive independent verdict,
    then renders the two-line stamp: the header is the mission's stamp state plus ``с приёмкой
    N из M`` and the card reference, the second line says why. Conservative exactly like a
    single card: a closed card without a positive verdict is never counted toward ``N``.

    ``state`` for the mission: any closed card with a negative/ambiguous verdict makes it
    ``РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО`` — unless that verdict is superseded by a closed child
    acceptance card with a positive verdict (the defect was fixed and re-accepted, so the
    rejection no longer holds); only a closed mission whose *every* closed card is
    positive is ``ИТОГ · ПРОВЕРЕНО``; a closed mission with zero verified closures is
    ``ИТОГ · БЕЗ НЕЗАВИСИМОЙ ПРИЁМКИ``; nothing closed is ``РАБОЧАЯ ВЕРСИЯ · НЕ ПРИНЯТО``.

    A closed card without its own verdict counts as accepted when a closed child card
    (``task_links``) carries a positive verdict — the child acceptance card IS the proof
    of acceptance for its parent (the wave's closing card accepts every parent card).
    The hard rule is unchanged: no positive verdict anywhere — neither the card's own nor
    a closed child's — is never counted as accepted.
    """
    closed = [c for c in cards if str(c.get("status") or "").lower() in _CLOSED_STATUSES]
    checked = 0
    has_reject = False
    for c in closed:
        cid = str(c.get("id") or "")
        level, _ = _verdict_of(conn, cid)
        if level == _POSITIVE:
            checked += 1
        elif level in (_NEGATIVE, _AMBIGUOUS):
            if not _has_positive_successor(conn, cid):
                has_reject = True
        elif _has_positive_successor(conn, cid):
            # Своего вердикта нет — но закрытая дочерняя карточка-приёмка с
            # положительным вердиктом и есть доказательство приёмки этой карточки.
            checked += 1
    if has_reject:
        state = STAMP_WORKING
        reason = "есть отрицательный/неоднозначный вердикт" + (f" · закрытых карточек {len(closed)}" if closed else "")
    elif closed and checked == len(closed):
        state = STAMP_CHECKED
        reason = f"закрытых карточек {len(closed)} — с приёмкой {checked}"
    elif closed:
        state = STAMP_NO_VERDICT
        reason = f"закрытых карточек {len(closed)} без независимой приёмки — с приёмкой {checked}"
    else:
        state = STAMP_WORKING
        reason = "закрытых карточек с приёмкой нет"
    ref = f"миссия {task_id}" if task_id else "миссия"
    checked_line = f"с приёмкой {checked} из {len(closed)}"
    return f"{state} · {ref} · {checked_line}\n{reason}"


_CAPTION_MAX = 900  # Telegram media caption limit is 1024; we keep well under on purpose.


def _line(state: str, reason: str, title: str, task_id: str = "") -> str:
    ref = f"карточка {task_id}" if task_id else "карточка"
    stem = f"{state} · {ref}"
    reason = reason or ""
    # The title goes into the head; it is the only unbounded input, so cap it first so
    # the WHOLE caption stays ≤ _CAPTION_MAX and exactly two lines (criterion 1).
    head_budget = _CAPTION_MAX - len(stem) - 1 - max(len(reason), 8)
    if not title:
        head = stem
    elif len(title) > head_budget:
        title = title[: max(head_budget, 1) - 1] + "…"
        head = f"{stem} — {title}"
    else:
        head = f"{stem} — {title}"
    budget = _CAPTION_MAX - len(head) - 1  # -1 for the newline
    if len(reason) > budget:
        if budget > 8:
            reason = reason[: budget - 1] + "…"
        else:
            reason = ""
    return f"{head}\n{reason}"
