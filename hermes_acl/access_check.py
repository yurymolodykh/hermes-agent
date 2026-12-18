"""Fail-closed verdicts for an explicitly declared kanban material.

This module only evaluates a snapshot. Gathering authenticated identities, policy,
attestations and object metadata belongs to the trusted caller; input strings alone
are never evidence of authentication.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

Verdict = Literal["allow", "deny", "unknown", "deferred", "not_applicable"]


@dataclass(frozen=True)
class Request:
    phase: Literal["create", "dispatch", "post_parent"]
    registry_declared: bool
    attestation_subject: str | None = None
    attestation_source: str | None = None
    attestation_expires_at: float | None = None
    attestation_policy_revision: str | None = None
    actor_subject: str | None = None
    policy_revision: str | None = None
    multi_user: bool = False
    object_ref: str | None = None
    operation: str | None = None
    purpose: str | None = None
    initiator_subject: str | None = None
    expires_at: float | None = None
    revoked: bool = False
    pending_parent: bool = False
    now: float | None = None
    # None means policy unavailable; False is an explicit policy denial.
    authorize: Callable[[str, str, str], bool | None] | None = None


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason_code: str
    policy_revision: str | None = None


def evaluate(request: Request) -> Decision:
    """Evaluate one object; a caller must evaluate *every* declared object."""
    def result(verdict: Verdict, reason: str) -> Decision:
        return Decision(verdict, reason, request.policy_revision)

    if not request.registry_declared:
        if request.phase == "dispatch":
            return result("not_applicable", "registry_absent")
        return result("unknown", "registry_absent")
    if request.phase not in ("create", "dispatch", "post_parent"):
        return result("unknown", "invalid_phase")
    if not request.multi_user or not request.policy_revision or request.now is None:
        return result("unknown", "policy_unavailable")
    if (not request.attestation_subject or request.attestation_source != "request"
            or request.attestation_expires_at is None
            or request.attestation_expires_at <= request.now
            or request.attestation_policy_revision != request.policy_revision):
        return result("unknown", "attestation_invalid")
    if request.actor_subject and request.actor_subject != request.attestation_subject:
        return result("unknown", "actor_mismatch")
    if request.phase != "dispatch" and not request.actor_subject:
        return result("unknown", "actor_mismatch")
    if (not request.object_ref or not request.purpose
            or request.operation not in ("read", "copy")
            or request.expires_at is None
            or request.initiator_subject != request.attestation_subject):
        return result("unknown", "object_record_invalid")
    if request.revoked:
        return result("deny", "revoked")
    if request.expires_at <= request.now:
        return result("deny", "expired")
    if request.phase == "dispatch":
        return result("deferred", "authorization_deferred")
    if request.authorize is None:
        return result("unknown", "policy_unavailable")
    try:
        allowed = request.authorize(request.actor_subject, request.object_ref, request.operation)
    except Exception:
        return result("unknown", "policy_error")
    if allowed is not True:
        return result("deny" if allowed is False else "unknown", "policy_denied" if allowed is False else "policy_unavailable")
    if request.pending_parent:
        if request.phase == "create":
            return result("deferred", "awaiting_parent")
        return result("unknown", "parent_result_unavailable")
    return result("allow", "authorized")
