"""Card-sizing advisory on the ``todo -> ready`` promotion.

The sizing rule (``agent.kanban_card_sizing``) used to reach a creator only through
``kanban_create``'s tool response: a card made by ``hermes kanban create`` never saw it,
and the dispatcher never looked at a card's volume at all, so an oversized card entered
work silently. This module closes that hole at the one transition every card must pass:
promotion to ``ready``, whether the dispatcher's tick (``recompute_ready``) or an
operator's ``promote`` (``promote_task``) makes it.

The rule stays advisory: nothing here blocks a promotion or changes a status. One comment
carrying the estimate, the assignee's budget, the acceptance-item count and the remedy is
written, and only once per card (the tag below is the idempotency key) — a second trip
through ``ready`` must not repeat it.

The budget read is the *assignee's* (``agent.max_turns`` of the profile the dispatcher
will spawn), never the creator's, and an unreadable or unlimited budget means silence.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Optional

logger = logging.getLogger(__name__)
# First line of the advisory; also the idempotency key (a card carries at most one).
SIZING_COMMENT_TAG = "**card-sizing**"
# First line of the blocking gate's note; same idempotency trick.
GATE_COMMENT_TAG = "**card-size-gate**"
# Первая строка заметки о широком возврате из ревью (П3).
WIDE_RETURN_COMMENT_TAG = "**card-size-gate: return**"
# Больше четырёх пунктов правок в возврате — это новый объём, а не правка.
RETURN_ITEM_LIMIT = 4
# Cards created before this instant keep the old advisory-only rule. Set when the gate
# went live (02.12.2026); a retroactive gate would have pushed every pre-existing
# oversized card into ``triage`` in a single tick, which is a different change with its
# own blast radius.
GATE_SINCE = 1796195861
# A refused card is *parked for a human decision*, not silently delayed: it leaves
# ``todo`` (where it is indistinguishable from "waiting for a parent") for a typed
# ``blocked`` row. ``needs_input`` is the only kind ``recompute_ready`` treats as sticky
# (``_has_sticky_block``), so the gate cannot be re-evaluated into a silent loop, and the
# owner notifier routes it as a decision request. ``triage`` was rejected: the gateway's
# auto-decomposer rewrites ``triage`` bodies with an aux LLM, and a refusal wants the
# author to narrow the card, not a model to invent its split.
REFUSAL_BLOCK_KIND = "needs_input"
REFUSAL_BLOCK_REASON = "size_gate"
# First line of the note that retires a refusal after the body was narrowed. Deliberately
# carries no ``card-size-gate`` literal: "the card sits in ``todo`` carrying a live
# refusal tag" is the invariant that makes a silent delay greppable, so a resolved card
# must stop matching the tag while keeping the history of what was refused.
STALE_TAG = "**гейт размера: снято**"
# The event the automatic triage refiner (``kanban_specify``) leaves when it rewrites a
# card's body (``specified``). A body the refiner wrote is judged at write time
# (``gate_refiner_body``), so promoting it later is not a second, after-the-fact gate of
# the same body — the mirror of ``RETURNED_EVENT_KINDS`` for the refiner path.
REFINER_EVENT_KIND = "specified"

_SIZING_COMMENT_SQL = (
    "SELECT 1 FROM task_comments WHERE task_id = ? AND body LIKE ? LIMIT 1"
)


def comment_body(estimate, assignee: str) -> Optional[str]:
    """The advisory text for an over-budget estimate, or None when the card fits.

    Delegates the fit judgement to ``sizing_warning`` so this path and the
    ``kanban_create`` tool can never disagree about what "over budget" means.
    """
    from agent.kanban_card_sizing import sizing_warning

    if sizing_warning(estimate, assignee=assignee) is None:
        return None
    return (
        f"{SIZING_COMMENT_TAG} карточка не влезает в бюджет профиля-исполнителя.\n"
        "\n"
        f"- исполнитель: `{assignee}`\n"
        f"- пунктов приёмки: {estimate.acceptance_items}\n"
        f"- ожидаемо итераций: {estimate.estimated_iterations}\n"
        f"- бюджет профиля (`agent.max_turns`): {estimate.budget}\n"
        f"- превышение: {estimate.overrun}\n"
        "\n"
        "Рекомендация: разделить карточку или вынести часть пунктов приёмки в отдельную\n"
        "карточку с `parents` = эта. Промоушен не заблокирован — правило предупреждающее,\n"
        "решение за оркестратором. Формула оценки: `40 + 30 × пунктов приёмки`."
    )


def promotion_note(conn: sqlite3.Connection, task_id: str) -> Optional[str]:
    """The advisory for ``task_id`` against its assignee's budget, or None.

    Reads the card row itself so callers do not have to thread body/assignee
    through the promotion code; a missing assignee, an unreadable profile or an
    unlimited budget all resolve to None (no warning rather than a guessed cap).
    """
    from agent.kanban_card_sizing import assignee_iteration_budget, estimate_card

    row = conn.execute(
        "SELECT assignee, body FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()
    if row is None or not row["assignee"]:
        return None
    assignee = str(row["assignee"])
    budget = assignee_iteration_budget(assignee)
    if budget is None:
        return None
    return comment_body(estimate_card(row["body"], budget), assignee)


def has_sizing_comment(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when this card already carries the advisory (idempotency check)."""
    return conn.execute(
        _SIZING_COMMENT_SQL, (task_id, SIZING_COMMENT_TAG + "%"),
    ).fetchone() is not None


