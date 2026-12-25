"""Card-sizing rule: does a card's declared volume fit the assignee's *two* budgets?

Two independent limits stop a run, and they are not the same axis:

* the assignee profile's iteration budget (``agent.max_turns``) — the rule's original
  axis. An iteration budget belongs to the *assignee profile*, not to the card, and a
  card that cannot fit does not fail loudly — it burns its last iteration mid-edit and
  stops (``t_f3d28e37``: 1459 verified lines, uncommitted);
* the card's own wall-clock cap (``task_runs.max_runtime_seconds``, written from
  ``hermes_cli.kanban_db.DEFAULT_MAX_RUNTIME_SECONDS`` = 3600 s at creation). This is
  what actually kills runs on this board: on 23.11.2026 two cards went ``timed_out``
  at that wall while the sizing rule stayed silent — four acceptance items estimated
  at 160 iterations against a 240 budget ("fits") and 36 minutes against a 60-minute
  wall ("fits"), and the run died at the wall it had been told it would fit.

The iteration axis is deliberately coarse; the minute axis is calibrated on the board's
own history rather than on a linear guess. Both are stated in work items the card
already names: its acceptance criteria.

Measured on the shared board with the statement below (``task_runs`` joined to
``tasks``, duration = ``ended_at − started_at`` seconds, percentiles by nearest rank on
the sorted durations)::

    SELECT tr.started_at, tr.ended_at, t.body
      FROM task_runs AS tr
      JOIN tasks AS t ON t.id = tr.task_id
     WHERE tr.started_at >= :lo                     -- 2026-11-17 00:00 UTC
       AND tr.started_at <  :hi                     -- 2026-11-23 21:30 UTC
       AND tr.ended_at IS NOT NULL
       AND tr.ended_at <= :hi                       -- same upper bound, closed
       AND tr.ended_at - tr.started_at > 0
     ORDER BY tr.id                     -- makes the row-set sha1 stable

``:lo``/``:hi`` are unix timestamps; ``count_acceptance_items(body)`` gives the bucket;
percentile rank is ``max(1, ceil(p/100 × n))``. Recheck: ``python3
measure-card-sizing-calibration.py`` (it re-runs this statement, prints the table, and
fails when a quoted bucket no longer matches the constants), and ``calibration-report.md``
for the derivation.
The window is pinned at *both* ends, and the upper bound sits in the past (21:30 UTC,
~2 h before the measurement at 23:41 UTC), because the board is live: an open or future
upper bound lets a run still in flight at the edge join the sample on a later
re-measurement — observed drift 754 → 763 → 766 → 776 over two hours, moving the 3- and
4-item p80 by 1–3 min.

The filter is stated in full because it is what makes 766 reproducible: inside the
window ``task_runs`` holds 882 rows; 3 still open (no ``ended_at``), 7 ended after the
bound, 97 with zero duration (a run that was claimed and closed in the same second —
scheduled, spawn_failed, blocked), and 9 whose ``tasks`` row was since deleted (so the
INNER JOIN drops them). 882 − 3 − 7 − 97 − 9 = 766, and the joined row set is byte-for-byte
stable on re-run (``sha1`` of the rows is pinned in ``calibration-report.md``).

===========  =======  ======  ======  ==========
acceptance   runs     p50     p80     share > 60
items       (n)       min     min     min
===========  =======  ======  ======  ==========
0            223      23      61      21 %
3            53       42      81      30 %
4            234      42      79      31 %
5            170      46      90      36 %
6            55       59      86      49 %
===========  =======  ======  ======  ==========

Above six items the figure is held at the six-item point. The 7+ bucket (27 runs) measures
*lower* — p50 38, p80 75 — because those cards are mostly fan-out parents whose wall clock
is orchestration, not work; letting that dip through would predict a bigger card as faster.
Two items has four runs and is interpolated, not tabulated.

The whole sample: median 39 min, p80 77 min, 30 % of runs longer than 60 min, 40 %
longer than 50 min. The old ``12 + 6 × items`` line put four items at 36 min — a 2.2×
under-estimate against the measured p80 for that bucket (79 min), which is why the
minute axis never fired.

Budget stops are NOT mostly a size problem: 25 of the 31 original budget stops carried
a normal-looking card. Neither axis alone is the variable — which is why the rule warns
rather than blocks, and why the WIP checkpoint (``agent.kanban_budget_checkpoint``), not
the split, is what keeps the work.

The rule is advisory by construction: it never blocks ``kanban_create``. A card may
legitimately be bigger than the profile and be split by its creator.
"""

