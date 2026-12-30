"""Task graph initialization and atomic decomposition persistence."""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Optional

def inherit_creator_origin(
    conn: sqlite3.Connection, task_id: str, creator_task_id: Optional[str], *,
    created_at: int,
) -> None:
    """Copy durable origin inside creation's transaction, never adding dependencies."""
    if not creator_task_id:
        return
    from hermes_cli.kanban_db import _inherit_notify_subs

    conn.execute(
        "UPDATE tasks SET session_id = COALESCE(session_id, "
        "(SELECT session_id FROM tasks WHERE id = ?)) WHERE id = ?",
        (creator_task_id, task_id),
    )
    _inherit_notify_subs(conn, task_id, (creator_task_id,), created_at=created_at)


def initial_task_state(
    conn: sqlite3.Connection, parents: tuple[str, ...], initial_status: str,
    triage: bool, tenant: Optional[str],
) -> tuple[str, Optional[str]]:
    """Resolve state and tenant under the creator's write transaction.

    Parent order breaks ties in this soft namespace; explicit tenant wins.
    Validate parents even for parked tasks so links never dangle.
    """
    rows = {}
    if parents:
        rows = {row["id"]: row for row in conn.execute(
            "SELECT id, status, tenant FROM tasks WHERE id IN "
            "(" + ",".join("?" * len(parents)) + ")", parents,
        )}
        missing = [pid for pid in parents if pid not in rows]
        if missing:
            raise ValueError(f"unknown parent task(s): {', '.join(missing)}")
        if tenant is None:
            tenant = next((rows[pid]["tenant"] for pid in parents if rows[pid]["tenant"]), None)
    if initial_status == "blocked":
        return "blocked", tenant
    if triage:
        return "triage", tenant
    if any(row["status"] != "done" for row in rows.values()):
        return "todo", tenant
    return "ready", tenant


def _validate_children_graph(children: list) -> None:
    """DB-free shape check + Kahn's cycle check on the sibling graph (a cycle
    would deadlock every involved child in ``todo`` forever)."""
    for idx, child in enumerate(children):
        if not isinstance(child, dict):
            raise ValueError(f"child[{idx}] is not a dict")
        title = child.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"child[{idx}].title is required")
        parents_idx = child.get("parents") or []
        if not isinstance(parents_idx, list):
            raise ValueError(f"child[{idx}].parents must be a list")
        for p in parents_idx:
            if not isinstance(p, int) or p < 0 or p >= len(children):
                raise ValueError(f"child[{idx}].parents[{p}] is not a valid index into children")
            if p == idx:
                raise ValueError(f"child[{idx}] cannot list itself as a parent")

    in_deg = [0] * len(children)
    adj: list[list[int]] = [[] for _ in children]
    for i, c in enumerate(children):
        for p in (c.get("parents") or []):
            adj[p].append(i)
            in_deg[i] += 1
    queue = [i for i in range(len(children)) if in_deg[i] == 0]
    seen = 0
    while queue:
        seen += 1
        for nb in adj[queue.pop()]:
            in_deg[nb] -= 1
            if in_deg[nb] == 0:
                queue.append(nb)
    if seen != len(children):
        raise ValueError("cyclic dependency detected in decomposed children list")