def note_promotion(conn: sqlite3.Connection, task_id: str, *, author: str) -> bool:
    """Write the sizing advisory for a card just promoted to ``ready``; True if written.

    Advisory only: the promotion has already happened and never rolls back because
    of this. A card that fits, has no acceptance section, no assignee or no known
    budget gets nothing, and a second promotion of the same card gets nothing new.
    """
    try:
        if has_sizing_comment(conn, task_id):
            return False
        body = promotion_note(conn, task_id)
        if body is None:
            return False
        from hermes_cli.kanban_db import add_comment

        add_comment(conn, task_id, author, body)
        return True
    # Advisory bookkeeping must never veto a promotion: a broken estimate, an
    # unreadable profile config or a comment write failure is logged, not raised.
    except Exception:
        logger.exception("card-sizing advisory failed for %s", task_id)
        return False


def note_if_ready(
    conn: sqlite3.Connection, task_id: str, status: str, *, author: str,
) -> bool:
    """Guard for callers that create a card in an arbitrary status.

    A card born ``ready`` crosses no promotion, so the advisory — which hangs off
    promotion — would miss exactly the population it exists for. Any other
    status gets nothing: it will be advised when it is actually promoted.
    """
    if status != "ready":
        return False
    return note_promotion(conn, task_id, author=author)


def count_return_items(reason: Optional[str]) -> int:
    """Пункты правок в возврате из ревью (П3, 02.12.2026).

    Считаются строки-пункты: `- …`, `* …`, `1. …`, `1) …`. Возврат без разметки
    считается одним пунктом — он и есть одна просьба «переделай».
    """
    n = 0
    for line in (reason or "").splitlines():
        if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+\S", line):
            n += 1
    return n


def refusal_for_body(body: Optional[str]) -> Optional[str]:
    """The gate's reason for a body that is not in a card row yet, or None."""
    try:
        from agent.kanban_card_sizing import (
            count_acceptance_items,
            count_proof_surfaces,
            estimate_card,
            has_integration_work,
            sizing_verdict,
        )

        text = body or ""
        verdict = sizing_verdict(estimate_card(text, None), text)
        if verdict not in ("trim", "split"):
            return None
        return (
            f"verdict={verdict}; пунктов приёмки={count_acceptance_items(text)}, "
            f"поверхностей доказательства={count_proof_surfaces(text)}, "
            f"интеграционная работа={'да' if has_integration_work(text) else 'нет'}"
        )
    except Exception:
        logger.exception("card size gate failed open for a bare body")
        return None