from __future__ import annotations

import itertools
import math
import os
import re
from dataclasses import dataclass
from typing import Optional

# Iterations one acceptance criterion plausibly costs: plan the change, make it,
# run its probe, write it down. Fitted against the board's finished runs.
ITERATIONS_PER_CRITERION = 30
# Fixed overhead of any card: orient, read the workspace, hand off.
BASE_ITERATIONS = 40
# Head-room for the model's own bookkeeping turns (comments, heartbeats, greps).
SAFETY_MARGIN = 1.0

# Wall-clock calibration: minutes per acceptance-item count, measured on the shared
# board (see the module docstring for the query shape and the sample). Keys are item
# counts that the board actually has enough runs for; values are the measured
# percentiles, rounded to whole minutes. Interpolated linearly between points and
# clamped to the last point above it — no point is extrapolated from a formula.
#
# Source: the statement quoted in the module docstring — ``task_runs`` INNER JOIN ``tasks``
# on the shared board, ``ended_at − started_at`` in seconds, runs that started in and
# ended within 17.11.2026 00:00 – 23.11.2026 21:30 UTC (both bounds closed and in the
# past; 766 runs after the documented filter), acceptance items counted by
# ``count_acceptance_items`` on the task body, percentiles by nearest rank. The runnable
# statement is ``measure-card-sizing-calibration.py``; its output, the row count and the
# sha1 pin of the row set are in ``calibration-report.md``.
# The window is pinned at both ends so the table is reproducible: an open or future upper
# bound lets an in-flight run join later (observed 754 → 763 → 766 → 776 in two hours).
# Recheck with ``tests/agent/test_kanban_card_sizing.py``'s ``CALIBRATION_*``
# round-trip; the docstring table is the same measurement.
CALIBRATION_P50_MINUTES = {0: 23, 3: 42, 4: 42, 5: 46, 6: 59}
CALIBRATION_P80_MINUTES = {0: 61, 3: 81, 4: 79, 5: 90, 6: 86}
# The owner's target for one run: a card is authored to close in 30–50 minutes.
CARD_MINUTE_TARGET = 50
# Wall-clock cap assumed when a card names none and ``hermes_cli.kanban_db`` cannot be
# imported (the CLI package is optional for this module). It is a last-resort stand-in,
# never the policy: the live value is read from the DB constant on each call. Mirrors
# ``kanban_db.DEFAULT_MAX_RUNTIME_SECONDS`` (7200 s since repair t_ec5537d6); keep them
# in sync so the sizing answer never quotes a dead ceiling.
FALLBACK_MAX_RUNTIME_SECONDS = 7200

_ACCEPTANCE_HEADING = re.compile(
    r"(?im)^\s*(?:#+\s*)?(?:\*\*)?\s*(?:приёмка|приемка|acceptance|критерии|"
    r"definition of done|done when)\b"
)
_ITEM = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+\S")


# --- Size gate (blocking since 02.12.2026) -------------------------------------
#
# The rule used to be advisory end to end: the estimate was written as a comment and
# nothing refused the work. Card ``t_d5be3b9a`` showed the cost — 6 acceptance items,
# an estimate of 220 iterations against a 180 budget; the advisory was read and
# ignored, and the card then burned 13 runs (4 review round-trips, 4 budget stops,
# 3 operator reclaims) on the single weekday slot.
#
# Two markers keep the freedom the rule always claimed without the silence: an
# explicit override and an explicit rebuild note, both searched in the card body.
SIZE_OVERRIDE_MARKER = "РАЗМЕР-ОБОСНОВАНИЕ:"
REBUILD_MARKER = "ПЕРЕСБОРКА:"

