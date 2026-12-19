"""Access preflight for kanban cards that declare required materials (t_c03cde04).

The card's contract lives in ``.card-inputs/DECISIONS-t_c03cde04.md`` (пп. 1–15) and in
:mod:`hermes_acl.access_check`: this module is the plumbing around the pure
:func:`evaluate` verdict function:

* a durable registry of declared objects (``kanban_task_access_objects``) and the
  initiator attestation (``kanban_identity_attestations``) live in the kanban DB;
* the attestation is written ONLY on the confirmed request boundary
  (:func:`record_attestation`), never from a worker tour / CLI context;
* :func:`preflight` runs ``access_check.evaluate`` for the card's declared objects at a
  given phase (``create`` / ``dispatch`` / ``post_parent``) and returns an aggregate
  verdict;
* the behaviour is OFF by default (``kanban.access_preflight`` in ``config.yaml``) —
  cards without a declared registry stay on the legacy path (``not_applicable``).

Trust model (п. 13): the worker is a cooperative process of the same OS account, so the
attestation is a record of who/when/from which request, not a cryptographic defence
against a hostile process that writes the shared SQLite file directly. That residual
risk is stated in the card's report.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

#: Default lifetime of an initiator attestation (seconds).
ATTESTATION_TTL_SECONDS = 12 * 3600
#: ``source`` value of an attestation written at the confirmed request boundary (п. 8).
SOURCE_REQUEST = "request"
#: ``attestor`` label written by the request boundary.
ATTESTOR_DASHBOARD = "dashboard-request"

#: Phases accepted by :func:`preflight` (see ``hermes_acl.access_check.Request.phase``).
PHASES = ("create", "dispatch", "post_parent")

#: The verified request-boundary subject, bound ONLY by the HTTP surface that has already
#: authenticated the request (:func:`request_boundary`). Anything outside that context —
#: a worker tour, a CLI call, a bare ``create_task(attestation_subject=...)`` — cannot
#: write an attestation (п. 14).
_REQUEST_BOUNDARY: ContextVar[Optional[str]] = ContextVar(
    "kanban_access_request_boundary", default=None
)


@contextmanager
def request_boundary(subject: str):
    """Bind the verified request subject for the duration of the confirmed request.

    The dashboard endpoint enters this context around card creation; the attestation
    writer takes the subject from this context and refuses to run outside it.
    """
    token = _REQUEST_BOUNDARY.set(str(subject or "").strip() or None)
    try:
        yield
    finally:
        _REQUEST_BOUNDARY.reset(token)


def request_subject() -> Optional[str]:
    """Return the subject currently bound to the verified request, if any."""
    return _REQUEST_BOUNDARY.get()


def enabled() -> bool:
    """``kanban.access_preflight`` — the switch for the new behaviour (п. 7, default off).

    Accepts both a bare bool and a mapping ``{"enabled": bool}`` so the flag can grow
    options without a breaking change. Any read failure answers ``False`` (off) — a
    broken config must never silently turn the preflight on.
    """
    try:
        from hermes_cli.config import cfg_get, load_config

        value = cfg_get(load_config(), "kanban", "access_preflight", default=False)
        if isinstance(value, dict):
            value = value.get("enabled", False)
        return bool(value)
    except Exception:  # health: allow BLE001 -- an unreadable flag means "off"
        logger.debug("access preflight: flag unreadable", exc_info=True)
        return False


class PolicyUnavailable(RuntimeError):
    """The ACL policy cannot be read, so no revision (and no attestation) exists."""


def policy_revision() -> Optional[str]:
    """sha256 of the canonical sample of the active ACL keys (п. 9), ``None`` if unreadable.

    Built from the ``acl`` section of the merged config, so ANY change of the active
    ACL policy moves the revision and invalidates attestations issued under the old one.

    A failed read is NOT an empty policy: hashing a substituted ``{}`` would let an
    attestation stamped during one failed read equal the revision of the next failed
    read and turn a policy error into ``allow``. ``None`` makes ``evaluate`` answer
    ``unknown`` (``policy_unavailable``) — fail-closed, same as a missing attestation.
    """
    try:
        from hermes_cli.config import cfg_get, load_config

        acl = cfg_get(load_config(), "acl", default={}) or {}
    except Exception:  # health: allow BLE001 -- unreadable policy means "no revision", not "empty policy"
        logger.warning("access preflight: ACL policy unreadable; policy revision unavailable", exc_info=True)
        return None
    canonical = json.dumps({"acl": acl}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _caller_subject() -> str:
    """Return the ambient turn subject; this alone does not authenticate a worker."""
    try:
        from hermes_acl_scope import caller_subject

        return str(caller_subject() or "").strip()
    except Exception:  # health: allow BLE001 -- no scope module means no actor
        return ""


def _confirmed_worker_subject(conn, task_id: str, now: float) -> str:
    """Confirm the turn identity against the dispatcher's run-specific binding."""
    import hmac
    import os

    subject = _caller_subject()
    nonce = os.environ.get("HERMES_KANBAN_RUN_NONCE", "")
    run_id = os.environ.get("HERMES_KANBAN_RUN_ID", "")
    if not subject or not nonce or not run_id or os.environ.get("HERMES_KANBAN_TASK") != str(task_id):
        return ""
    try:
        row = conn.execute(
            "SELECT subject, nonce_hash, issued_at, expires_at FROM kanban_worker_bindings "
            "WHERE run_id=? AND task_id=?", (run_id, str(task_id)),
        ).fetchone()
    except Exception:  # health: allow BLE001 -- unavailable binding fails closed
        return ""
    if (not row or row[0] != subject or not row[2] <= now < row[3]
            or not hmac.compare_digest(row[1], hashlib.sha256(nonce.encode()).hexdigest())):
        return ""
    return subject


