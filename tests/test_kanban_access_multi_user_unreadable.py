"""Fail-closed when ``acl.multi_user`` itself cannot be read (t_9fbf5f71).

``hermes_cli/kanban_access_preflight._multi_user`` and
``hermes_acl_results._multi_user`` read the person-level switch independently. Both used
to answer ``False`` on a read error, and ``False`` means "single-user mode": no subject
boundary at all. ``scoped_subject`` / ``path_allowed_for_subject`` then treated EVERY
subject as unrestricted, and the preflight callback could not tell that permissive answer
from a real policy decision — a read error became ``allow``/``authorized``.

The flag is now read as a tri-state (``True`` / ``False`` / ``None`` = unreadable): an
unreadable flag is a policy that is UNAVAILABLE (fail-closed: ``unknown`` / refusal), never
"single-user mode". The historical probe (preflight sees the flag ON while the ACL results
reader reports OFF) must not reach ``allow`` either: the two readers disagreeing about one
policy flag is an unreadable read on one side.

Isolated kanban DB per test (tmp HERMES_HOME).
"""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest

from hermes_cli import kanban_access_preflight as kap
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

ALICE = "person/alice"
BOB = "person/bob"
FOREIGN = "/synthetic/foreign/file"
_REAL_PATH_ALLOWED: list = [None]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated board, preflight ON, multi-user ON, permissive path provider."""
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
    _REAL_PATH_ALLOWED[0] = har.path_allowed_for_subject
    monkeypatch.setattr(har, "path_allowed_for_subject", lambda subject, target: True)
    monkeypatch.setattr(cfgmod, "load_config", lambda: {"acl": {"multi_user": True}})
    conn = kbc.connect()
    yield conn, monkeypatch
    conn.close()


def _card(conn, *, title="card with materials", with_attestation=True):
    tid = kb.create_task(conn, title=title, assignee="w")
    with kb.write_txn(conn):
        kap.declare_objects(conn, tid, [{
            "object_ref": FOREIGN, "operation": "copy", "purpose": "материалы",
            "initiator_subject": ALICE, "expires_at": int(time.time()) + 3600,
        }])
        if with_attestation:
            with kap.request_boundary(ALICE):
                kap.record_attestation(conn, tid)
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    return tid


# --- (а) synthetic probe of executor t_a7567d81: an unreadable flag is never allow ---

def test_second_reader_off_is_not_allow(env):
    """The block from t_a7567d81: preflight sees the flag ON, the ACL boundary reads it OFF.

    On the old code ``path_allowed_for_subject`` treated the subject as unscoped and allowed
    ``/synthetic/foreign/file`` -> verdict 'allow' / reason 'authorized'. Now the disagreement
    is policy-unavailable, never a permission.
    """
    conn, monkeypatch = env
    tid = _card(conn)
    monkeypatch.setattr(kap, "_multi_user", lambda: True)
    monkeypatch.setattr("hermes_acl_results._multi_user", lambda: False)

    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "unknown", gate
    assert "policy_unavailable" in gate["reasons"], gate


def test_second_reader_unreadable_is_not_allow(env):
    conn, monkeypatch = env
    tid = _card(conn)
    monkeypatch.setattr(kap, "_multi_user", lambda: True)
    monkeypatch.setattr("hermes_acl_results._multi_user", lambda: None)

    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "unknown", gate


def test_first_reader_unreadable_is_not_allow(env):
    conn, monkeypatch = env
    tid = _card(conn)
    monkeypatch.setattr(kap, "_multi_user", lambda: None)

    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "unknown", gate
    assert "policy_unavailable" in gate["reasons"], gate


def test_unreadable_flag_leaves_subject_scoped(env, monkeypatch):
    """Scoped is the fail-closed default: an unreadable flag must not lift the boundary."""
    import hermes_acl_results as har

    monkeypatch.setattr(har, "_multi_user", lambda: None)
    monkeypatch.setattr(har, "path_allowed_for_subject", _REAL_PATH_ALLOWED[0])
    assert har.scoped_subject(ALICE) is True
    assert har.path_allowed_for_subject(ALICE, FOREIGN) is False
    assert har.card_verdict(ALICE, type("T", (), {"created_by": BOB, "assignee": None})()) == "foreign"


def test_unreadable_identity_reader_returns_none(monkeypatch):
    """``multi_user_state`` reports None (not False) when the config layer raises."""
    import hermes_acl_identity as hi
    import hermes_cli.config as cfgmod

    def _boom(*_a, **_kw):
        raise RuntimeError("config store unreadable")

    monkeypatch.setattr(cfgmod, "load_config", _boom)
    monkeypatch.setattr("hermes_acl_scope._user_layer_flag", lambda *a, **k: None)
    assert hi.multi_user_state() is None
    # the bool form stays conservative, never turning identity ON
    assert hi.multi_user_enabled() is False


# --- (б) normal allow path with a readable policy is preserved ----------------

def test_readable_policy_allows_with_valid_attestation(env):
    conn, _monkeypatch = env
    tid = _card(conn)
    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "allow", gate
    assert kap.executor_subject(conn, tid) == ALICE
    assert kap.preflight(conn, tid, "dispatch", actor_subject=ALICE)["verdict"] == "deferred"
    assert kb.claim_task(conn, tid, claimer="w") is not None


# --- (в) negative cases stay refusals ----------------------------------------

def test_negative_cases_stay_refused(env):
    conn, _monkeypatch = env

    no_att = _card(conn, title="no attestation", with_attestation=False)
    assert kap.preflight(conn, no_att, "dispatch", actor_subject=ALICE)["verdict"] == "unknown"

    foreign = _card(conn, title="foreign revision")
    with kb.write_txn(conn):
        conn.execute("UPDATE kanban_identity_attestations SET policy_revision='rev-old' WHERE task_id=?",
                     (foreign,))
    assert kap.preflight(conn, foreign, "dispatch", actor_subject=ALICE)["verdict"] == "unknown"

    revoked = _card(conn, title="revoked")
    with kb.write_txn(conn):
        conn.execute("UPDATE kanban_task_access_objects SET revoked=1 WHERE task_id=?", (revoked,))
    assert kap.preflight(conn, revoked, "dispatch", actor_subject=ALICE)["verdict"] == "deny"

    wrong_actor = _card(conn, title="wrong actor")
    assert kap.preflight(conn, wrong_actor, "dispatch", actor_subject=BOB)["verdict"] == "unknown"


# --- (г) single-user mode (flag off, normal read) behaves as before ----------

def test_flag_off_single_user_unchanged(env, monkeypatch):
    conn, _monkeypatch = env
    monkeypatch.setattr(kap, "enabled", lambda: False)
    tid = _card(conn, with_attestation=False)
    claimed = kb.claim_task(conn, tid, claimer="w")
    assert claimed is not None and claimed.status == "running"


def test_flag_off_scoped_subject_is_false(env, monkeypatch):
    """An explicit, readable OFF stays single-user: no boundary, exactly as before."""
    import hermes_acl_results as har

    monkeypatch.setattr(har, "_multi_user", lambda: False)
    assert har.scoped_subject(ALICE) is False
    assert har.path_allowed_for_subject(ALICE, FOREIGN) is True