# Independent proof surfaces: distinct file paths a card must WRITE or PROVE. The body
# is split into titled sections first, and only write/prove sections contribute
# surfaces — «ВЫХОД», «поверхности записи», критерии приёмки. Input locators
# («ВХОД», «ЛОКАТОРЫ», «ИСТОЧНИКИ») and narrative (ЗАЧЕМ, Работы, Ограничения,
# Бюджет) never produce a surface: a card that writes two files but cites five
# sources must not be split for inputs it only reads. Paths arrive both bare and in
# backticks/quotes — `/home/x/a.py` without markup names the same surface as `…`,
# and the hyphen in a real directory name (hermes-agent) must not stop the match.
_SURFACE_PATH = re.compile(
    r"""[`"']?([~/.]?[^`"'\s,;:()\[\]]*/[^`"'\s,;:()\[\]]{0,140}\.(?:py|sh|md|json|ya?ml|toml|txt|sql|ts|js))[`"']?"""
)
# Merging a moving head and re-running a full suite: the work that made the looping
# card loop, and the one axis an acceptance-item count can never see. Narrowed to the
# git sense (t_63bfc42c, review round 1 t_63bfc42c): the original pattern matched any
# «сборка» and any «влит», so «штатная сборка отчёта» and a card merely *describing*
# an already-merged fix scored as integration work — 10 of the 19 size_gate blocks on
# 24.12 were that noise.
# Integration is one of:
#   * a git action verb — merge (not the read-only `merge-base`/`--commit` probes),
#     слить/влить/вливать, run_tests / полный прогон тестов (a named full-suite run);
#   * an assembly/merge noun or verb (сборка, собрать дерево/релиз/ветку, сведение,
#     слияние, вливание, мердж, смержить, rebase) ONLY while a git-context word sits
#     within ``_INTEGRATION_WINDOW`` of it.
# Negated mentions are not work: «не вливать», «не делать rebase», «общее дерево не
# вливать», «Запрещено: полный прогон сюиты», «pull --rebase» (a pull flag) and the
# passive «не смержена» all read as False — the card forbids, it does not perform.
# Past tense «влито/влита/влит/влиты» describes history the card does not perform and
# never matches; the infinitive «влить» does.
_INTEGRATION = re.compile(
    r"(?i)(?:\bmerge\b(?!\s*(?:-base|commit))"
    r"|\bслить\b|\bвлить\b|\bвлива(?:ть|ю|ем|ете)\b"
    r"|run_tests|полный набор тестов|полный прогон тестов|полный прогон сюиты|full test suite)"
)
#: Assembly words: integration only next to git context — «сборка отчёта» is not a merge.
#: `собрать` counts only with an explicit object (дерево/релиз/ветку/сборку): «собрать
#: доказательства» is not a build. `смержить` is the action; «смержена» is history.
_INTEGRATION_ASSEMBLY = re.compile(
    r"(?i)(?:\bсборк\w*|\bсобрать\s+(?:дерев\w*|релиз\w*|ветк\w*|сборк\w*)"
    r"|\bсвести\b(?!\s+к\b)|\bсведени\w*|\bслияни\w*"
    r"|\bвливани\w*|\bвлити\w*|\bмердж\w*|\bсмержи(?:ть|л|ла|ли|ло)\b|\brebase\b)"
)
#: The git words that make an assembly word mean integration. `merge` keeps the same
#: lookaheads as ``_INTEGRATION``: `git merge-base --is-ancestor` is a read-only check,
#: not integration work (t_e844401c carried it in its acceptance criteria). «ветк»
#: covers ветку/ветки/ветке, «веток» is the genitive plural of «слияние веток».
_INTEGRATION_CONTEXT = re.compile(
    r"(?i)(?:ветк|веток|ветв|\bgit\b|\bmain\b|\bmaster\b|feature/|\bwt/|origin/"
    r"|\bmerge\b(?!\s*(?:-base|commit))|\bмердж|\brebase\b|слияни|\bслить\b|\bвлить\b"
    r"|влива|влити|\bдерев\w*)"
)
#: How close a git-context word must sit to an assembly word, characters per side.
_INTEGRATION_WINDOW = 60
#: Negation inside the same sentence before the verb; and the «X — НЕ делать» tail on
#: the same line. Either one turns the mention into a prohibition, not work.
_INTEGRATION_NEG_BEFORE = re.compile(
    r"(?i)(?:(?<![\w])не(?=[\s,])|(?<![\w])ни(?=[\s,])|(?<![\w])без(?=\s)|запрещ\w*|нельзя)"
)
_INTEGRATION_NEG_AFTER = re.compile(
    r"(?i)(?:не\s+(?:делать|выполнять|запускать|нужно|нужен|нужна|требуется|входит|считать|трогать)"
    r"|запрещ\w*|нельзя)"
)
_INTEGRATION_SENTENCE_BREAK = re.compile(r"[.;!?\n]")
#: Корень, от которого разрешаются относительные пути в теле: платформенный
#: `~/.hermes` (durable/, hermes-agent/, skills/ лежат под ним), а ``~``/``~user`` —
#: домашняя папка. Один и тот же файл, названный абсолютным и относительным путём,
#: обязан счесться одной поверхностью, а не двумя.
_SURFACE_ROOT = os.path.expanduser("~/.hermes")
#: Явный маркер поверхностей записи: строка «ПОВЕРХНОСТИ ЗАПИСИ: …» перечисляет
#: поверхности и перекрывает весь остальной разбор — считаются только её пути.
SURFACES_MARKER_RE = re.compile(r"(?im)^\s*ПОВЕРХНОСТИ[ _]ЗАПИСИ\s*:\s*(.+?)\s*$")
#: Разделы, чьи пути карточка обязана записать или доказать. Всё остальное — вход.
_SURFACE_SECTION_RE = re.compile(
    r"(?i)(?:\bвыход\b|\bповерхности[ _]записи\b|\bприёмк\w*|\bприемк\w*|\bкритерии\b)"
)
_SECTION_HEADING_RE = re.compile(r"(?m)^\s*#{1,6}\s+([^\n#]+?)\s*$")


