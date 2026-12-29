"""Machine gate for the post-2026-12-20 work/plan/evidence contract."""
from __future__ import annotations
import json
import time
from pathlib import Path
from typing import Any

# Existing rows are deliberately grandfathered.  This is the deployment boundary.
ENFORCEMENT_EPOCH = 1797795857

class MarkdownEnforcementError(ValueError):
    pass

def _root_ids(conn, task_id: str) -> tuple[str, ...]:
    """Return every parentless ancestor, not an arbitrary parent branch."""
    roots: set[str] = set()
    stack = [task_id]
    seen: set[str] = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        parents = conn.execute(
            "SELECT parent_id FROM task_links WHERE child_id=? ORDER BY parent_id",
            (current,),
        ).fetchall()
        if not parents:
            roots.add(current)
        else:
            stack.extend(row[0] for row in parents)
    return tuple(sorted(roots))

def _attachment(conn, task_id: str, names: tuple[str, ...]):
    """Newest attachment for the first name present, in ``names`` priority order.

    The explicitly named ``mission-manifest.json`` must never be shadowed by a
    newer generic ``manifest.json`` that happens to sit on the same card
    (t_33ea8c73: an evidence map named manifest.json masked the real manifest).
    """
    for name in names:
        row = conn.execute(
            "SELECT * FROM task_attachments WHERE task_id=? AND filename=? "
            "ORDER BY created_at DESC LIMIT 1",
            (task_id, name),
        ).fetchone()
        if row is not None:
            return row
    return None

def _read_attachment(row) -> str | None:
    if not row:
        return None
    try:
        return Path(row["stored_path"]).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return None

def _is_mission_manifest(value: Any) -> bool:
    """A mission manifest is a JSON object carrying a non-empty requirement list.

    Anything else that merely happens to be named ``manifest.json`` — an evidence
    map ``key -> {path, sha256, size}`` from an acceptance card, an empty file,
    broken JSON — is NOT the mission plan and must not put the whole mission
    branch into ``md_enforcement_missing_plan`` (t_33ea8c73).
    """
    if not isinstance(value, dict):
        return False
    for field in ("requirements", "items"):
        entries = value.get(field)
        if isinstance(entries, list) and entries:
            return True
    return False


def _manifest_for_root(conn, root_id: str) -> dict[str, Any] | None:
    """First name in priority order that actually passes ``_is_mission_manifest``.

    A broken/invalid ``mission-manifest.json`` must not shadow a valid
    ``manifest.json`` on the same root (t_9c70aff5, note Н-2): only a VALID
    named manifest beats a valid generic one.
    """
    for name in ("mission-manifest.json", "manifest.json"):
        row = _attachment(conn, root_id, (name,))
        if row is None:
            continue
        text = _read_attachment(row)
        if not text:
            continue
        try:
            value = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue
        if _is_mission_manifest(value):
            return value
    return None

def _mission_context(conn, task_id, start_ids=None) -> list[tuple[str, dict[str, Any]]]:
    """Find every readable mission manifest attached to ``start_ids`` (default:
    the parents of ``task_id``) or any of their ancestors."""
    if start_ids is None:
        seeds = [row[0] for row in conn.execute(
            "SELECT parent_id FROM task_links WHERE child_id=? ORDER BY parent_id", (task_id,)
        ).fetchall()]
    else:
        seeds = [s for s in start_ids if s]
    found: list[tuple[str, dict[str, Any]]] = []
    stack = list(seeds)
    seen: set[str] = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        manifest = _manifest_for_root(conn, current)
        if manifest is not None:
            found.append((current, manifest))
        stack.extend(row[0] for row in conn.execute(
            "SELECT parent_id FROM task_links WHERE child_id=? ORDER BY parent_id", (current,)
        ).fetchall())
    return found

def _required(conn, task_id: str) -> bool:
    row = conn.execute("SELECT created_at FROM tasks WHERE id=?", (task_id,)).fetchone()
    return bool(row and isinstance(row[0], int) and row[0] >= ENFORCEMENT_EPOCH)

def _key(row) -> str | None:
    value = row["idempotency_key"]
    return value.strip() if isinstance(value, str) and value.strip() else None

def _requirement_lists(manifests) -> list[list]:
    out = []
    for _, manifest in manifests:
        entries = manifest.get("requirements", manifest.get("items", []))
        if isinstance(entries, list) and entries:
            out.append(entries)
    return out

def check_start(conn, task_id: str) -> None:
    if not _required(conn, task_id):
        return
    manifests = _mission_context(conn, task_id)
    if not manifests:
        return
    task = conn.execute("SELECT idempotency_key FROM tasks WHERE id=?", (task_id,)).fetchone()
    key = _key(task)
    valid = _requirement_lists(manifests)
    if not valid:
        raise MarkdownEnforcementError("md_enforcement_missing_plan")
    if not key:
        raise MarkdownEnforcementError("md_enforcement_missing_key")
    if not any(any(isinstance(item, dict) and item.get("key") == key for item in entries) for entries in valid):
        raise MarkdownEnforcementError("md_enforcement_uncovered_key")

def check_completion(conn, task_id: str) -> None:
    if not _required(conn, task_id):
        return
    manifests = _mission_context(conn, task_id)
    if not manifests:
        return
    check_start(conn, task_id)
    row = _attachment(conn, task_id, ("phase-fact.md",))
    if not _read_attachment(row):
        raise MarkdownEnforcementError("md_enforcement_missing_phase_fact")

def check_creation(conn, parents, idempotency_key, *, triage: bool = False, now: int | None = None) -> None:
    """Refuse a mission-branch card born without a requirement key (t_32a7df41).

    Mirrors exactly the ``md_enforcement_missing_key`` leg of :func:`check_start`, moved to
    the moment of creation: such a card could never be claimed (725 silent
    ``claim_rejected`` over 43 h for t_6710f2cf) and nobody learns why until the live board is
    mined. Only an ABSENT/BLANK key is refused here — an unknown key
    (``md_enforcement_uncovered_key``) is still judged at claim time, where a manifest
    revision that lands after creation may cover it. ``triage=True`` is exempt: the body is
    deliberately unwritten there and the specifier fills in the key together with the body.
    """
    if triage:
        return
    key = idempotency_key.strip() if isinstance(idempotency_key, str) and idempotency_key.strip() else None
    if key:
        return
    parents = tuple(p for p in parents if p)
    if not parents:
        return
    stamp = int(time.time()) if now is None else int(now)
    if stamp < ENFORCEMENT_EPOCH:
        return
    manifests = _mission_context(conn, None, start_ids=parents)
    if not _requirement_lists(manifests):
        return
    ids = ", ".join(root for root, _ in manifests)
    raise ValueError(
        f"kanban: карточка в ветке миссии {ids} без ключа требования — укажите ключ "
        "(idempotency_key), зарегистрируйте требование в mission-manifest.json или "
        "поставьте карточку в triage (triage=True), где ключ проставляет спецификатор. "
        "Без ключа сверка плана отклонит старт (md_enforcement_missing_key)."
    )
