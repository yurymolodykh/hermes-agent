"""Fail-closed behaviour when the ACL policy itself cannot be read (t_d9bc4fa1).

``policy_revision()`` used to substitute ``acl={}`` on a ``load_config()`` failure and
hash that empty policy. An attestation stamped during one failed read then equalled the
"revision" of the next failed read, so a policy error could be mistaken for a valid
revision and reach ``allow`` with a permissive provider. The unreadable policy is now
``None`` (``policy_unavailable``) — no revision, no attestation, no authorization —
while the normal allow path and the negative cases stay exactly as before.

Isolated kanban DB per test (tmp HERMES_HOME); this file never patches
``policy_revision`` itself — it exercises the real config read against a patched
``hermes_cli.config.load_config``.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_access_preflight as kap
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

ALICE = "person/alice"
BOB = "person/bob"
OBJ = "/srv/materials/report.txt"


def _empty_policy_revision() -> str:
    """The revision the old fail-open code returned on a failed ``load_config()``."""
    canonical = json.dumps({"acl": {}}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated board, preflight ON, multi-user ON, permissive provider, readable policy."""
    import hermes_acl_results as har
    import hermes_cli.config as cfgmod

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SESSION_ACTOR_ID", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    monkeypatch.setattr(kap, "enabled", lambda: True)
    monkeypatch.setattr(kap, "_caller_subject", lambda: "")
    monkeypatch.setattr(kap, "_multi_user", lambda: True)
    monkeypatch.setattr(har, "_multi_user", lambda: True)
    monkeypatch.setattr(har, "path_allowed_for_subject", lambda subject, target: True)
    monkeypatch.setattr(cfgmod, "load_config", lambda: {"acl": {"multi_user": True}})
    conn = kbc.connect()
    yield conn, monkeypatch
    conn.close()


def _card(conn, *, title="card with materials", expires_at=None, revoked=False,
          with_attestation=True, attestation_revision=None):
    """Ready card with one declared object and (optionally) a request attestation."""
    tid = kb.create_task(conn, title=title, assignee="w")
    with kb.write_txn(conn):
        kap.declare_objects(conn, tid, [{
            "object_ref": OBJ, "operation": "copy", "purpose": "материалы",
            "initiator_subject": ALICE,
            "expires_at": expires_at or int(time.time()) + 3600,
            "revoked": revoked,
        }])
        if with_attestation:
            with kap.request_boundary(ALICE):
                kap.record_attestation(
                    conn, tid, policy_revision_value=attestation_revision
                )
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    return tid


def _break_policy_read(monkeypatch: pytest.MonkeyPatch, exc_class: type[Exception] = RuntimeError):
    import hermes_cli.config as cfgmod

    def _boom():
        raise exc_class("config store unreadable")

    monkeypatch.setattr(cfgmod, "load_config", _boom)


def _events(conn, task_id, kind):
    rows = conn.execute(
        "SELECT payload FROM task_events WHERE task_id=? AND kind=? ORDER BY id",
        (task_id, kind),
    ).fetchall()
    return [kb._json_or(r[0]) for r in rows]


# --- (а) synthetic probe: unreadable policy is never a valid revision --------

def test_policy_unavailable_fails_closed_despite_matching_fallback_revision(env):
    """t_a7567d81 probe: failed read + attestation under the old empty-policy hash + allowing
    provider must NOT authorize (was verdict == 'allow')."""
    conn, monkeypatch = env
    fallback = _empty_policy_revision()
    tid = _card(conn, attestation_revision=fallback)
    _break_policy_read(monkeypatch)

    assert kap.policy_revision() is None

    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "unknown", gate
    assert gate["policy_revision"] is None
    assert "policy_unavailable" in gate["reasons"]

    with kap.request_boundary(ALICE):
        gate_post = kap.preflight(conn, tid, "post_parent")
    assert gate_post["verdict"] != "allow", gate_post