def _normalize_surface(raw: str) -> str:
    """One canonical absolute form of a path token, for dedup across spellings."""
    p = raw.strip().strip("`\"'")
    if p.startswith("~"):
        p = os.path.expanduser(p)
    elif not p.startswith("/"):
        p = os.path.join(_SURFACE_ROOT, p)
    return os.path.normpath(p)


def _proof_region(body: str) -> str:
    """Concatenation of the body's write/prove sections (or the explicit marker)."""
    marker = SURFACES_MARKER_RE.search(body)
    if marker:
        return marker.group(1)
    headings = list(_SECTION_HEADING_RE.finditer(body))
    pieces: list[str] = []
    for i, m in enumerate(headings):
        if not _SURFACE_SECTION_RE.search(m.group(1)):
            continue
        end = headings[i + 1].start() if i + 1 < len(headings) else len(body)
        pieces.append(body[m.end():end])
    return "\n".join(pieces)


def count_proof_surfaces(body: Optional[str]) -> int:
    """Distinct evidence surfaces a card must WRITE or PROVE, 0 when it names none.

    Separate from ``count_acceptance_items`` on purpose: item count says how many
    claims a card makes, surfaces say how many independent places must be touched and
    proven. A six-item card naming one file is cheaper than a three-item card naming
    four, and the item axis alone cannot tell them apart. Only the paths the card is
    obliged to write or prove count (see ``_proof_region``); input locators do not.
    """
    return len({_normalize_surface(m.group(1)) for m in _SURFACE_PATH.finditer(_proof_region(body or ""))})


def _integration_negated(text: str, match: re.Match) -> bool:
    """True when the mention is a prohibition, not work.

    «Не вливать отдельным рестартом», «общее дерево не вливать» — the card forbids
    the merge. Negation is looked for in the same sentence before the verb and, for
    the «X — НЕ делать» shape, on the rest of the line after it.
    """
    seg_start = 0
    for b in _INTEGRATION_SENTENCE_BREAK.finditer(text, 0, match.start()):
        seg_start = b.end()
    if _INTEGRATION_NEG_BEFORE.search(text[seg_start:match.start()]):
        return True
    line_end = text.find("\n", match.end())
    tail = text[match.end(): line_end if line_end != -1 else len(text)]
    return bool(_INTEGRATION_NEG_AFTER.search(tail[:90]))