def gate_refiner_body(body: Optional[str]) -> Optional[str]:
    """Why the automatic refiner's rewritten body must NOT be written as-is, or None.

    This is the gate-before-write seam (П3, t_efaf2f35): the refiner gets the gate's
    reason for its *proposed* body *before* ``specify_triage_task`` records it, never
    after. A refiner rewrite that only reformulates the same composition of work returns
    None (the current counting, which reads write/surfaces sections only, does not count
    input locators), so the card stays in work; a rewrite that genuinely changes the
    composition and crosses a threshold is refused here, at author time, instead of the
    card being written and then ``blocked`` one dispatcher tick later. Alias of
    ``refusal_for_body`` for the refiner path; kept as its own name so the authoring
    judgement reads at the write site. Fail-open: a broken estimate stays silent.
    """
    return refusal_for_body(body)


def _gate_row(conn: sqlite3.Connection, task_id: str):
    return conn.execute(
        "SELECT assignee, body, status, created_at FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()


def promotion_refusal(conn: sqlite3.Connection, task_id: str) -> Optional[str]:
    """Why this card must not be promoted, or None when it may.

    The gate is blocking only for cards created at or after ``GATE_SINCE``: the board
    already holds cards authored under the advisory rule, and a retroactive gate would
    dump them into ``triage`` in one tick. Everything else about the estimate (the
    iteration and wall axes) stays advisory — this function answers one question only:
    is the card's *shape* inside what one run can finish.

    A body carrying ``РАЗМЕР-ОБОСНОВАНИЕ:`` is never refused (verdict ``override``).
    Fail-open: any internal error resolves to None, because a broken estimate must not
    stop the board.
    """
    try:
        from agent.kanban_card_sizing import (
            SIZE_OVERRIDE_MARKER,
            count_acceptance_items,
            count_proof_surfaces,
            estimate_card,
            has_integration_work,
            sizing_verdict,
        )

        row = _gate_row(conn, task_id)
        if row is None:
            return None
        if int(row["created_at"] or 0) < GATE_SINCE:
            return None
        body = row["body"] or ""
        estimate = estimate_card(body, None)
        verdict = sizing_verdict(estimate, body)
        # Only the *size* verdicts block promotion. A body with no acceptance section at
        # all (``no_ac``) is a different complaint, already carried by the advisory and by
        # the reviewer — a card whose body arrives later must still be able to start.
        if verdict not in ("trim", "split"):
            return None
        return (
            f"verdict={verdict}; пунктов приёмки={count_acceptance_items(body)}, "
            f"поверхностей доказательства={count_proof_surfaces(body)}, "
            f"интеграционная работа={'да' if has_integration_work(body) else 'нет'}"
        )
    except Exception:
        logger.exception("card size gate failed open for %s", task_id)
        return None


#: События, которые означают «разбор/ревью уже вернул карточку в работу».
#: ``changes_requested`` — ревьюер вернул карточку исполнителю; ``routed_to_analysis`` —
#: карточка уже прошла через разбор (родитель-разбор закрыт — и она возобновляется).
#: Наличие любого из них значит: работа по этому телу уже была принята и продолжена, и
#: гейт формы уже исполнил свою авторскую роль (ловить дефект при постановке/правке).
RETURNED_EVENT_KINDS = ("changes_requested", "routed_to_analysis")


def returned_to_work(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when разбор/ревью уже вернул ``task_id`` в работу.

    Гейт формы — это проверка при авторстве тела: судить тело надо в момент постановки и
    в момент правки тела автором (``recheck_after_edit`` — отдельный шов), а не на каждом
    продвижении уже разобранной карточки. Карточка, которую завершённый разбор
    (``routed_to_analysis``) или ревью (``changes_requested``) уже вернул в работу, не
    должна снова получать ``blocked`` по форме, когда продвигается ``todo -> ready``.
    Правка тела по существу судит заново на своём пути (``recheck_after_edit``), а как
    разросшаяся карточка дальше справится — решает шов жизни, а не повторный гейт формы.
    """
    return conn.execute(
        "SELECT 1 FROM task_events WHERE task_id = ? "
        "AND kind IN ('changes_requested', 'routed_to_analysis') LIMIT 1",
        (task_id,),
    ).fetchone() is not None


def refiner_rewrote_body(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when the automatic refiner (``specified``) recorded a *body* rewrite.

    The triage refiner fleshes a one-liner into a full spec through
    ``specify_triage_task``; that path gates the proposed body *before* writing it
    (``gate_refiner_body``). A card whose body the refiner rewrote is therefore already
    judged at author time — exactly the ``returned_to_work`` principle — so promoting it
    is not a second, after-the-fact gate of the same body. A rewrite that only
    reformulates an unchanged composition (input locators are not surfaces) must not land
    in ``blocked`` one dispatcher tick later (t_efaf2f35).
    """
    payload = conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = ? "
        "ORDER BY id DESC LIMIT 1", (task_id, REFINER_EVENT_KIND),
    ).fetchone()
    if not payload:
        return False
    try:
        import json

        fields = (json.loads(payload["payload"] or "{}") or {}).get("changed_fields") or []
    except Exception:
        return False
    return "body" in fields


def gate_on_promotion(conn: sqlite3.Connection, task_id: str) -> Optional[str]:
    """Причина не допускать ``task_id`` в ``ready``, или None.

    То же, что ``promotion_refusal``, но для продвижения УЖЕ разобранной карточки гейт не
    применяется повторно: ``returned_to_work``. Проверка формы живёт на авторстве тела
    (постановка + правка автором — там по-прежнему ``promotion_refusal``/``recheck_after_edit``),
    а продвижение карточки, которую разбор уже возвратил в работу, не должно блокировать
    готовую работу. Пороги и строгость не меняются.

    ``refiner_rewrote_body`` — тот же принцип для автоматического доработчика (``specified``):
    его тело судится до записи (``gate_refiner_body``), и повторный гейт на продвижении не
    переблокирует карточку, чей состав работ не менялся (t_efaf2f35).
    """
    if returned_to_work(conn, task_id):
        return None
    if refiner_rewrote_body(conn, task_id):
        return None
    return promotion_refusal(conn, task_id)


def refusal_body(task_id: str, reason: str) -> str:
    """The operator-facing text written when the gate holds a card back."""
    return (
        f"{GATE_COMMENT_TAG} карточка не прошла гейт размера и не продвигается в работу.\n"
        "\n"
        f"- {reason}\n"
        f"- порог: ≤4 пункта приёмки, ≤3 поверхностей доказательства; "
        "пятый пункт или четвёртая поверхность — предмет резания, а не повод\n"
        "\n"
        "Что делать: сузить тело до одной проверяемой поставки, вынести остаток\n"
        "карточкой-продолжением с `parents` = эта, либо — если резать нельзя —\n"
        f"добавить в тело строку `РАЗМЕР-ОБОСНОВАНИЕ: <причина>` и продвинуть заново."
    )


def note_refusal(conn: sqlite3.Connection, task_id: str, *, author: str) -> bool:
    """Write the gate refusal once per card; True when written."""
    try:
        if conn.execute(
            "SELECT 1 FROM task_comments WHERE task_id = ? AND body LIKE ? LIMIT 1",
            (task_id, GATE_COMMENT_TAG + "%"),
        ).fetchone() is not None:
            return False
        reason = promotion_refusal(conn, task_id)
        if reason is None:
            return False
        from hermes_cli.kanban_db import add_comment

        add_comment(conn, task_id, author, refusal_body(task_id, reason))
        return True
    except Exception:
        logger.exception("card size gate comment failed for %s", task_id)
        return False


def _event_reason(payload) -> Optional[str]:
    try:
        import json

        return (json.loads(payload or "{}") or {}).get("reason")
    except Exception:
        return None


def parked_by_gate(conn: sqlite3.Connection, task_id: str) -> bool:
    """True when the card sits ``blocked`` because *this* gate parked it.

    Reads the newest ``blocked``/``unblocked`` pair, not the row alone: a human block
    of the same ``needs_input`` kind must never be un-parked by an edit.
    """
    row = conn.execute(
        "SELECT status, block_kind FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()
    if row is None or row["status"] != "blocked" or row["block_kind"] != REFUSAL_BLOCK_KIND:
        return False
    event = conn.execute(
        "SELECT kind, payload FROM task_events "
        "WHERE task_id = ? AND kind IN ('blocked', 'unblocked') "
        "ORDER BY id DESC LIMIT 1", (task_id,),
    ).fetchone()
    return bool(event) and event["kind"] == "blocked" and _event_reason(event["payload"]) == REFUSAL_BLOCK_REASON


def park_refusal(
    conn: sqlite3.Connection, task_id: str, *, author: str, reason: Optional[str] = None,
) -> bool:
    """Move a gate-refused card out of the work lane into a typed, sticky block.

    ``todo`` is the wrong home for a refusal: it reads exactly like "waiting for a
    parent", so the card silently occupies the queue and no human is told. The card is
    parked ``blocked`` with ``block_kind='needs_input'`` — the only kind
    ``recompute_ready`` will not promote back, and the kind the owner notifier treats as
    a decision request. The refusal comment (``GATE_COMMENT_TAG``) is written after the
    status flip, unchanged in text, because operators grep for it.

    Idempotent: a card already parked with the same reason is left alone. Returns True
    when this call flipped the status.
    """
    try:
        if reason is None:
            reason = promotion_refusal(conn, task_id)
            if reason is None:
                return False
        from hermes_cli.kanban_db import write_txn, _append_event

        flipped = False
        with write_txn(conn):
            row = conn.execute(
                "SELECT status, block_kind FROM tasks WHERE id = ?", (task_id,),
            ).fetchone()
            if row is None:
                return False
            source_status = row["status"]
            if source_status == "blocked" and row["block_kind"] == REFUSAL_BLOCK_KIND:
                flipped = False
            elif source_status in ("todo", "ready"):
                cur = conn.execute(
                    "UPDATE tasks SET status = 'blocked', block_kind = ?, "
                    "block_recurrences = COALESCE(block_recurrences, 0) + 1, "
                    "claim_lock = NULL, claim_expires = NULL, worker_pid = NULL, "
                    "worker_started_at = NULL "
                    "WHERE id = ? AND status = ? AND current_run_id IS NULL",
                    (REFUSAL_BLOCK_KIND, task_id, source_status),
                )
                if cur.rowcount != 1:
                    return False
                _append_event(conn, task_id, "blocked", {
                    "kind": REFUSAL_BLOCK_KIND,
                    "reason": REFUSAL_BLOCK_REASON,
                    "source_status": source_status,
                    "detail": reason,
                })
                flipped = True
            else:
                return False
        note_refusal(conn, task_id, author=author)
        return flipped
    except Exception:
        logger.exception("card size gate park failed for %s", task_id)
        return False


def release_if_fits(conn: sqlite3.Connection, task_id: str, *, author: str) -> bool:
    """Return a gate-parked card to ``todo`` once its body fits again.

    Called after a body edit: the author narrowed the card (or wrote
    ``РАЗМЕР-ОБОСНОВАНИЕ:``), so the park no longer describes it. ``todo`` and not
    ``ready``: the next ``recompute_ready`` tick re-gates on parents and promotes it like
    any other waiting card, so this path creates no second promotion rule.
    """
    try:
        if not parked_by_gate(conn, task_id):
            return False
        if promotion_refusal(conn, task_id) is not None:
            return False
        from hermes_cli.kanban_db import write_txn, _append_event

        with write_txn(conn):
            cur = conn.execute(
                "UPDATE tasks SET status = 'todo', block_kind = NULL "
                "WHERE id = ? AND status = 'blocked' AND block_kind = ?",
                (task_id, REFUSAL_BLOCK_KIND),
            )
            if cur.rowcount != 1:
                return False
            # Retire the refusal *in place*: keep the measured reason, drop the live tag.
            # "A ``todo`` card carrying the tag" is the invariant that stands for "a
            # refusal is silently delaying this card", so a resolved card must stop
            # matching it — otherwise the board check keeps flagging a card nobody needs
            # to act on.
            for row in conn.execute(
                "SELECT id, body FROM task_comments WHERE task_id = ? AND body LIKE ?",
                (task_id, GATE_COMMENT_TAG + "%"),
            ).fetchall():
                _, _, rest = (row["body"] or "").partition("\n")
                conn.execute(
                    "UPDATE task_comments SET body = ? WHERE id = ?",
                    (f"{STALE_TAG} гейт снят: форма уложилась в порог "
                     f"(правка тела от {author}).\n{rest}", row["id"]),
                )
            _append_event(conn, task_id, "unblocked", {
                "status": "todo", "reason": "size_gate_cleared",
            })
        return True
    except Exception:
        logger.exception("card size gate release failed for %s", task_id)
        return False


def note_wide_return(conn: sqlite3.Connection, task_id: str, items: int, *, author: str) -> bool:
    """Один комментарий на карточку: возврат из ревью шире четырёх пунктов (П3).

    Ревьюера не блокируем — его замечания важнее формата, а пинг-понг уже ограничен
    пожизненным бюджетом (2 возврата -> triage). Но новый объём должен быть виден там,
    где его читает следующий исполнитель: правки одного файла остаются, остальное —
    карточка-продолжение с ``parents`` = эта.
    """
    try:
        if conn.execute(
            "SELECT 1 FROM task_comments WHERE task_id = ? AND body LIKE ? LIMIT 1",
            (task_id, WIDE_RETURN_COMMENT_TAG + "%"),
        ).fetchone() is not None:
            return False
        from hermes_cli.kanban_db import add_comment

        body = (
            f"{WIDE_RETURN_COMMENT_TAG} возврат из ревью содержит {items} пунктов правок "
            f"(порог {RETURN_ITEM_LIMIT}).\n\n"
            "- правки одного файла остаются в этой карточке;\n"
            "- остальное — карточка-продолжение с `parents` = эта;\n"
            "- бюджет следующего прогона считается по новому объёму, а не по старому;\n"
            f"- {items} пунктов и больше — признак, что объект приёмки выбран неверно: "
            "резать по шву, а не по вкусу ревьюера."
        )
        add_comment(conn, task_id, author, body)
        return True
    except Exception:
        logger.exception("wide-return note failed for %s", task_id)
        return False


def recheck_after_edit(conn: sqlite3.Connection, task_id: str) -> bool:
    """Re-size a card whose body just changed; park or release it accordingly.

    A card is sized when it is authored, and the advisory is written once. Editing the
    body afterwards — the exact event that fattened ``t_d5be3b9a`` six minutes after
    creation — used to leave both the estimate and the gate looking at a body that no
    longer existed. Three cases:

    * ``ready`` and now oversized — leave the lane it can no longer occupy (``todo``
      here; ``recompute_ready`` parks it on the next tick, the same as any other card);
    * gate-parked ``blocked`` and now within the threshold (or carrying
      ``РАЗМЕР-ОБОСНОВАНИЕ:``) — the park no longer describes it, return it to ``todo``;
    * anything else — untouched.
    """
    try:
        row = _gate_row(conn, task_id)
        if row is None:
            return False
        if row["status"] == "blocked":
            return release_if_fits(conn, task_id, author="size-gate")
        if row["status"] != "ready":
            return False
        if promotion_refusal(conn, task_id) is None:
            return False
        from hermes_cli.kanban_db import write_txn, _append_event

        with write_txn(conn):
            cur = conn.execute(
                "UPDATE tasks SET status = 'todo' WHERE id = ? AND status = 'ready'",
                (task_id,),
            )
            if cur.rowcount != 1:
                return False
            _append_event(conn, task_id, "demoted_by_size_gate", {"from": "ready", "to": "todo"})
        note_refusal(conn, task_id, author="size-gate")
        return True
    except Exception:
        logger.exception("card size gate recheck failed for %s", task_id)
        return False


__all__ = [
    "GATE_COMMENT_TAG",
    "GATE_SINCE",
    "REFINER_EVENT_KIND",
    "REFUSAL_BLOCK_KIND",
    "REFUSAL_BLOCK_REASON",
    "SIZING_COMMENT_TAG",
    "STALE_TAG",
    "comment_body",
    "gate_on_promotion",
    "gate_refiner_body",
    "has_sizing_comment",
    "note_if_ready",
    "note_promotion",
    "note_refusal",
    "park_refusal",
    "parked_by_gate",
    "promotion_note",
    "promotion_refusal",
    "recheck_after_edit",
    "refiner_rewrote_body",
    "refusal_body",
    "release_if_fits",
    "returned_to_work",
]
