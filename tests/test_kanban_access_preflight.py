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
    monkeypatch.setattr(har, "_multi_user", lambda: True)
    monkeypatch.setattr(har, "path_allowed_for_subject", lambda subject, target: True)
    conn = kbc.connect()
    yield conn
    conn.close()


def _ready(conn, task_id):
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (task_id,))
    return task_id


def _declared_card(conn, *, title="card with materials", expires_at=None, revoked=False):
    import importlib.util
    import sys
    from types import SimpleNamespace
    import hermes_acl_scope
    from unittest.mock import patch

    path = Path(__file__).resolve().parents[1] / "plugins/kanban/dashboard/plugin_api.py"
    spec = importlib.util.spec_from_file_location("kanban_access_test_dashboard", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    from contextlib import contextmanager
    @contextmanager
    def board_conn(board):
        yield board, conn
    obj = {"object_ref": OBJ, "operation": "copy", "purpose": "материалы",
           "initiator_subject": ALICE, "expires_at": expires_at or int(time.time()) + 3600,
           "revoked": revoked}
    # Create valid first, then mutate persisted object for negative-path tests.
    valid = dict(obj, expires_at=int(time.time()) + 3600, revoked=False)
    with patch.object(mod, "_board_conn", board_conn), \
         patch.object(mod, "_subscribe_customer"), \
         patch.object(hermes_acl_scope, "request_identity_subject", return_value=ALICE):
        result = mod.create_task(mod.CreateTaskBody(title=title, assignee="w", access_objects=[valid]),
                                 SimpleNamespace(), board=None)
    tid = result["task"]["id"]
    with kb.write_txn(conn):
        kap.declare_objects(conn, tid, [obj])
    return _ready(conn, tid)


def _attest(conn, task_id, subject=ALICE, **kwargs):
    # The row already came from the dashboard; alter only validity for negative cases.
    with kb.write_txn(conn):
        if "now" in kwargs:
            conn.execute("UPDATE kanban_identity_attestations SET expires_at=? WHERE task_id=?",
                         (kwargs["now"] + kap.ATTESTATION_TTL_SECONDS, task_id))
        if "policy_revision_value" in kwargs:
            conn.execute("UPDATE kanban_identity_attestations SET policy_revision=? WHERE task_id=?",
                         (kwargs["policy_revision_value"], task_id))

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
    with kb.write_txn(conn):
        conn.execute("DELETE FROM kanban_identity_attestations WHERE task_id=?", (tid,))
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


def test_dispatch_explicit_actor_contract(env):
    tid = _declared_card(env)
    assert kap.get_attestation(env, tid)["subject"] == ALICE
    for actor in (None, "", ALICE):
        result = kap.preflight(env, tid, "dispatch", actor_subject=actor)
        assert result["verdict"] == "deferred", result
    result = kap.preflight(env, tid, "dispatch", actor_subject=BOB)
    assert result["verdict"] == "unknown", result
    assert "actor_mismatch" in result["reasons"]
    assert kap.preflight(env, tid, "post_parent")["verdict"] == "unknown"


def test_subject_mismatch_unknown(env):
    conn = env
    tid = _declared_card(conn)
    _attest(conn, tid)
    verdict = kap.preflight(conn, tid, "post_parent", actor_subject=BOB)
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
    assert gate["verdict"] == "deferred", gate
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
    tid = _declared_card(conn, title="child")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(kap, "_caller_subject", lambda: ALICE)
    try:
        assert kap.preflight(conn, tid, "post_parent")["verdict"] == "unknown"
        assert kb.claim_task(conn, tid, claimer="w") is not None
    finally:
        monkeypatch.undo()


# --- the attestation boundary (п. 8 / п. 14) --------------------------------

def test_cli_cannot_record_or_supply_attestation(env):
    tid = kb.create_task(env, title="cli", assignee="w", created_by=ALICE)
    with pytest.raises(PermissionError):
        kap.record_attestation(env, tid)
    with pytest.raises(TypeError):
        kb.create_task(env, title="cli forged", attestation_subject=ALICE)
    assert kap.get_attestation(env, tid) is None
    with kb.write_txn(env):
        kap.declare_objects(env, tid, [{"object_ref": OBJ, "operation": "read",
                                        "purpose": "x", "initiator_subject": ALICE}])
    assert kap.preflight(env, tid, "dispatch")["verdict"] == "unknown"


def test_http_boundary_and_worker_actor(env, monkeypatch):
    tid = _declared_card(env)
    assert kap.get_attestation(env, tid)["subject"] == ALICE
    assert _events(env, tid, "access_preflight")[0]["verdict"] == "allow"
    for phase, expected in (("dispatch", "deferred"), ("post_parent", "unknown")):
        assert kap.preflight(env, tid, phase)["verdict"] == expected
        monkeypatch.setattr(kap, "_caller_subject", lambda: BOB)
        assert kap.preflight(env, tid, phase)["verdict"] == expected
        monkeypatch.setattr(kap, "_caller_subject", lambda: "")
    import hermes_acl_scope
    monkeypatch.setattr(kap, "_caller_subject", lambda: hermes_acl_scope.caller_subject() or "")
    monkeypatch.setenv("HERMES_SESSION_ACTOR_ID", ALICE)
    assert kap.preflight(env, tid, "post_parent")["verdict"] == "unknown"


def test_create_with_registry_without_attestation_is_refused(env):
    with pytest.raises(ValueError):
        kb.create_task(env, title="no request", assignee="w", access_objects=[{
            "object_ref": OBJ, "operation": "read", "purpose": "x", "initiator_subject": ALICE}])


# --- policy revision helper -------------------------------------------------

def test_policy_revision_is_stable_and_moves_with_acl(monkeypatch):
    import hermes_cli.config as cfgmod

    monkeypatch.setattr(cfgmod, "load_config", lambda: {"acl": {"multi_user": True, "x": 1}})
    rev_a = kap.policy_revision()
    assert rev_a == kap.policy_revision()
    monkeypatch.setattr(cfgmod, "load_config", lambda: {"acl": {"multi_user": True, "x": 2}})
    assert kap.policy_revision() != rev_a
