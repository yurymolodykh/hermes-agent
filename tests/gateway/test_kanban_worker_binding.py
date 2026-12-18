"""Managed kanban worker receives identity only through its live run binding."""
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from gateway import session_kanban
from hermes_cli import kanban_access_preflight as access
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(home))
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    monkeypatch.delenv('HERMES_KANBAN_BOARD', raising=False)
    monkeypatch.delenv('HERMES_SESSION_ACTOR_ID', raising=False)
    monkeypatch.delenv('HERMES_KANBAN_RUN_NONCE', raising=False)
    monkeypatch.setattr(access, 'enabled', lambda: True)
    monkeypatch.setattr(access, '_multi_user', lambda: True)
    monkeypatch.setattr(access, 'policy_revision', lambda: 'revision')
    monkeypatch.setattr(access, '_authorize', lambda *args: True)
    import hermes_acl_scope
    monkeypatch.setattr(access, '_caller_subject', lambda: hermes_acl_scope.caller_subject() or '')
    monkeypatch.setattr(session_kanban, '_watch_submitter', lambda *args: None)
    monkeypatch.chdir(tmp_path)
    kb.init_db()
    conn = kbc.connect()
    yield conn, tmp_path
    conn.close()


def make_frame(conn, tmp_path, attest=True):
    tid = kb.create_task(conn, title='worker', assignee='worker', max_runtime_seconds=600)
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (tid,))
        access.declare_objects(conn, tid, [{'object_ref': '/material', 'operation': 'read',
            'purpose': 'work', 'initiator_subject': 'person/alice', 'expires_at': int(time.time()) + 600}])
        if attest:
            with access.request_boundary('person/alice'):
                access.record_attestation(conn, tid)
    if not attest:
        # Claim first with a valid attestation, then remove it before worker binding.
        with kb.write_txn(conn), access.request_boundary('person/alice'):
            access.record_attestation(conn, tid)
    task = kb.claim_task(conn, tid, claimer='worker')
    assert task is not None
    if not attest:
        with kb.write_txn(conn):
            conn.execute('DELETE FROM kanban_identity_attestations WHERE task_id=?', (tid,))
    context = dict(task_id=tid, board='default', db=conn.execute('PRAGMA database_list').fetchone()[2],
                   run_id=task.current_run_id, claim_lock=task.claim_lock, workspace=str(tmp_path),
                   workspaces_root=str(tmp_path), profile='worker', branch=None, tenant=None,
                   goal_mode=False, max_runtime_seconds=600)
    return {'policy': {'source': 'kanban', 'kanban_json': json.dumps(context)}}, tid, task.current_run_id


def test_binding_authorizes_and_nonce_stays_private(board, monkeypatch, caplog):
    conn, tmp_path = board
    frame, tid, run_id = make_frame(conn, tmp_path)
    assert access.preflight(conn, tid, 'post_parent')['verdict'] == 'unknown'
    session_kanban.bind_worker_context(frame)
    nonce = os.environ['HERMES_KANBAN_RUN_NONCE']
    row = conn.execute('SELECT * FROM kanban_worker_bindings WHERE run_id=?', (run_id,)).fetchone()
    assert row['subject'] == 'person/alice'
    assert row['nonce_hash'] == hashlib.sha256(nonce.encode()).hexdigest()
    assert row['expires_at'] <= conn.execute('SELECT started_at FROM task_runs WHERE id=?', (run_id,)).fetchone()[0] + 600
    assert access.preflight(conn, tid, 'post_parent')['verdict'] == 'allow'
    for table in ('task_events', 'task_comments'):
        assert nonce not in repr([tuple(r) for r in conn.execute('SELECT * FROM ' + table)])
    assert nonce not in json.dumps(frame) and nonce not in caplog.text
    monkeypatch.setenv('HERMES_KANBAN_RUN_NONCE', 'wrong')
    assert access.preflight(conn, tid, 'post_parent')['verdict'] == 'unknown'
    monkeypatch.setenv('HERMES_KANBAN_RUN_NONCE', nonce)
    with kb.write_txn(conn):
        conn.execute('UPDATE kanban_worker_bindings SET expires_at=? WHERE run_id=?', (int(time.time()) - 1, run_id))
    assert access.preflight(conn, tid, 'post_parent')['verdict'] == 'unknown'
    session_kanban.bind_worker_context(frame)
    assert access.preflight(conn, tid, 'post_parent')['verdict'] == 'allow'
    assert conn.execute('SELECT count(*) FROM kanban_worker_bindings WHERE run_id=?', (run_id,)).fetchone()[0] == 1


@pytest.mark.parametrize('bound', [True, False])
def test_child_worker_checks_post_parent_on_entry(board, monkeypatch, bound):
    conn, tmp_path = board
    frame, tid, _ = make_frame(conn, tmp_path)
    parent = kb.create_task(conn, title='parent', assignee='worker')
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='done' WHERE id=?", (parent,))
        conn.execute('INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)', (parent, tid))
    if bound:
        session_kanban.bind_worker_context(frame)
    else:
        monkeypatch.setattr(access, 'executor_subject', lambda *args: None)
        with pytest.raises(session_kanban.RuntimeStoreError, match='post_parent_access_refused'):
            session_kanban.bind_worker_context(frame)
    events = conn.execute("SELECT payload FROM task_events WHERE task_id=? AND kind='access_preflight' ORDER BY id DESC", (tid,)).fetchall()
    gate = json.loads(events[0][0])
    assert gate['phase'] == 'post_parent'
    assert gate['verdict'] == ('allow' if bound else 'unknown')


@pytest.mark.parametrize('bound', [True, False])
def test_root_worker_checks_material_access_on_entry(board, monkeypatch, bound):
    conn, tmp_path = board
    frame, tid, _ = make_frame(conn, tmp_path)
    assert access.preflight(conn, tid, 'dispatch')['verdict'] == 'deferred'
    if bound:
        session_kanban.bind_worker_context(frame)
    else:
        monkeypatch.setattr(access, 'executor_subject', lambda *args: None)
        with pytest.raises(session_kanban.RuntimeStoreError, match='post_parent_access_refused'):
            session_kanban.bind_worker_context(frame)
    event = conn.execute("SELECT payload FROM task_events WHERE task_id=? AND kind='access_preflight' ORDER BY id DESC", (tid,)).fetchone()
    gate = json.loads(event[0])
    assert gate['phase'] == 'post_parent'
    assert gate['verdict'] == ('allow' if bound else 'unknown')


def test_no_attestation_clears_inherited_identity(board, monkeypatch):
    conn, tmp_path = board
    frame, tid, run_id = make_frame(conn, tmp_path, attest=False)
    monkeypatch.setenv('HERMES_SESSION_ACTOR_ID', 'person/alice')
    monkeypatch.setenv('HERMES_KANBAN_RUN_NONCE', 'inherited')
    with pytest.raises(session_kanban.RuntimeStoreError, match='post_parent_access_refused'):
        session_kanban.bind_worker_context(frame)
    assert 'HERMES_SESSION_ACTOR_ID' not in os.environ
    assert 'HERMES_KANBAN_RUN_NONCE' not in os.environ
    assert conn.execute('SELECT count(*) FROM kanban_worker_bindings WHERE run_id=?', (run_id,)).fetchone()[0] == 0
    assert access.preflight(conn, tid, 'post_parent')['verdict'] == 'unknown'