def _multi_user() -> Optional[bool]:
    """``acl.multi_user`` through the shared tri-state reader (``None`` = unreadable).

    ``None`` is a policy that cannot be read — NOT single-user mode. ``evaluate`` turns a falsy
    ``multi_user`` into ``unknown``/``policy_unavailable``, so a read error fails closed instead
    of authorising an unrestricted subject (t_9fbf5f71).
    """
    try:
        from hermes_acl_identity import multi_user_state

        return multi_user_state()
    except Exception:  # health: allow BLE001 -- unreadable flag is None (policy unavailable)
        return None


# --- Registry and attestation storage --------------------------------------

def get_attestation(conn, task_id: str) -> Optional[dict[str, Any]]:
    """The card's attestation row as a dict, or ``None``."""
    try:
        row = conn.execute(
            "SELECT task_id, subject, issued_at, expires_at, source, policy_revision, attestor "
            "FROM kanban_identity_attestations WHERE task_id = ?",
            (str(task_id),),
        ).fetchone()
    except Exception:  # health: allow BLE001 -- a legacy DB without the table has no attestation
        return None
    if row is None:
        return None
    try:
        return dict(row)
    except Exception:
        return {
            "task_id": row[0], "subject": row[1], "issued_at": row[2], "expires_at": row[3],
            "source": row[4], "policy_revision": row[5], "attestor": row[6],
        }


def record_attestation(
    conn, task_id: str, *, source: str = SOURCE_REQUEST,
    ttl_seconds: int = ATTESTATION_TTL_SECONDS, attestor: str = ATTESTOR_DASHBOARD,
    now: Optional[int] = None, policy_revision_value: Optional[str] = None,
) -> dict[str, Any]:
    """Write the initiator attestation for *task_id* at the confirmed request boundary.

    п. 14: this refuses to run inside a worker tour (``caller_subject()`` non-empty) or
    without a request boundary — the attestation is written only by the surface that holds a
    verified request identity (dashboard HTTP), never from a worker / CLI context.
    """
    subject = _REQUEST_BOUNDARY.get()
    if not subject or _caller_subject():
        raise PermissionError("identity attestation requires a confirmed request boundary")
    issued = int(now if now is not None else time.time())
    expires = issued + int(ttl_seconds)
    revision = policy_revision_value or policy_revision()
    if not revision:
        raise PolicyUnavailable("ACL policy unavailable; refusing to record an attestation")
    conn.execute(
        "INSERT OR REPLACE INTO kanban_identity_attestations "
        "(task_id, subject, issued_at, expires_at, source, policy_revision, attestor) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(task_id), subject, issued, expires, str(source), revision, attestor),
    )
    return {
        "task_id": str(task_id), "subject": subject, "issued_at": issued, "expires_at": expires,
        "source": str(source), "policy_revision": revision, "attestor": attestor,
    }


def declare_objects(conn, task_id: str, objects: Iterable[dict[str, Any]]) -> int:
    """Store the card's declared object registry (п. 4); returns the number of rows written.

    Each entry: ``{object_ref, operation(read|copy), purpose, initiator_subject, expires_at}``
    plus optional ``revoked`` (bool). Malformed entries raise ``ValueError``.
    """
    rows = 0
    for item in objects or ():
        if not isinstance(item, dict):
            raise ValueError("access object must be a mapping")
        ref = str(item.get("object_ref") or "").strip()
        if not ref:
            raise ValueError("access object requires object_ref")
        operation = str(item.get("operation") or "").strip()
        if operation not in ("read", "copy"):
            raise ValueError(f"access object operation must be read|copy, got {operation!r}")
        purpose = str(item.get("purpose") or "").strip()
        initiator = str(item.get("initiator_subject") or "").strip() or None
        expires_at = item.get("expires_at")
        expires_at = int(expires_at) if expires_at is not None else None
        conn.execute(
            "INSERT OR REPLACE INTO kanban_task_access_objects "
            "(task_id, object_ref, operation, purpose, initiator_subject, expires_at, revoked) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (str(task_id), ref, operation, purpose, initiator, expires_at, 1 if item.get("revoked") else 0),
        )
        rows += 1
    return rows