def has_integration_work(body: Optional[str]) -> bool:
    """True when the card names a merge, a tree assembly or a full-suite run.

    Git sense only (t_63bfc42c): an assembly word («сборка», «собрать дерево»,
    «сведение», «слияние», «вливание») counts only while a git-context word sits
    within ``_INTEGRATION_WINDOW`` characters of it — «штатная сборка отчёта» is not
    a merge, «слияние веток» is. A negated mention is a prohibition, not work;
    past-tense «влито» is history; `pull --rebase` is a flag, not a rebase the card
    performs; `git merge-base` is a read-only probe.
    """
    text = body or ""
    for m in _INTEGRATION.finditer(text):
        if _integration_negated(text, m):
            continue
        return True
    for m in _INTEGRATION_ASSEMBLY.finditer(text):
        if _integration_negated(text, m):
            continue
        if m.group(0).lower() == "rebase" and text[max(0, m.start() - 2):m.start()].endswith("-"):
            continue
        left = text[max(0, m.start() - _INTEGRATION_WINDOW):m.start()]
        right = text[m.end():m.end() + _INTEGRATION_WINDOW]
        if _INTEGRATION_CONTEXT.search(left) or _INTEGRATION_CONTEXT.search(right):
            return True
    return False


def sizing_verdict(estimate: CardSizeEstimate, body: Optional[str]) -> str:
    """``ok`` | ``trim`` | ``split`` | ``override`` — the gate's decision for a card.

    ``override`` wins whenever the body carries ``РАЗМЕР-ОБОСНОВАНИЕ:``: the point of
    the gate is that a deliberate exception is written down, not that it is rare.

    Escalation is monotone in three inputs, each measured on the board rather than
    guessed: acceptance items (the calibrated axis), distinct proof surfaces, and the
    presence of integration work.
    """
    if SIZE_OVERRIDE_MARKER in (body or ""):
        return "override"
    items = estimate.acceptance_items
    surfaces = count_proof_surfaces(body)
    integration = has_integration_work(body)
    if items >= 7 or surfaces >= 6 or (integration and items >= 5):
        return "split"
    if items >= 5 or surfaces >= 4 or (integration and items >= 4):
        return "trim"
    return "ok"


def _interpolate_minutes(table: dict[int, int], acceptance_items: int) -> int:
    """The table's figure for this item count: linear between points, clamped at both ends."""
    items = max(0, acceptance_items)
    points = sorted(table)
    if items <= points[0]:
        return table[points[0]]
    if items >= points[-1]:
        # Above the last measured point the figure is held, not extrapolated: the larger
        # buckets are fan-out parents whose wall clock falls back (7+ measures *lower*),
        # so a fitted slope would predict a bigger card as faster.
        return table[points[-1]]
    for lower, upper in itertools.pairwise(points):
        if lower <= items <= upper:
            span = upper - lower
            frac = (items - lower) / span
            return round(table[lower] + (table[upper] - table[lower]) * frac)
    return table[points[-1]]


def estimate_minutes(acceptance_items: int) -> int:
    """Planning minutes for a card with this many acceptance items: the measured p80.

    p80 and not the median: the wall axis exists to warn before a run is killed, so the
    figure that matters is the pessimistic-but-plausible one — 4 items ≈ 79 min, which
    is 2.2× the old linear guess and over the 60-minute default wall. ``3 items ≈ 81``
    is likewise over ``CARD_MINUTE_TARGET``; see ``estimate_minutes_median`` for the
    p50 that the advisory also reports.
    """
    return _interpolate_minutes(CALIBRATION_P80_MINUTES, acceptance_items)


def estimate_minutes_median(acceptance_items: int) -> int:
    """Median minutes for a card with this many acceptance items (the measured p50)."""
    return _interpolate_minutes(CALIBRATION_P50_MINUTES, acceptance_items)


def wall_minutes(max_runtime_seconds: Optional[int]) -> Optional[int]:
    """The wall expressed in whole minutes (rounded up), or None when the card has none."""
    if max_runtime_seconds is None:
        return None
    return math.ceil(max(0, max_runtime_seconds) / 60)


