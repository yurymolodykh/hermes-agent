"""Acceptance tests for the kanban access preflight (t_c03cde04, contract пп. 1–15).

Isolated kanban DB per test (tmp HERMES_HOME). Covers:

* legacy path — flag off or card without a declared object registry: ``not_applicable``,
  the card is dispatched exactly as before;
* fail-closed — ``unknown`` / ``deny`` park the card as ``needs_input`` with an
  ``access_preflight_refused`` event and no executor is handed the card;
* ``allow`` — only with a valid attestation, matching actor subject, same policy
  revision and a non-expired object;
* the attestation is written ONLY on the confirmed request boundary (``request_boundary``
  context bound by the HTTP surface): a worker tour, a CLI call or a bare
  ``create_task(attestation_subject=...)`` cannot write one, a CLI preflight with no
  actor never reaches ``allow``, and ``created_by`` is never an attestation.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from hermes_cli import kanban_access_preflight as kap
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

ALICE = "person/alice"
BOB = "person/bob"
OBJ = "/srv/materials/report.txt"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated board + preflight ON, multi-user ON, permissive path rule."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SESSION_ACTOR_ID", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    monkeypatch.setattr(kap, "enabled", lambda: True)
    monkeypatch.setattr(kap, "_caller_subject", lambda: "")
    monkeypatch.setattr(kap, "_multi_user", lambda: True)
    monkeypatch.setattr(kap, "policy_revision", lambda: "rev-1")
    import hermes_acl_results as har
    monkeypatch.setattr(har, "path_allowed_for_subject", lambda subject, target: True)
    conn = kbc.connect()
    yield conn
    conn.close()


def _ready(conn, task_id):
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (task_id,))
    return task_id


def _attest(conn, task_id, subject=ALICE, **kwargs):
    """Write an attestation the way the confirmed HTTP boundary does it."""
    with kap.request_boundary(subject), kb.write_txn(conn):
        return kap.record_attestation(conn, task_id, subject, **kwargs)


def _declared_card(conn, *, title="card with materials", expires_at=None, revoked=False):
    tid = kb.create_task(conn, title=title, assignee="03-software-engineer")
    now = int(time.time())
    with kb.write_txn(conn):
        kap.declare_objects(conn, tid, [{
            "object_ref": OBJ, "operation": "copy", "purpose": "материалы задания",
            "initiator_subject": ALICE, "expires_at": expires_at or now + 3600, "revoked": revoked,
        }])
    return _ready(conn, tid)


def _events(conn, task_id, kind):
    rows = conn.execute(
        "SELECT payload FROM task_events WHERE task_id=? AND kind=? ORDER BY id", (task_id, kind)
    ).fetchall()
    return [kb._json_or(r[0]) for r in rows]


# --- legacy / not_applicable ------------------------------------------------

def test_flag_off_creates_and_claims_as_before(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SESSION_ACTOR_ID", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    monkeypatch.setattr(kap, "enabled", lambda: False)
    c = kbc.connect()
    try:
        tid = kb.create_task(c, title="обычная карточка", assignee="w", access_objects=[{
            "object_ref": OBJ, "operation": "read", "purpose": "x", "initiator_subject": ALICE,
        }])
        assert kap.get_attestation(c, tid) is None
        assert kap.list_objects(c, tid) == []
        assert _events(c, tid, "access_preflight") == []
        _ready(c, tid)
        assert kb.claim_task(c, tid, claimer="w") is not None
    finally:
        c.close()


def test_not_applicable_without_registry(env):
    conn = env
    tid = _ready(conn, kb.create_task(conn, title="без реестра", assignee="w"))
    assert kap.preflight(conn, tid, "dispatch")["verdict"] == "not_applicable"
    claimed = kb.claim_task(conn, tid, claimer="w")
    assert claimed is not None and claimed.status == "running"
    assert _events(conn, tid, "access_preflight_refused") == []


def test_create_phase_without_registry_is_unknown_not_applicable(env):
    conn = env
    tid = kb.create_task(conn, title="x", assignee="w")
    assert kap.preflight(conn, tid, "create")["verdict"] == "unknown"
    assert kap.preflight(conn, tid, "post_parent")["verdict"] == "unknown"


# --- fail closed: unknown / deny --------------------------------------------

def test_dispatch_unknown_without_attestation_parks_card(env):
    conn = env
    tid = _declared_card(conn)
    assert kb.claim_task(conn, tid, claimer="w") is None
    row = conn.execute("SELECT status, block_kind FROM tasks WHERE id=?", (tid,)).fetchone()
    assert (row[0], row[1]) == ("blocked", "needs_input")
    refused = _events(conn, tid, "access_preflight_refused")
    assert refused and refused[0]["verdict"] == "unknown"
    assert "attestation" in refused[0]["reasons"][0]


def test_expired_attestation_unknown(env):
    conn = env
    tid = _declared_card(conn)
    now = int(time.time())
    _attest(conn, tid, now=now - kap.ATTESTATION_TTL_SECONDS - 60)
    verdict = kap.preflight(conn, tid, "dispatch", actor_subject=ALICE, now=now)
    assert verdict["verdict"] == "unknown"


def test_subject_mismatch_unknown(env):
    conn = env
    tid = _declared_card(conn)
    _attest(conn, tid)
    verdict = kap.preflight(conn, tid, "dispatch", actor_subject=BOB)
    assert verdict["verdict"] == "unknown"
    assert any("actor" in r or "subject" in r for r in verdict["reasons"])


def test_policy_revision_change_unknown(env, monkeypatch):
    conn = env
    tid = _declared_card(conn)
    _attest(conn, tid, policy_revision_value="rev-old")
    verdict = kap.preflight(conn, tid, "dispatch", actor_subject=ALICE)
    assert verdict["verdict"] == "unknown"


def test_expired_object_deny_parks_card(env):
    conn = env
    tid = _declared_card(conn, expires_at=int(time.time()) - 10)
    _attest(conn, tid)
    assert kb.claim_task(conn, tid, claimer="w") is None
    refused = _events(conn, tid, "access_preflight_refused")
    assert refused and refused[0]["verdict"] == "deny"


def test_revoked_object_deny(env):
    conn = env
    tid = _declared_card(conn, revoked=True)
    _attest(conn, tid)
    assert kap.preflight(conn, tid, "dispatch", actor_subject=ALICE)["verdict"] == "deny"


# --- allow only with valid attestation + matching subject -------------------

def test_allow_with_valid_attestation(env):
    conn = env
    tid = _declared_card(conn)
    _attest(conn, tid)
    gate = kap.preflight(conn, tid, "dispatch", actor_subject=ALICE)
    assert gate["verdict"] == "allow", gate
    claimed = kb.claim_task(conn, tid, claimer="w")
    # the claim (dispatcher/manual start) resolves the executor subject per п. 10
    assert claimed is not None and claimed.status == "running"
    assert kap.executor_subject(conn, tid) == ALICE


def test_post_parent_phase_allows_after_parent_done(env):
    conn = env
    parent = _ready(conn, kb.create_task(conn, title="parent", assignee="w"))
    assert kb.claim_task(conn, parent, claimer="w") is not None
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='done' WHERE id=?", (parent,))
    tid = kb.create_task(conn, title="child", assignee="w", parents=[parent])
    with kb.write_txn(conn):
        kap.declare_objects(conn, tid, [{
            "object_ref": OBJ, "operation": "read", "purpose": "результат предшественника",
            "initiator_subject": ALICE, "expires_at": int(time.time()) + 3600,
        }])
    _ready(conn, tid)
    _attest(conn, tid)
    assert kap.preflight(conn, tid, "post_parent", actor_subject=ALICE)["verdict"] == "allow"
    assert kb.claim_task(conn, tid, claimer="w") is not None


# --- the attestation boundary (п. 8 / п. 14) --------------------------------

def test_attestation_refused_from_worker_turn(env, monkeypatch):
    conn = env
    tid = kb.create_task(conn, title="x", assignee="w")
    monkeypatch.setattr(kap, "_caller_subject", lambda: ALICE)
    with pytest.raises(PermissionError):
        with kap.request_boundary(ALICE), kb.write_txn(conn):
            kap.record_attestation(conn, tid, ALICE)
    assert kap.get_attestation(conn, tid) is None


def test_attestation_refused_without_request_boundary(env):
    """A bare CLI/script call (no confirmed request context) cannot write an attestation."""
    conn = env
    tid = kb.create_task(conn, title="x", assignee="w")
    with pytest.raises(PermissionError):
        with kb.write_txn(conn):
            kap.record_attestation(conn, tid, ALICE)
    assert kap.get_attestation(conn, tid) is None


def test_attestation_refused_for_other_bound_subject(env):
    conn = env
    tid = kb.create_task(conn, title="x", assignee="w")
    with pytest.raises(PermissionError):
        with kap.request_boundary(BOB), kb.write_txn(conn):
            kap.record_attestation(conn, tid, ALICE)
    assert kap.get_attestation(conn, tid) is None


def test_attestation_requires_subject(env):
    conn = env
    tid = kb.create_task(conn, title="x", assignee="w")
    with pytest.raises(ValueError):
        with kb.write_txn(conn):
            kap.record_attestation(conn, tid, "   ")


def test_cli_preflight_without_actor_never_allows(env):
    """Even with a valid attestation on the card, a CLI call with no actor gets unknown."""
    conn = env
    tid = _declared_card(conn)
    _attest(conn, tid)
    gate = kap.preflight(conn, tid, "dispatch")  # no actor_subject, no worker-turn actor
    assert gate["verdict"] == "unknown", gate


def test_created_by_is_not_an_attestation(env):
    conn = env
    tid = kb.create_task(conn, title="x", assignee="w", created_by=ALICE)
    assert kap.get_attestation(conn, tid) is None
    assert kap.preflight(conn, tid, "dispatch")["verdict"] == "not_applicable"


# --- create path ------------------------------------------------------------

def test_create_with_registry_and_attestation_allows_and_records(env):
    conn = env
    with kap.request_boundary(ALICE):
        tid = kb.create_task(
            conn, title="карточка с материалами", assignee="w",
            attestation_subject=ALICE,
            access_objects=[{
                "object_ref": OBJ, "operation": "copy", "purpose": "материалы",
                "initiator_subject": ALICE, "expires_at": int(time.time()) + 3600,
            }],
        )
    att = kap.get_attestation(conn, tid)
    assert att and att["subject"] == ALICE and att["source"] == "request"
    events = _events(conn, tid, "access_preflight")
    assert events and events[0]["phase"] == "create" and events[0]["verdict"] == "allow"


def test_create_with_attestation_subject_outside_boundary_is_refused(env):
    """The public create_task(attestation_subject=...) is not a way around the boundary."""
    conn = env
    with pytest.raises(PermissionError):
        kb.create_task(
            conn, title="карточка вне границы запроса", assignee="w",
            attestation_subject=ALICE,
            access_objects=[{
                "object_ref": OBJ, "operation": "copy", "purpose": "материалы",
                "initiator_subject": ALICE, "expires_at": int(time.time()) + 3600,
            }],
        )
    assert conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE title LIKE 'карточка вне границы%'"
    ).fetchone()[0] == 0


def test_create_with_registry_without_attestation_is_refused(env):
    conn = env
    with pytest.raises(ValueError):
        kb.create_task(
            conn, title="карточка с материалами без аттестации", assignee="w",
            access_objects=[{
                "object_ref": OBJ, "operation": "copy", "purpose": "материалы",
                "initiator_subject": ALICE, "expires_at": int(time.time()) + 3600,
            }],
        )
    assert conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE title LIKE 'карточка с материалами без%'"
    ).fetchone()[0] == 0


def test_create_with_pending_parent_defers_then_claims(env):
    conn = env
    parent = _ready(conn, kb.create_task(conn, title="open parent", assignee="w"))
    with kap.request_boundary(ALICE):
        tid = kb.create_task(
            conn, title="child with materials", assignee="w", parents=[parent],
            attestation_subject=ALICE,
            access_objects=[{
                "object_ref": OBJ, "operation": "read", "purpose": "материалы",
                "initiator_subject": ALICE, "expires_at": int(time.time()) + 3600,
            }],
        )
    events = _events(conn, tid, "access_preflight")
    assert events and events[0]["verdict"] == "deferred"
    assert kb.get_task(conn, tid).status == "todo"


# --- policy revision helper -------------------------------------------------

def test_policy_revision_is_stable_and_moves_with_acl(monkeypatch):
    import hermes_cli.config as cfgmod

    monkeypatch.setattr(cfgmod, "load_config", lambda: {"acl": {"multi_user": True, "x": 1}})
    rev_a = kap.policy_revision()
    assert rev_a == kap.policy_revision()
    monkeypatch.setattr(cfgmod, "load_config", lambda: {"acl": {"multi_user": True, "x": 2}})
    assert kap.policy_revision() != rev_a