def list_objects(conn, task_id: str) -> list[dict[str, Any]]:
    """The card's declared object registry rows."""
    try:
        rows = conn.execute(
            "SELECT object_ref, operation, purpose, initiator_subject, expires_at, revoked "
            "FROM kanban_task_access_objects WHERE task_id = ? ORDER BY object_ref, operation",
            (str(task_id),),
        ).fetchall()
    except Exception:  # health: allow BLE001 -- a legacy DB without the table declares nothing
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            out.append(dict(row))
        except Exception:
            out.append({
                "object_ref": row[0], "operation": row[1], "purpose": row[2],
                "initiator_subject": row[3], "expires_at": row[4], "revoked": row[5],
            })
    return out


def _authorize(subject: str, object_ref: str, operation: str) -> Optional[bool]:
    """Policy callback for ``evaluate``: the existing ACL path rule, ``None`` if unavailable.

    ``evaluate`` only asks this while ``multi_user`` is ON, so the ACL boundary must actually be
    SCOPED here. If the results side reads the flag as off or unreadable, it would answer "any
    path" for an unrestricted subject: that is the policy not being in force, not a permission —
    the disagreement is reported as unavailable (``None`` -> ``unknown``), never as ``allow``
    (t_9fbf5f71).

    The whole decision comes from ONE read of ``acl.multi_user``
    (:func:`hermes_acl_results.authorize_path_for_subject`): reading the flag here and then
    again inside ``path_allowed_for_subject`` let a True -> False sequence lift the subject
    boundary between the two reads and turn a foreign path into ``allow`` (t_ba9a12d0).
    """
    if operation not in ("read", "copy"):
        return None
    try:
        import hermes_acl_results as results

        return results.authorize_path_for_subject(subject, object_ref)
    except Exception:  # health: allow BLE001 -- provider failure is a fail-closed unknown
        return None


# --- Preflight -------------------------------------------------------------

def _aggregate(verdicts: list[str]) -> str:
    """Worst verdict wins: deny > unknown > deferred > allow."""
    if not verdicts:
        return "unknown"
    for level in ("deny", "unknown", "deferred"):
        if level in verdicts:
            return level
    if all(v == "allow" for v in verdicts):
        return "allow"
    return "unknown"


def preflight(
    conn, task_id: str, phase: str, *, actor_subject: Optional[str] = None,
    now: Optional[float] = None, pending_parent: bool = False,
) -> dict[str, Any]:
    """Run ``access_check.evaluate`` for the card's declared objects at *phase*.

    Returns ``{"phase", "verdict", "reasons", "policy_revision", "objects"}``. A card
    without a declared registry yields ``not_applicable`` at ``dispatch`` (legacy flow
    proceeds) and ``unknown`` at ``create`` / ``post_parent`` — the pure verdict function
    decides that, this helper only assembles the snapshot.
    """
    from hermes_acl.access_check import Request, evaluate

    if phase not in PHASES:
        raise ValueError(f"unknown phase {phase!r}")
    moments = float(now if now is not None else time.time())
    objects = list_objects(conn, task_id)
    revision = policy_revision()
    multi = _multi_user()
    if not objects:
        decision = evaluate(Request(phase=phase, registry_declared=False))
        return {
            "phase": phase, "verdict": decision.verdict, "reasons": [decision.reason_code],
            "policy_revision": revision, "objects": 0,
        }
    att = get_attestation(conn, task_id) or {}
    if phase == "create":
        actor = _REQUEST_BOUNDARY.get()
    elif phase == "dispatch" and actor_subject is not None:
        actor = actor_subject
    else:
        actor = _confirmed_worker_subject(conn, task_id, moments) or None
    verdicts: list[str] = []
    reasons: list[str] = []
    for obj in objects:
        decision = evaluate(Request(
            phase=phase,
            registry_declared=True,
            attestation_subject=att.get("subject"),
            attestation_source=att.get("source"),
            attestation_expires_at=att.get("expires_at"),
            attestation_policy_revision=att.get("policy_revision"),
            actor_subject=actor,
            policy_revision=revision,
            multi_user=multi is True,
            object_ref=obj.get("object_ref"),
            operation=obj.get("operation"),
            purpose=obj.get("purpose"),
            initiator_subject=obj.get("initiator_subject"),
            expires_at=obj.get("expires_at"),
            revoked=bool(obj.get("revoked")),
            pending_parent=pending_parent,
            now=moments,
            authorize=_authorize,
        ))
        verdicts.append(decision.verdict)
        reasons.append(decision.reason_code)
    return {
        "phase": phase, "verdict": _aggregate(verdicts), "reasons": reasons,
        "policy_revision": revision, "objects": len(objects),
    }


def executor_subject(conn, task_id: str) -> Optional[str]:
    """Subject the dispatcher passes to the worker tour (п. 10): the attestation subject.

    ``None`` when the card has no usable attestation — the worker then runs without
    ``HERMES_SESSION_ACTOR_ID`` and its own preflight answers ``unknown``.
    """
    att = get_attestation(conn, task_id) or {}
    subject = str(att.get("subject") or "").strip()
    revision = policy_revision()
    if (not revision or att.get("source") != SOURCE_REQUEST or not subject
            or (att.get("expires_at") or 0) <= time.time()
            or att.get("policy_revision") != revision):
        return None
    return subject