@dataclass(frozen=True)
class CardSizeEstimate:
    """Estimated iterations and minutes for a card, and whether they exceed a budget."""
    acceptance_items: int
    body_bytes: int
    estimated_iterations: int
    budget: Optional[int]
    # The card's own wall-clock cap (``tasks.max_runtime_seconds``); None = uncapped
    # (a row created before the default existed), which the rule reads as silence.
    max_runtime_seconds: Optional[int] = None

    @property
    def estimated_minutes(self) -> int:
        # Derived rather than stored: a hand-built estimate cannot disagree with the
        # calibration table the warning and the tool response both report.
        return estimate_minutes(self.acceptance_items)

    @property
    def median_minutes(self) -> int:
        return estimate_minutes_median(self.acceptance_items)

    @property
    def wall_minutes(self) -> Optional[int]:
        return wall_minutes(self.max_runtime_seconds)

    @property
    def fits(self) -> bool:
        """True when no budget was given (nothing to judge) or the estimate fits."""
        return self.budget is None or self.estimated_iterations <= self.budget

    @property
    def overrun(self) -> int:
        if self.budget is None:
            return 0
        return max(0, self.estimated_iterations - self.budget)

    @property
    def fits_minutes(self) -> bool:
        """True when no wall was given, the card names no criteria, or the p80 fits it."""
        if self.wall_minutes is None or not self.acceptance_items:
            return True
        return self.estimated_minutes <= self.wall_minutes

    @property
    def minutes_overrun(self) -> int:
        if self.wall_minutes is None or not self.acceptance_items:
            return 0
        return max(0, self.estimated_minutes - self.wall_minutes)


def count_acceptance_items(body: Optional[str]) -> int:
    """Bullet/numbered items under an acceptance heading; 0 when the card names none.

    A card that lists no criteria cannot be sized this way — returning 0 keeps the
    warning honest instead of inventing a number from prose length.
    """
    text = body or ""
    match = _ACCEPTANCE_HEADING.search(text)
    if not match:
        return 0
    section = text[match.end():]
    # Stop at the next heading OR a bold section label (**Out of scope**): criteria of the
    # NEXT section are not this card's work, and counting them produced false SPLITs.
    nxt = re.search(r"(?m)^\s*(?:#{1,6}\s+\S|\*\*[^*\n]{2,60}\*\*\s*$)", section)
    if nxt:
        section = section[:nxt.start()]
    return sum(1 for line in section.splitlines() if _ITEM.match(line))


def estimate_iterations(acceptance_items: int) -> int:
    """Iterations the rule allots to a card with this many acceptance items."""
    return math.ceil(
        (BASE_ITERATIONS + ITERATIONS_PER_CRITERION * max(0, acceptance_items)) * SAFETY_MARGIN
    )


def estimate_card(
    body: Optional[str],
    budget: Optional[int],
    *,
    max_runtime_seconds: Optional[int] = None,
) -> CardSizeEstimate:
    """Size a card body against a profile's iteration budget and the card's wall.

    ``budget=None`` means unlimited (nothing to judge); ``max_runtime_seconds=None``
    means the card carries no wall (an uncapped row), *not* the dispatcher default —
    the caller that knows the default (``kanban_create``, because ``create_task`` is
    about to write it) resolves it before calling here.
    """
    items = count_acceptance_items(body)
    return CardSizeEstimate(
        acceptance_items=items,
        body_bytes=len((body or "").encode("utf-8")),
        estimated_iterations=estimate_iterations(items),
        budget=budget,
        max_runtime_seconds=max_runtime_seconds,
    )


