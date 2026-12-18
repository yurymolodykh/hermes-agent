from dataclasses import replace

import pytest

from hermes_acl.access_check import Request, evaluate


@pytest.fixture
def check_request():
    return Request(
        phase="post_parent", registry_declared=True,
        attestation_subject="person/alice", attestation_source="request",
        attestation_expires_at=200, attestation_policy_revision="revision",
        actor_subject="person/alice", policy_revision="revision", multi_user=True,
        object_ref="/material", operation="copy", purpose="work",
        initiator_subject="person/alice", expires_at=200, now=100,
        authorize=lambda subject, ref, operation: True,
    )


def test_verified_request_allows_only_explicitly_authorized_object(check_request):
    assert evaluate(check_request).verdict == "allow"
    assert evaluate(replace(check_request, authorize=lambda *args: False)).verdict == "deny"
    assert evaluate(replace(check_request, authorize=lambda *args: None)).verdict == "unknown"


@pytest.mark.parametrize("changes", [
    {"attestation_subject": None}, {"attestation_source": "metadata"},
    {"attestation_expires_at": 100}, {"attestation_policy_revision": "old"},
    {"actor_subject": "person/bob"}, {"actor_subject": None},
    {"multi_user": False}, {"initiator_subject": "person/bob"},
    {"object_ref": None}, {"operation": "write"}, {"purpose": ""},
])
def test_unverified_inputs_do_not_authorize(check_request, changes):
    assert evaluate(replace(check_request, **changes)).verdict == "unknown"


def test_legacy_and_deferred_are_not_allow(check_request):
    assert evaluate(replace(check_request, registry_declared=False, phase="dispatch")).verdict == "not_applicable"
    assert evaluate(replace(check_request, phase="dispatch")).verdict == "deferred"
    assert evaluate(replace(check_request, registry_declared=False, phase="post_parent")).verdict == "unknown"
    assert evaluate(replace(check_request, now=None)).verdict == "unknown"
    pending = replace(check_request, phase="create", pending_parent=True)
    assert evaluate(pending).verdict == "deferred"
    assert evaluate(replace(pending, phase="post_parent")).verdict == "unknown"
    assert evaluate(replace(pending, phase="post_parent", pending_parent=False)).verdict == "allow"


def test_dispatch_actor_binding_is_deferred_or_mismatched(check_request):
    dispatch = replace(check_request, phase="dispatch")
    assert evaluate(replace(dispatch, actor_subject=None)).verdict == "deferred"
    assert evaluate(dispatch).verdict == "deferred"
    mismatch = evaluate(replace(dispatch, actor_subject="person/bob"))
    assert (mismatch.verdict, mismatch.reason_code) == ("unknown", "actor_mismatch")
    assert evaluate(replace(dispatch, attestation_expires_at=100)).verdict == "unknown"
    assert evaluate(replace(dispatch, attestation_policy_revision="old")).verdict == "unknown"
    assert evaluate(replace(dispatch, revoked=True)).verdict == "deny"
    assert evaluate(replace(dispatch, expires_at=100)).verdict == "deny"
    assert evaluate(replace(check_request, actor_subject=None)).verdict == "unknown"


def test_expiry_revocation_and_provider_failure(check_request):
    assert evaluate(replace(check_request, expires_at=100)).verdict == "deny"
    assert evaluate(replace(check_request, revoked=True)).verdict == "deny"
    def fail(*args):
        raise OSError("unavailable")
    assert evaluate(replace(check_request, authorize=fail)).verdict == "unknown"
