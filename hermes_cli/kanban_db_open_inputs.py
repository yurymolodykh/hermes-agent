"""Open-inputs gate for the kanban dispatcher: a card whose body still carries a non-empty
«ОТКРЫТЫЕ ВХОДЫ» / «ОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ» section waits for the owner's answer in
``ready`` instead of burning a worker run guessing at the missing input.

Measured on 22.12.2026 (ТЗ «Гибридный полёт»): cards were filed at 14:24 with seven open
owner questions; the answers arrived at 16:48, and the two runs in between (70 minutes,
240 iterations) burned budget on guesswork — the document itself then took 22 minutes.
The dispatcher holds such a card and journals one ``open_inputs_wait`` event naming the
wait (deduplicated per distinct snippet); the worker-side counterpart — block with
``kind=needs_input`` when an owner question is unresolved in the first 15 minutes — is
rendered into every worker context by ``kanban_db_context._ctx_header``.

Split out of ``hermes_cli.kanban_db_dispatch``; ``kanban_db`` is reached late-bound inside
the functions so monkeypatching ``kanban_db.<name>`` keeps working.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Optional

# A section opens at a line whose first word (after markdown heading/emphasis/list
# punctuation) is one of these markers. A prose mention mid-line — e.g. a card *about*
# this very rule quoting «ОТКРЫТЫЕ ВХОДЫ» in running text — must not gate the card,
# so the marker must lead its line, never merely appear in it.
OPEN_INPUT_MARKERS = ("ОТКРЫТЫЕ ВХОДЫ", "ОТКРЫТЫЕ ВОПРОСЫ ВЛАДЕЛЬЦУ")

# A section whose whole content is one of these (case-insensitive, punctuation
# stripped) is a CLOSED section: «ОТКРЫТЫЕ ВХОДЫ: нет» is the owner saying "nothing
# is missing", not an open input.
_EMPTY_VALUES = {"", "нет", "none", "no", "n/a", "н/д", "-", "—", "–"}

# A value that *begins* with one of these explicit negations (case-insensitive) is
# also a CLOSED section: «ОТКРЫТЫЕ ВХОДЫ: не блокируют (…)» states there is nothing
# to wait for. Measured 27.12.2026: cards t_fc51afcb/t_aa5e5502 were held 14 minutes
# on this form (events 364283/364284) until the orchestrator rewrote the bodies by
# hand. Only these fixed phrases close the section — a stray «не» inside arbitrary
# owner text never does.
_NEGATION_PREFIXES = ("не блокируют", "не требует", "не ожидается", "входов нет",
                      "нет открытых входов")

# A value whose first word is «нет»/«no»/«none» and whose next non-space character
# is a delimiter (end of value, `.`, `(`, `,`, `:`, `—`, `-`, `;`) is also CLOSED:
# «нет. Перенос коммита…» and «нет (санкция владельца получена)» are the owner
# closing the section with an explanation. Measured 27.12.2026: t_2e3641a6 /
# t_6d1aeb43 were held in ready on these forms until the bodies were rewritten by
# hand. A bare space after the word does NOT close — «нет санкции владельца» names
# what is missing and must keep waiting.
_NEGATION_WORDS = ("нет", "no", "none")
_NEGATION_DELIMS = ".(,:;—–-"


def _bare_negation(v: str) -> bool:
    """True when ``v`` (already lowercased) opens with a standalone «нет»/«no»/«none»."""
    for word in _NEGATION_WORDS:
        if not v.startswith(word):
            continue
        rest = v[len(word):].lstrip()
        if not rest or rest[0] in _NEGATION_DELIMS:
            return True
    return False

_LEADING_MD = " \t#*>-–—"
_TAIL_PUNCT = " \t:*«»\"'`"
_BULLET = re.compile(r"^[\s\-*•\d.)\]]+", re.MULTILINE)


def _marker_line(line: str) -> Optional[str]:
    """Return the same-line tail after a leading open-inputs marker, else ``None``."""
    head = line.lstrip(_LEADING_MD)
    up = head.upper()
    for marker in OPEN_INPUT_MARKERS:
        if up.startswith(marker):
            return head[len(marker):]
    return None


def extract_open_inputs(body: Optional[str]) -> Optional[str]:
    """First non-empty open-inputs section content in ``body``, or ``None``.

    A section runs from its marker line to the next markdown heading or the next
    marker line; same-line text after a colon belongs to the section. Returns the
    raw section text (the caller truncates for the event payload).
    """
    if not body:
        return None
    lines = body.splitlines()
    for i, line in enumerate(lines):
        tail = _marker_line(line)
        if tail is None:
            continue
        same = tail.strip(_TAIL_PUNCT).strip()
        content = [same] if same else []
        for nxt in lines[i + 1:]:
            if nxt.strip().startswith("#") or _marker_line(nxt) is not None:
                break
            content.append(nxt)
        text = "\n".join(content).strip()
        # The section's *value* is its first non-empty line (the same-line tail after
        # the marker, else the first non-empty line under it). A value of «нет» closes
        # the section on its own: text that follows it until the next heading is the
        # card's own continuation (e.g. «ПРИОРИТЕТ-КЛАСС: …» or a «Затравка» block),
        # not part of the owner-inputs answer.
        value = ""
        for part in content:
            cleaned = _BULLET.sub("", part).strip()
            if cleaned:
                value = cleaned
                break
        v = value.lower().rstrip(".:;")
        if (value and v not in _EMPTY_VALUES and not v.startswith(_NEGATION_PREFIXES)
                and not _bare_negation(v)):
            return text
    return None


def hold_for_open_inputs(conn: sqlite3.Connection, task_id: str, result, *, dry_run: bool) -> bool:
    """True when the card must wait in ``ready`` for an owner answer.

    Journals one ``open_inputs_wait`` event per distinct open input: the same snippet
    is never re-written (a tick every 30 s must not bury the journal), an edited body
    that changes the snippet earns a fresh event. The card itself is never mutated —
    the wait ends when the owner edits the body, not through a status change.
    """
    row = conn.execute("SELECT body FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return False
    snippet = extract_open_inputs(row["body"])
    if snippet is None:
        return False
    result.open_inputs_wait.append(task_id)
    if dry_run:
        return True
    snippet = snippet[:200]
    last = conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'open_inputs_wait' "
        "ORDER BY id DESC LIMIT 1", (task_id,),
    ).fetchone()
    if last is not None:
        try:
            if json.loads(last["payload"] or "{}").get("open_input") == snippet:
                return True
        except (ValueError, TypeError):
            pass
    from hermes_cli import kanban_db as _kb
    with _kb.write_txn(conn):
        _kb._append_event(conn, task_id, "open_inputs_wait", {"open_input": snippet})
    return True