def decompose_triage_task(
    conn: sqlite3.Connection, task_id: str, *, root_assignee: Optional[str], children: list[dict],
    author: Optional[str] = None, auto_promote: bool = True,
    source_statuses: tuple[str, ...] = ("triage",), allow_redecompose: bool = False,
) -> Optional[list[str]]:
    """Fan a source-column task out into children and move the root to ``todo``;
    the root waits on every child and wakes (``ready``) when all are done.

    ``children``: dicts of ``title`` (required), ``body``, ``assignee``,
    ``parents`` (indices into this list), optional workspace overrides.
    ``source_statuses`` names the statuses this fan-out accepts: the triage column
    by default, ``("ready", "todo", "blocked")`` when the dispatcher splits a card
    that burned its retry counter (``kanban_auto_continue``). That check is an
    optimistic-concurrency guard, not policy: the caller already decided the card
    is splittable, and a card that moved on meanwhile must not be overwritten.
    ``allow_redecompose`` admits a root that already decomposed once — a
    repeated-failure split is a NEW generation of children over the same card,
    whereas a triage card is decomposed exactly once.
    Returns child ids in input order, or None when the root is missing / not in an
    accepted status, or has already decomposed. Atomic: malformed entries abort
    fan-out.
    """
    from hermes_cli.kanban_db import (
        _canonical_assignee, _link, _append_event, _insert_comment,
        write_txn, recompute_ready, ensure_delivery_route,
    )

    if not children:
        return None
    if root_assignee is not None:
        root_assignee = _canonical_assignee(root_assignee)
    _validate_children_graph(children)
    allowed = set(source_statuses)

    # ONE txn so the fan-out is atomic; helpers that open their own write_txn
    # (create_task, link_tasks, add_comment) must not be called in here.
    now = int(time.time())
    with write_txn(conn):
        # The dispatch pins (priority, skills, runtime cap, model/provider,
        # reasoning effort) are read here too: children inherit them, so a
        # fan-out of a high-priority or model-pinned card does not sink to
        # priority 0 on the profile default model.
        root_row = conn.execute(
            "SELECT id, status, tenant, workspace_kind, workspace_path, "
            "priority, skills, max_runtime_seconds, model_override, "
            "provider_override, reasoning_effort, "
            "origin_platform, origin_chat_id, origin_thread_id, origin_user_id, "
            "origin_session_id "
            "FROM tasks WHERE id = ?", (task_id,),
        ).fetchone()
        if root_row is None or root_row["status"] not in allowed:
            return None
        # Dependency links alone do not imply lineage. The completion event is
        # committed with the graph, and survives re-triage or unlinking.
        if not allow_redecompose and conn.execute(
            "SELECT 1 FROM task_events WHERE task_id = ? AND kind = 'decomposed' LIMIT 1",
            (task_id,),
        ).fetchone():
            return None
        child_ids = [
            _insert_decomposed_child(conn, task_id, root_row, child, author, now)
            for child in children
        ]
        # Sibling edges within the decomposed graph.
        for idx, child in enumerate(children):
            for p_idx in child.get("parents") or []:
                parent_id, child_id = child_ids[p_idx], child_ids[idx]
                _link(conn, parent_id, child_id)
                _append_event(conn, child_id, "linked", {"parent": parent_id, "child": child_id})
        # Root waits for the whole graph: link it under EVERY child (simpler
        # than computing leaves; cycle-free since the root is only ever a child).
        for cid in child_ids:
            _link(conn, cid, task_id)
        # Delivery guarantee (t_8459d964): the root is linked UNDER the children,
        # so they have no parent lineage to inherit from — without this every
        # decomposed child would be a mute card. Route each child from the root's
        # own subscriptions (or the standard fallbacks).
        for cid in child_ids:
            route = ensure_delivery_route(conn, cid, extra_seeds=[task_id], created_at=now)
            if route == "bound":
                _append_event(conn, cid, "delivery_route", {"via": "origin-binding"})
            if route != "deferred":
                from hermes_cli.kanban_db import finalize_origin
                finalize_origin(conn, cid)
        # Flip the root triage -> todo, assignee -> orchestrator.
        sets = ["status = 'todo'"]
        params: list[Any] = []
        if root_assignee is not None:
            sets.append("assignee = ?")
            params.append(root_assignee)
        params.append(task_id)
        conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", tuple(params))
        if author and author.strip():
            _insert_comment(
                conn, task_id, author.strip(),
                "Decomposed into " + ", ".join(child_ids)
                + ". Root will wake when all children complete.",
                now,
            )
        _append_event(
            conn, task_id, "decomposed", {"child_ids": child_ids, "root_assignee": root_assignee},
        )
    # Outside the txn (own IMMEDIATE txn). ``auto_promote=False`` leaves the
    # children in ``todo`` for manual-review-first workflows.
    if auto_promote:
        recompute_ready(conn)
    return child_ids