def test_policy_unavailable_refuses_attestation_and_worker_identity(env):
    conn, monkeypatch = env
    tid = _card(conn, with_attestation=False)
    _break_policy_read(monkeypatch)

    with kap.request_boundary(ALICE):
        with pytest.raises(kap.PolicyUnavailable):
            kap.record_attestation(conn, tid)
    assert kap.get_attestation(conn, tid) is None

    # a valid attestation stamped under a good policy is unusable while policy is unreadable
    import hermes_cli.config as cfgmod
    monkeypatch.setattr(cfgmod, "load_config", lambda: {"acl": {"multi_user": True}})
    tid2 = _card(conn, title="second card", with_attestation=True)
    assert kap.executor_subject(conn, tid2) == ALICE
    _break_policy_read(monkeypatch, OSError)
    assert kap.executor_subject(conn, tid2) is None
    assert kap.preflight(conn, tid2, "dispatch", actor_subject=ALICE)["verdict"] == "unknown"


def test_claim_with_unreadable_policy_parks_instead_of_running(env):
    conn, monkeypatch = env
    tid = _card(conn, attestation_revision=_empty_policy_revision())
    _break_policy_read(monkeypatch)
    assert kb.claim_task(conn, tid, claimer="w") is None
    row = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row[0] == "blocked"
    refused = _events(conn, tid, "access_preflight_refused")
    assert refused and refused[0]["verdict"] == "unknown"


def test_dispatch_unknown_when_policy_unreadable_parks_on_claim(env):
    conn, monkeypatch = env
    tid = _card(conn, with_attestation=True)
    _break_policy_read(monkeypatch)
    assert kb.claim_task(conn, tid, claimer="w") is None
    refused = _events(conn, tid, "access_preflight_refused")
    assert refused and refused[0]["verdict"] == "unknown"
    assert "policy_unavailable" in refused[0]["reasons"]


def test_create_task_refuses_when_policy_unreadable(env):
    """A card with declared materials is not created while the policy cannot be read."""
    conn, monkeypatch = env
    _break_policy_read(monkeypatch)
    with pytest.raises(kap.PolicyUnavailable):
        with kap.request_boundary(ALICE):
            kb.create_task(conn, title="no policy", assignee="w", access_objects=[{
                "object_ref": OBJ, "operation": "read", "purpose": "p",
                "initiator_subject": ALICE, "expires_at": int(time.time()) + 600,
            }])
    assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM kanban_identity_attestations").fetchone()[0] == 0


# --- (б) normal allow path with a readable policy is preserved ----------------

def test_readable_policy_allows_with_valid_attestation(env):
    conn, _monkeypatch = env
    tid = _card(conn)
    revision = kap.policy_revision()
    assert isinstance(revision, str) and len(revision) == 64
    att = kap.get_attestation(conn, tid) or {}
    assert att["policy_revision"] == revision
    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "allow", gate
    assert kap.executor_subject(conn, tid) == ALICE
    assert kap.preflight(conn, tid, "dispatch", actor_subject=ALICE)["verdict"] == "deferred"
    assert kb.claim_task(conn, tid, claimer="w") is not None


# --- (в) negative cases stay refusals with a readable policy ------------------

def test_negative_cases_stay_refused(env):
    conn, _monkeypatch = env

    no_att = _card(conn, title="no attestation", with_attestation=False)
    assert kap.preflight(conn, no_att, "dispatch", actor_subject=ALICE)["verdict"] == "unknown"

    foreign = _card(conn, title="foreign revision", attestation_revision="rev-old")
    assert kap.preflight(conn, foreign, "dispatch", actor_subject=ALICE)["verdict"] == "unknown"
    assert kap.executor_subject(conn, foreign) is None

    revoked = _card(conn, title="revoked", revoked=True)
    assert kap.preflight(conn, revoked, "dispatch", actor_subject=ALICE)["verdict"] == "deny"

    expired = _card(conn, title="expired", expires_at=int(time.time()) - 10)
    assert kap.preflight(conn, expired, "dispatch", actor_subject=ALICE)["verdict"] == "deny"

    wrong_actor = _card(conn, title="wrong actor")
    assert kap.preflight(conn, wrong_actor, "dispatch", actor_subject=BOB)["verdict"] == "unknown"


def test_flag_off_uses_legacy_claim_path(env):
    conn, monkeypatch = env
    monkeypatch.setattr(kap, "enabled", lambda: False)
    tid = _card(conn, with_attestation=False)
    claimed = kb.claim_task(conn, tid, claimer="w")
    assert claimed is not None and claimed.status == "running"
    assert _events(conn, tid, "access_preflight_refused") == []
