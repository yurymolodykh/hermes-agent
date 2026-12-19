"""One ``acl.multi_user`` read per authorization decision (t_ba9a12d0).

``hermes_cli/kanban_access_preflight._authorize`` used to read ``hermes_acl_results._multi_user``
itself and then call ``path_allowed_for_subject``, which read the flag AGAIN inside
``scoped_subject``. With sequential values True -> False the second read lifted the subject
boundary and ``_authorize`` answered ``True`` (allow) for ``/synthetic/foreign/file``.

The decision now comes from ONE read: ``hermes_acl_results.authorize_path_for_subject`` reads the
flag, binds it as the snapshot for the decision (``multi_user_snapshot``) and derives both the
subject scoping and the path check from it. Fail-closed on any unreadable state stays.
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
import hermes_acl_results as _har_mod
_REAL_PATH_ALLOWED: list = [_har_mod.path_allowed_for_subject]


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


def _card(conn, *, title="card with materials", with_attestation=True, object_ref=FOREIGN):
    tid = kb.create_task(conn, title=title, assignee="w")
    with kb.write_txn(conn):
        kap.declare_objects(conn, tid, [{
            "object_ref": object_ref, "operation": "copy", "purpose": "материалы",
            "initiator_subject": ALICE, "expires_at": int(time.time()) + 3600,
        }])
        if with_attestation:
            with kap.request_boundary(ALICE):
                kap.record_attestation(conn, tid)
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
    return tid


# --- (а) synthetic probe: sequential flag values never allow, one read per decision ---------

@pytest.mark.parametrize("sequence", [[True, False], [False, True], [True, None], [None, True]])
def test_authorize_reads_flag_once_and_never_allows_on_disagreement(sequence):
    """``patch.object(r, '_multi_user', side_effect=[True, False])`` must not reach allow."""
    import hermes_acl_results as r

    with patch.object(r, "_multi_user", side_effect=list(sequence)) as mu, \
         patch.object(r, "_is_owner", return_value=False):
        result = kap._authorize(ALICE, FOREIGN, "copy")
        assert result is not True, (sequence, result)
        assert mu.call_count == 1, f"one decision must read the flag once, got {mu.call_count}"


def test_authorize_single_snapshot_binds_boundary_for_path_check(monkeypatch):
    """Inside one decision the path check answers from the bound snapshot, not a re-read."""
    import hermes_acl_results as r

    seen = []
    real_scoped = r.scoped_subject

    def spy_scoped(subject):
        seen.append(r._POLICY_MULTI_USER.get())
        return real_scoped(subject)

    monkeypatch.setattr(r, "_is_owner", lambda subject: False)
    monkeypatch.setattr(r, "scoped_subject", spy_scoped)
    monkeypatch.setattr(r, "path_allowed_for_subject", _REAL_PATH_ALLOWED[0])

    with patch.object(r, "_multi_user", side_effect=[True, False]) as mu:
        assert kap._authorize(ALICE, FOREIGN, "copy") is False
        assert mu.call_count == 1
        assert seen == [True]  # the boundary saw the SAME snapshot, not a second read


def test_end_to_end_true_then_false_is_not_allow(env):
    """Through ``preflight``: the flag flips after the first read -> never ``allow``.

    The real path rule is used (the fixture's permissive stub is dropped), so a lifted boundary
    would answer True for the foreign path, exactly as on the defective code.
    """
    import hermes_acl_results as har

    conn, monkeypatch = env
    tid = _card(conn)

    monkeypatch.setattr(har, "path_allowed_for_subject", _REAL_PATH_ALLOWED[0])
    monkeypatch.setattr(har, "_is_owner", lambda subject: False)

    with patch.object(har, "_multi_user", side_effect=[True, False]) as mu:
        with kap.request_boundary(ALICE):
            gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] != "allow", gate
    assert mu.call_count == 1, mu.call_count


# --- (б) normal allow path with a readable policy is preserved ------------------------------

def test_readable_policy_allows_with_valid_attestation(env):
    conn, _monkeypatch = env
    tid = _card(conn)
    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "allow", gate
    assert kap.executor_subject(conn, tid) == ALICE
    assert kap.preflight(conn, tid, "dispatch", actor_subject=ALICE)["verdict"] == "deferred"


# --- (в) negative cases stay refusals --------------------------------------------------------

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

    denied = _card(conn, title="path denied")
    import hermes_acl_results as har
    _m = env[1]
    _m.setattr(har, "path_allowed_for_subject", lambda subject, target: False)
    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, denied, "create")
    assert gate["verdict"] == "deny", gate
    _m.setattr(har, "path_allowed_for_subject", lambda subject, target: True)


# --- (г) single-user mode (flag off, normal read) behaves as before --------------------------

def test_flag_off_single_user_unchanged(env):
    _conn, monkeypatch = env
    import hermes_acl_results as har

    monkeypatch.setattr(har, "_multi_user", lambda: False)
    assert har.scoped_subject(ALICE) is False
    assert har.path_allowed_for_subject(ALICE, FOREIGN) is True
    assert har.card_verdict(ALICE, type("T", (), {"created_by": BOB, "assignee": None})()) == "unscoped"


def test_flag_off_preflight_stays_unknown(env):
    """An explicit OFF is policy-unavailable for the preflight, never allow."""
    conn, monkeypatch = env
    import hermes_acl_results as har

    monkeypatch.setattr(har, "_multi_user", lambda: False)
    tid = _card(conn)
    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "unknown", gate


# --- (д) read error on either side stays fail-closed ----------------------------------------

@pytest.mark.parametrize("value", [None, "boom"])
def test_unreadable_or_raising_flag_is_fail_closed(env, value):
    conn, monkeypatch = env
    import hermes_acl_results as har

    if value == "boom":
        def _raise():
            raise RuntimeError("config store unreadable")
        monkeypatch.setattr(har, "_multi_user", _raise)
    else:
        monkeypatch.setattr(har, "_multi_user", lambda: None)
    tid = _card(conn)
    with kap.request_boundary(ALICE):
        gate = kap.preflight(conn, tid, "create")
    assert gate["verdict"] == "unknown", gate
    assert "policy_unavailable" in gate["reasons"], gate


def test_authorize_returns_none_when_results_reader_raises():
    import hermes_acl_results as har

    def _raise():
        raise RuntimeError("boom")

    with patch.object(har, "_multi_user", _raise):
        assert kap._authorize(ALICE, FOREIGN, "copy") is None