def _insert_decomposed_child(
    conn: sqlite3.Connection, root_id: str, root_row: sqlite3.Row, child: dict,
    author: Optional[str], now: int,
) -> str:
    """Insert one decomposed child as ``todo`` (linked under the root later so
    the dispatcher only ever sees a coherent graph); returns its id.

    Workspace: per-child override wins, else inherit the root's kind. Path
    inherits only when kinds match (a 'dir' child must not point at the
    root's worktree) and NEVER for worktrees — siblings dispatch concurrently
    and one shared checkout would put them all on the first sibling's branch
    with no lock; leaving it unset makes dispatch materialize a fresh
    ``<repo>/.worktrees/<child-id>`` per child from the board anchor.

    Dispatch pins (``priority``, ``skills``, ``max_runtime_seconds``,
    ``model_override``/``provider_override``, ``reasoning_effort``) are
    inherited from the root under the same per-child-wins rule: a fan-out of a
    card at priority 190 must not sink its children to the SQL default 0, and
    an explicit model/provider pick must survive the whole chain.
    """
    from hermes_cli.kanban_db import (
        _new_task_id, _canonical_assignee, _append_event,
        _normalize_task_skills, _opt_int, _validate_model_override, _json_or,
        normalize_reasoning_effort,
    )

    root_ws_kind = root_row["workspace_kind"] or "scratch"
    child_ws_kind = child.get("workspace_kind") or root_ws_kind
    if child.get("workspace_path"):
        child_ws_path = child.get("workspace_path")
    elif child_ws_kind == "worktree":
        child_ws_path = None
    elif child_ws_kind == root_ws_kind:
        child_ws_path = root_row["workspace_path"]
    else:
        child_ws_path = None
    new_id = _new_task_id()
    body = child.get("body")
    # Короткий маршрут простых задач (карточка t_95ce53e4): простой ребёнок
    # декомпозиции создаётся по специальной форме с пином Qwen 4. Многорезультатные
    # дети остаются на обычной декомпозиции (allow_split=False): граф уже есть
    # нарезка, а перенарезка внутри транзакции сдвинула бы индексы parents.
    # Явный пин ребёнка сильнее маршрута; маршрут сильнее унаследованного от корня.
    from hermes_cli import simple_route as _simple_route
    _child_route = _simple_route.decide_simple_route(
        child["title"], body if isinstance(body, str) else None,
        explicit_model=child.get("model_override"),
        explicit_provider=child.get("provider_override"),
        allow_split=False,
    )
    _routed_card = (_child_route.cards[0]
                    if _child_route.accepted and _child_route.cards else None)
    if _routed_card is not None:
        body = _routed_card.body
        child_title = _routed_card.title
    else:
        child_title = child["title"].strip()

    # Per-child wins over the root's pins. ``in child`` (not ``.get(...) is
    # not None``) keeps an explicit `priority: 0` and an explicit `skills: []`
    # (none) meaningful rather than silently re-inheriting.
    if "priority" in child and child["priority"] is not None:
        priority = int(child["priority"])
    else:
        priority = int(root_row["priority"] or 0)
    max_runtime_seconds = _opt_int(
        child["max_runtime_seconds"] if child.get("max_runtime_seconds") is not None
        else root_row["max_runtime_seconds"]
    )
    if "skills" in child and child["skills"] is not None:
        skills_list = _normalize_task_skills(child["skills"])
    else:
        skills_list = _normalize_task_skills(_json_or(root_row["skills"]))
    reasoning_effort = normalize_reasoning_effort(
        child.get("reasoning_effort")
        if child.get("reasoning_effort") is not None
        else root_row["reasoning_effort"]
    )
    # Класс ребёнка в его теле (матрица §3, Т-9) — тот же пин, что в create_task:
    # явное значение ребёнка сильнее класса, класс сильнее унаследованного от корня.
    from hermes_cli.card_reasoning_pin import (
        apply_reasoning_pin,
        assert_class_declared,
        assert_model_allowed,
    )

    explicit_child = normalize_reasoning_effort(child.get("reasoning_effort"))
    pinned_effort, child_class = apply_reasoning_pin(
        body if isinstance(body, str) else None, explicit_child,
    )
    if pinned_effort is not None:
        reasoning_effort = pinned_effort
    # Тот же гейт конвейера постановки, что и в create_task (t_3b6b17af): ребёнок
    # приёмки без класса и слабая модель на синтезе/приёмке не должны проходить
    # через декомпозицию только потому, что модель унаследована от корня.
    assert_class_declared(_canonical_assignee(child.get("assignee")), body)
    # Model and provider move as one pair: a child's bare model must not pick up
    # the root's provider (and vice versa) — that is the mismatch the override
    # exists to prevent.
    if child.get("model_override") is not None or child.get("provider_override") is not None:
        model_override, provider_override = _validate_model_override(
            child.get("model_override"), child.get("provider_override"),
        )
    elif _routed_card is not None:
        # Короткий маршрут: простой ребёнок работает на Qwen 4 (пин маршрута);
        # он сильнее унаследованного от корня, но уступает явному пину ребёнка.
        model_override, provider_override = (
            _routed_card.model_override, _routed_card.provider_override,
        )
    else:
        model_override = root_row["model_override"]
        provider_override = root_row["provider_override"]
    assert_model_allowed(child_class, model_override, provider_override,
                         _canonical_assignee(child.get("assignee")))

    conn.execute(
        "INSERT INTO tasks "
        "(id, title, body, assignee, status, workspace_kind, "
        " workspace_path, tenant, priority, skills, max_runtime_seconds, "
        " model_override, provider_override, reasoning_effort, "
        " created_at, created_by, "
        " origin_platform, origin_chat_id, origin_thread_id, origin_user_id, "
        " origin_session_id) "
        "VALUES (?, ?, ?, ?, 'todo', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            new_id, child_title, body if isinstance(body, str) else None,
            _canonical_assignee(child.get("assignee")), child_ws_kind, child_ws_path,
            root_row["tenant"], priority,
            json.dumps(skills_list) if skills_list is not None else None,
            max_runtime_seconds, model_override, provider_override, reasoning_effort,
            now, (author or "decomposer"),
            # Children of a decomposed root inherit the root's setting-chat
            # binding — the fan-out serves one chat, never "the freshest" one.
            root_row["origin_platform"], root_row["origin_chat_id"],
            root_row["origin_thread_id"], root_row["origin_user_id"],
            root_row["origin_session_id"],
        ),
    )
    _append_event(
        conn, new_id, "created", {"by": author or "decomposer", "from_decompose_of": root_id},
    )
    inherit_creator_origin(conn, new_id, root_id, created_at=now)
    return new_id