def sizing_warning(estimate: CardSizeEstimate, *, assignee: str) -> Optional[str]:
    """A one-line advisory for ``kanban_create``; None when the card fits both axes.

    Two limits are reported because they are different ways to lose the run: the
    assignee's iteration budget and the card's own wall clock. Advisory, never fatal:
    the creator decides to split, to raise the profile's cap or to raise the wall, and
    all three are legitimate answers.
    """
    if not estimate.acceptance_items:
        # Nothing was declared, so there is nothing to size — including the minutes,
        # whose zero-item bucket is mostly cards that never named a criterion.
        return None
    iteration_over = estimate.budget is not None and not estimate.fits
    minute_over = not estimate.fits_minutes
    if not iteration_over and not minute_over:
        return None

    parts: list[str] = []
    if iteration_over:
        parts.append(
            f"{estimate.acceptance_items} acceptance items ≈ "
            f"{estimate.estimated_iterations} iterations vs {estimate.budget} for "
            f"'{assignee}'"
        )
    if minute_over:
        parts.append(
            f"{estimate.acceptance_items} acceptance items ≈ "
            f"{estimate.estimated_minutes} мин (медиана {estimate.median_minutes}) "
            f"vs предел прогона карточки {estimate.max_runtime_seconds} с "
            f"({estimate.wall_minutes} мин)"
        )
    if not parts:  # defensive: no axis over, nothing to say
        return None
    split = " or ".join(
        item for item, used in (
            ("raise `agent.max_turns` for that profile", iteration_over),
            ("raise `max_runtime_seconds` of the card", minute_over),
        ) if used
    )
    return (
        "card volume may exceed its budget: " + "; ".join(parts)
        + f". Цель — 30–{CARD_MINUTE_TARGET} мин на прогон. "
        f"Split the card, or {split}, or accept that it may stop mid-work "
        f"(the WIP checkpoint keeps the tree)."
    )


def assignee_iteration_budget(assignee: str) -> Optional[int]:
    """The iteration cap the assignee profile's worker will actually get, or None.

    ``kanban.dispatch`` spawns the worker under the assignee's ``HERMES_HOME``, so
    ``agent.max_turns`` of THAT profile's ``config.yaml`` is the cap — not the
    creator's. Unreadable/unset resolves to None (unlimited by the rule: no
    warning rather than a guessed budget).
    """
    try:
        from hermes_cli.config import read_user_config_raw, resolve_turn_limit
        from hermes_cli.profiles import get_profile_dir, normalize_profile_name

        name = normalize_profile_name(assignee)
        if name == "default":
            from hermes_constants import get_hermes_home
            profile_dir = get_hermes_home()
        else:
            profile_dir = get_profile_dir(name)
        config_path = profile_dir / "config.yaml"
        if not config_path.exists():
            return None
        raw = read_user_config_raw(config_path)
    except (ImportError, OSError, ValueError):
        # An unreadable profile config means "no budget known", which the rule
        # reports as silence rather than inventing a cap.
        return None
    agent_cfg = raw.get("agent") if isinstance(raw, dict) else None
    value = agent_cfg.get("max_turns") if isinstance(agent_cfg, dict) else None
    if value is None:
        value = raw.get("max_turns") if isinstance(raw, dict) else None
    from hermes_cli.config import TURN_LIMIT_UNLIMITED
    resolved = resolve_turn_limit(value)
    # An unlimited profile has no budget for a card to exceed.
    return None if resolved == TURN_LIMIT_UNLIMITED else resolved


def default_wall_seconds() -> Optional[int]:
    """The wall ``create_task`` writes into a card that names none; None if unreadable.

    Read from ``hermes_cli.kanban_db`` (one source of truth for the number) and never
    cached: the value is a board-level decision, not a constant of this rule.
    """
    try:
        from hermes_cli.kanban_db import DEFAULT_MAX_RUNTIME_SECONDS
    except (ImportError, AttributeError):
        return FALLBACK_MAX_RUNTIME_SECONDS
    return DEFAULT_MAX_RUNTIME_SECONDS


__all__ = [
    "BASE_ITERATIONS",
    "CALIBRATION_P50_MINUTES",
    "CALIBRATION_P80_MINUTES",
    "CARD_MINUTE_TARGET",
    "FALLBACK_MAX_RUNTIME_SECONDS",
    "ITERATIONS_PER_CRITERION",
    "REBUILD_MARKER",
    "SIZE_OVERRIDE_MARKER",
    "CardSizeEstimate",
    "assignee_iteration_budget",
    "count_acceptance_items",
    "count_proof_surfaces",
    "default_wall_seconds",
    "estimate_card",
    "estimate_iterations",
    "estimate_minutes",
    "estimate_minutes_median",
    "has_integration_work",
    "sizing_verdict",
    "sizing_warning",
    "wall_minutes",
]
