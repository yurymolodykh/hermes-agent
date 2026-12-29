"""Kanban Swarm v1: thin swarm topology helpers on top of Kanban.

Deliberately no second scheduler — a small task graph written into the
existing Kanban kernel:

    planning root (completed immediately)
        ├─ parallel specialist workers (ready)
        └─ verifier (todo until all workers done)
             └─ synthesizer (todo until verifier done)

The shared blackboard is structured JSON comments on the root task, so all
state lives in existing task_comments/task_events rows and the dashboard,
notifier, slash command and dispatcher keep working without a new service.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import logging
import sqlite3
import time
from typing import Any, Iterable, Optional

from hermes_cli import kanban_db as kb

log = logging.getLogger(__name__)

BLACKBOARD_PREFIX = "[swarm:blackboard] "


@dataclass(frozen=True)
class SwarmWorkerSpec:
    """A single parallel worker card in a swarm."""

    profile: str
    title: str
    body: str
    skills: list[str] = field(default_factory=list)
    priority: int = 0
    max_runtime_seconds: Optional[int] = None


@dataclass(frozen=True)
class SwarmCreated:
    """IDs produced by :func:`create_swarm`."""

    root_id: str
    worker_ids: list[str]
    verifier_id: str
    synthesizer_id: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _require_text(value: str, field_name: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError(f"{field_name} is required")
    return text


def _route_worker_spec(spec: SwarmWorkerSpec) -> tuple[str, str, Optional[str], Optional[str]]:
    """Короткий маршрут простых задач для пользовательского worker-spec (карточка t_dd016a65).

    Применяется ТОЛЬКО при ``accepted`` и ровно одной карточке решения: нарезка
    воркера на несколько карточек сломала бы топологию графа (verifier ждёт
    фиксированный список ``worker_ids``). Служебные узлы (root/verifier/
    synthesizer) создаются зашитыми телами и сюда не попадают. Возвращает
    ``(title, body, model_override, provider_override)``; без маршрута — исходный
    spec и ``None``-пины.

    Заголовок узла — всегда ``spec.title`` (t_0e9d6fd3, Д-2б F1): это идентификатор
    узла графа, и ``create_task`` дедуплицирует по нормализованному заголовку —
    подмена усечённым из тела схлопывала worker-карточки с общим префиксом в один
    id. Маршрут даёт телу специальную форму и пины. Исключение классификатора —
    fail-open: узел создаётся как прежде (без маршрута).
    """
    try:
        from hermes_cli import simple_route as _simple_route

        decision = _simple_route.decide_simple_route(spec.title, spec.body)
    except Exception:
        log.warning("kanban swarm: simple route failed for worker %r — legacy spec", spec.title,
                    exc_info=True)
        return spec.title, spec.body or "", None, None
    if decision.accepted and len(decision.cards) == 1:
        card = decision.cards[0]
        return spec.title, card.body, card.model_override, card.provider_override
    return spec.title, spec.body or "", None, None


def _swarm_context(root_id: str, goal: str) -> str:
    return (
        f"\n\n## Swarm protocol\n- Swarm root / shared blackboard: `{root_id}`.\n- Read "
        f"sibling/parent handoffs from Kanban context before working.\n- Put machine-readable "
        f"facts in completion metadata.\n- Put cross-worker notes on the root task using "
        f"structured comments.\n- Goal: {goal.strip()}\n"
    )


def _activate_root_inline(
    conn: sqlite3.Connection,
    root_id: str,
    *,
    summary: str,
    metadata: dict[str, Any],
) -> bool:
    """Inline blocked→done CAS flip + event insert for the swarm root.

    Runs INSIDE create_swarm's write_txn, so it must not call
    ``kb.complete_task`` (own transaction + post-commit side effects that
    would run while the outer txn can still roll back). The caller runs
    ``recompute_ready`` after the outer commit.
    """
    cur = conn.execute(
        """
        UPDATE tasks
           SET status       = 'done',
               completed_at = ?,
               claim_lock   = NULL,
               claim_expires= NULL,
               worker_pid   = NULL
         WHERE id = ?
           AND status = 'blocked'
        """,
        (int(time.time()), root_id),
    )
    if cur.rowcount != 1:
        return False
    run_id = kb._synthesize_ended_run(conn, root_id, outcome="completed", summary=summary, metadata=metadata)
    kb._append_event(
        conn, root_id, "completed", {"result_len": 0, "summary": summary[:400] or None}, run_id=run_id,
    )
    return True


def create_swarm(
    conn: sqlite3.Connection,
    *,
    goal: str,
    workers: Iterable[SwarmWorkerSpec],
    verifier_assignee: str,
    synthesizer_assignee: str,
    root_title: Optional[str] = None,
    verifier_title: str = "Verify swarm outputs",
    synthesizer_title: str = "Synthesize swarm outputs",
    tenant: Optional[str] = None,
    created_by: str = "swarm-orchestrator",
    workspace_kind: Optional[str] = None,
    workspace_path: Optional[str] = None,
    priority: int = 0,
    idempotency_key: Optional[str] = None,
) -> SwarmCreated:
    """Atomically create a durable, immediately dispatchable Kanban swarm."""
    activation_summary = "Swarm topology planned; root remains the shared blackboard."
    activated = False
    with kb.write_txn(conn):
        created = _create_swarm_uncommitted(
            conn, goal=goal, workers=workers, verifier_assignee=verifier_assignee,
            synthesizer_assignee=synthesizer_assignee, root_title=root_title,
            verifier_title=verifier_title, synthesizer_title=synthesizer_title, tenant=tenant,
            created_by=created_by, workspace_kind=workspace_kind, workspace_path=workspace_path,
            priority=priority, idempotency_key=idempotency_key,
        )
        root = kb.get_task(conn, created.root_id)
        if root is not None and root.status == "blocked":
            if not _activate_root_inline(
                conn,
                created.root_id,
                summary=activation_summary,
                metadata={
                    "kind": "kanban_swarm_v1",
                    "goal": goal.strip(),
                    "worker_count": len(created.worker_ids),
                },
            ):
                raise RuntimeError("could not activate the completed swarm topology")
            activated = True
    if activated:
        # After commit: recompute_ready opens its own txn and must never run
        # under an open write_txn.
        kb.recompute_ready(conn)
        root = kb.get_task(conn, created.root_id)
        run = kb.latest_run(conn, created.root_id)
        kb._fire_kanban_lifecycle_hook(
            "kanban_task_completed",
            created.root_id,
            board=kb.get_current_board(),
            assignee=root.assignee if root else None,
            run_id=run.id if run else None,
            summary=activation_summary,
        )
    return created


def _create_swarm_uncommitted(
    conn: sqlite3.Connection, *, goal: str, workers: Iterable[SwarmWorkerSpec],
    verifier_assignee: str, synthesizer_assignee: str, root_title: Optional[str],
    verifier_title: str, synthesizer_title: str, tenant: Optional[str], created_by: str,
    workspace_kind: Optional[str], workspace_path: Optional[str], priority: int, idempotency_key: Optional[str],
) -> SwarmCreated:
    """Create the swarm graph inside the caller's transaction: planning root
    (``blocked`` until the caller activates it), parallel workers, a verifier
    waiting on every worker, and a synthesizer waiting on the verifier."""
    goal = _require_text(goal, "goal")
    verifier_assignee = _require_text(verifier_assignee, "verifier_assignee")
    synthesizer_assignee = _require_text(synthesizer_assignee, "synthesizer_assignee")
    worker_specs = list(workers)
    if not worker_specs:
        raise ValueError("at least one worker is required")
    for i, spec in enumerate(worker_specs, start=1):
        _require_text(spec.profile, f"workers[{i}].profile")
        _require_text(spec.title, f"workers[{i}].title")

    common: dict[str, Any] = dict(
        created_by=created_by, tenant=tenant,
        workspace_kind=workspace_kind, workspace_path=workspace_path,
    )
    root = kb.create_task(
        conn,
        title=root_title or f"Swarm: {goal.splitlines()[0][:80]}",
        body="Kanban Swarm v1 planning/root card. This card is completed "
             "immediately so parallel workers can start while it remains the "
             f"shared blackboard and audit anchor.\n\nGoal:\n{goal}",
        assignee=created_by,
        priority=priority,
        idempotency_key=idempotency_key,
        initial_status="blocked",
        **common,
    )

    # Idempotency may return an existing root: recover its topology from the
    # blackboard instead of duplicating the graph.
    existing = latest_blackboard(conn, root).get("topology")
    if isinstance(existing, dict):
        worker_ids = [str(x) for x in existing.get("worker_ids", []) if x]
        verifier_id = existing.get("verifier_id")
        synthesizer_id = existing.get("synthesizer_id")
        if worker_ids and verifier_id and synthesizer_id:
            return SwarmCreated(root, worker_ids, str(verifier_id), str(synthesizer_id))

    context_suffix = _swarm_context(root, goal)
    existing_ids = {r["id"] for r in conn.execute("SELECT id FROM tasks").fetchall()}
    worker_ids = []
    for spec in worker_specs:
        title, body, model_override, provider_override = _route_worker_spec(spec)
        worker_id = kb.create_task(
            conn,
            title=title,
            body=body + context_suffix,
            assignee=spec.profile,
            parents=[root],
            priority=spec.priority or priority,
            skills=spec.skills or None,
            max_runtime_seconds=spec.max_runtime_seconds,
            model_override=model_override,
            provider_override=provider_override,
            **common,
        )
        # create_task дедуплицирует живой заголовок и возвращает существующую
        # карточку без ребра root→worker: для узла свима это не успех, а дубль id
        # в worker_ids ломает parents=worker_ids у verifier'а (t_0e9d6fd3, Д-2б F1).
        if worker_id in worker_ids or worker_id in existing_ids:
            raise ValueError(
                f"worker {spec.profile!r}: карточка не создана — create_task вернул "
                f"существующую карточку {worker_id} (дубль заголовка «{title[:80]}»)"
            )
        worker_ids.append(worker_id)
    verifier = kb.create_task(
        conn,
        title=verifier_title,
        body=(
            "Review every worker handoff and blackboard update. Gate the swarm: "
            "complete only with metadata {\"gate\": \"pass\"} when evidence is "
            "sufficient; otherwise block with exact missing work."
            + context_suffix
        ),
        assignee=verifier_assignee,
        parents=worker_ids,
        priority=priority,
        skills=["requesting-code-review"],
        **common,
    )
    # Служебные узлы свима — не дедуплицируемые с worker-ом (Д-2f Н-2, t_0e9d6fd3):
    # worker-spec с заголовком по умолчанию verifier'а («Verify swarm outputs») делал
    # verifier его собственной карточкой, и гейт свима терял отдельный решающий узел.
    if verifier in worker_ids or verifier in existing_ids:
        raise ValueError(
            f"verifier: карточка не создана — create_task вернул существующую карточку {verifier} "
            f"(дубль заголовка «{verifier_title[:80]}»)"
        )
    synthesizer = kb.create_task(
        conn,
        title=synthesizer_title,
        body=(
            "Synthesize the verified worker outputs into the final deliverable. "
            "Do not start until the verifier has passed the gate."
            + context_suffix
        ),
        assignee=synthesizer_assignee,
        parents=[verifier],
        priority=priority,
        skills=["humanizer"],
        **common,
    )
    if synthesizer in worker_ids or synthesizer in existing_ids or synthesizer == verifier:
        raise ValueError(
            f"synthesizer: карточка не создана — create_task вернул существующую карточку "
            f"{synthesizer} (дубль заголовка «{synthesizer_title[:80]}»)"
        )

    created = SwarmCreated(root, worker_ids, verifier, synthesizer)
    post_blackboard_update(conn, root, author=created_by, key="topology", value=created.as_dict() | {"goal": goal})
    return created


def post_blackboard_update(conn: sqlite3.Connection, root_id: str, *, author: str, key: str, value: Any) -> int:
    """Append one structured update to the swarm root blackboard."""
    _require_text(root_id, "root_id")
    author = _require_text(author, "author")
    key = _require_text(key, "key")
    payload = json.dumps({"key": key, "value": value}, ensure_ascii=False, sort_keys=True)
    return kb.add_comment(conn, root_id, author=author, body=BLACKBOARD_PREFIX + payload)


def latest_blackboard(conn: sqlite3.Connection, root_id: str) -> dict[str, Any]:
    """Merge structured blackboard comments on a root card. Later comments
    replace earlier values for the same key; ``_authors`` records the author
    of the winning value for traceability."""
    merged: dict[str, Any] = {}
    authors: dict[str, str] = {}
    for comment in kb.list_comments(conn, root_id):
        body = comment.body or ""
        if not body.startswith(BLACKBOARD_PREFIX):
            continue
        try:
            payload = json.loads(body[len(BLACKBOARD_PREFIX):])
        except json.JSONDecodeError:
            continue
        key = payload.get("key")
        if not isinstance(key, str) or not key:
            continue
        merged[key] = payload.get("value")
        authors[key] = comment.author
    if authors:
        merged["_authors"] = authors
    return merged


def parse_worker_arg(raw: str) -> SwarmWorkerSpec:
    """Parse CLI ``--worker profile:title[:skill,skill]`` values."""
    parts = [p.strip() for p in raw.split(":", 2)]
    if len(parts) < 2:
        raise ValueError("worker must be profile:title or profile:title:skill,skill")
    skills = [s.strip() for s in parts[2].split(",") if s.strip()] if len(parts) == 3 and parts[2] else []
    return SwarmWorkerSpec(profile=parts[0], title=parts[1], body=parts[1], skills=skills)
