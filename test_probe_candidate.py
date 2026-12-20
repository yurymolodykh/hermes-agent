from pathlib import Path
import pytest
from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
from hermes_cli import kanban_recovery as old, kanban_recovery_transition as candidate

@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / 'isolated'; (home / 'profiles' / 'worker').mkdir(parents=True)
    (home / 'profiles' / 'worker' / 'config.yaml').write_text('model: synthetic\n')
    monkeypatch.setenv('HERMES_HOME', str(home)); monkeypatch.setenv('HERMES_KANBAN_HOME', str(home))
    for key in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_DB', 'HERMES_KANBAN_BOARD'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    kb.init_db()
    with kbc.connect_closing() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS synthetic_input_contract(child_id TEXT, producer TEXT, path TEXT, validator TEXT, verdict TEXT, reviewer TEXT)')
        yield conn

def block(conn, child):
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (child,))
        kb._append_event(conn, child, 'blocked', {'kind':'transient','reason':'synthetic connection reset'})
    return [e.id for e in kb.list_events(conn, child) if e.kind == 'blocked'][-1]

def setup(conn, tmp_path, producer=True, validator=True, valid=False):
    parent = kb.create_task(conn, title='parent', assignee='worker')
    child = kb.create_task(conn, title='child', assignee='worker', parents=[parent])
    path = tmp_path / (child + '.txt')
    if valid: path.write_text('valid')
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='done' WHERE id=?", (parent,))
        conn.execute('INSERT INTO synthetic_input_contract(child_id,producer,path,validator) VALUES (?,?,?,?)', (child, parent if producer else None, str(path), 'text-valid' if validator else None))
    return parent, child, path

@pytest.mark.parametrize('producer,validator,valid,expected', [(True,True,True,'resumed'),(True,True,False,'needs_input'),(False,True,True,'needs_input'),(True,False,True,'needs_input')])
def test_state(board, tmp_path, producer, validator, valid, expected):
    root=Path(__file__).resolve().parent
    for m in (old,candidate,kb):
        print('IMPORT',m.__name__,m.__file__); assert Path(m.__file__).resolve().is_relative_to(root)
    parent,child,_path=setup(board,tmp_path,producer,validator,valid)
    event=block(board,child)
    effect=candidate.recover_block_transition(board,child,event,'synthetic-attestation')
    status=kb.get_task(board,child).status
    payload=kb.list_events(board,child)[-1].payload
    print('CASE',producer,validator,valid,'effect',effect,'status',status,'decision',payload.get('modelled_action'), 'reason',payload.get('reason'))
    assert effect==expected
    assert status == ('ready' if expected=='resumed' else 'blocked')
    assert board.execute('SELECT count(*) FROM task_links WHERE parent_id=? AND child_id=?',(parent,child)).fetchone()[0] == 1

def test_distinct_events_and_changed_input(board,tmp_path):
    _, child, path = setup(board,tmp_path,valid=True)
    first=block(board,child)
    assert candidate.recover_block_transition(board,child,first,'synthetic-attestation')=='resumed'
    second=block(board,child)
    assert second != first
    result=candidate.recover_block_transition(board,child,second,'synthetic-attestation')
    payload=kb.list_events(board,child)[-1].payload
    print('SAME CAUSE',first,second,result,payload.get('modelled_action'),kb.get_task(board,child).status)
    assert result=='unchanged' and payload['modelled_action']=='repeat_noop' and kb.get_task(board,child).status=='blocked'
    path.unlink()
    third=block(board,child)
    result=candidate.recover_block_transition(board,child,third,'synthetic-attestation')
    payload=kb.list_events(board,child)[-1].payload
    print('CHANGED INPUT',result,payload.get('modelled_action'),kb.get_task(board,child).status)
    assert result=='needs_input' and kb.get_task(board,child).status=='blocked'
    path.write_text('valid')

@pytest.mark.parametrize("mode,expected", [("missing", "needs_input"), ("wrong", "needs_input"), ("both", "resumed")])
def test_each_edge(board, tmp_path, mode, expected):
    p1 = kb.create_task(board, title="parent1", assignee="worker")
    p2 = kb.create_task(board, title="parent2", assignee="worker")
    child = kb.create_task(board, title="child", assignee="worker", parents=[p1, p2])
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("valid"); b.write_text("valid")
    with kb.write_txn(board):
        board.execute("UPDATE tasks SET status='done' WHERE id IN (?,?)", (p1,p2))
        board.execute("INSERT INTO synthetic_input_contract(child_id,producer,path,validator) VALUES (?,?,?,?)", (child,p1,str(a),"text-valid"))
        if mode != "missing":
            board.execute("INSERT INTO synthetic_input_contract(child_id,producer,path,validator) VALUES (?,?,?,?)", (child,p2 if mode == "both" else "other",str(b),"text-valid"))
    event = block(board,child)
    effect = candidate.recover_block_transition(board,child,event,"synthetic-attestation")
    status = kb.get_task(board,child).status
    print("TWO EDGES", mode, effect, status)
    assert effect == expected
    assert status == ("ready" if mode == "both" else "blocked")
    assert board.execute("SELECT count(*) FROM task_links WHERE child_id=?", (child,)).fetchone()[0] == 2


def test_recovery_event_distinguishes_unconfirmed_input_from_open_parent(board, tmp_path):
    _parent, child, _path = setup(board, tmp_path, valid=False)
    event = block(board, child)
    assert candidate.recover_block_transition(board, child, event, "synthetic-attestation") == "needs_input"
    payload = kb.list_events(board, child)[-1].payload
    print("EVENT INPUT", payload.get("reason"), payload.get("detail"), kb.get_task(board, child).status)
    assert payload["reason"] == "input_not_confirmed"
    assert payload["detail"] == "вход не подтверждён"
    assert kb.get_task(board, child).status == "blocked"

    parent2 = kb.create_task(board, title="open-parent", assignee="worker")
    child2 = kb.create_task(board, title="child-open", assignee="worker", parents=[parent2])
    with kb.write_txn(board):
        # A declared contract that names the wrong producer: missing contract for the edge.
        board.execute("INSERT INTO synthetic_input_contract(child_id,producer,path,validator) VALUES (?,?,?,?)",
                      (child2, "other", str(tmp_path / "never.txt"), "text-valid"))
    event2 = block(board, child2)
    assert candidate.recover_block_transition(board, child2, event2, "synthetic-attestation") == "needs_input"
    payload2 = kb.list_events(board, child2)[-1].payload
    print("EVENT PARENT", payload2.get("reason"), payload2.get("detail"), kb.get_task(board, child2).status)
    assert payload2["reason"] == "parent_not_done"
    assert payload2["detail"] == "незавершённый родитель"
    assert payload2["reason"] != payload["reason"]
    assert kb.get_task(board, child2).status == "blocked"

@pytest.mark.parametrize('verdict,reviewer,expected', [
    ('approved', 'independent-verified', 'resumed'),
    ('', 'independent-verified', 'needs_input'),
    ('approved', 'unverified', 'needs_input'),
    (None, None, 'needs_input'),
])
def test_verdict_without_file(board, tmp_path, verdict, reviewer, expected):
    _parent, child, path = setup(board, tmp_path, valid=False)
    with kb.write_txn(board):
        board.execute('UPDATE synthetic_input_contract SET path=NULL, validator=NULL, verdict=?, reviewer=? WHERE child_id=?', (verdict, reviewer, child))
    event = block(board, child)
    effect = candidate.recover_block_transition(board, child, event, 'synthetic-attestation')
    status = kb.get_task(board, child).status
    print('VERDICT', repr(verdict), reviewer, effect, status)
    assert not path.exists()
    assert effect == expected
    assert status == ('ready' if expected == 'resumed' else 'blocked')

