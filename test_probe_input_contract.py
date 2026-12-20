"""Изолированная модель договора ребра; не является рабочим исправлением."""
from pathlib import Path
import pytest

from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
from hermes_cli import kanban_recovery as old, kanban_recovery_transition as transition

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
        yield conn

# Кандидат только для обезличенной модели: каждый объявленный вход — это
# производитель, путь и локальный валидатор. Отсутствие любого — needs_input.
def model_gate(parent_status, producer, path, validator):
    if not producer or path is None or validator is None:
        return 'needs_input'
    if parent_status != 'done':
        return 'wait_parent'
    if not path.is_file() or not validator(path):
        return 'wait_input'
    return 'ready'

def test_comparison(board, tmp_path):
    root = Path(__file__).resolve().parent
    for module in (old, transition, kb):
        print('IMPORT', module.__name__, module.__file__)
        assert Path(module.__file__).resolve().is_relative_to(root)
    parent = kb.create_task(board, title='synthetic parent', assignee='worker')
    child = kb.create_task(board, title='synthetic child', assignee='worker', parents=[parent])
    path = tmp_path / 'synthetic.txt'; valid = lambda p: p.read_text() == 'valid'
    with kb.write_txn(board):
        board.execute("UPDATE tasks SET status='blocked' WHERE id=?", (child,))
        kb._append_event(board, child, 'blocked', {'kind':'transient','reason':'synthetic connection reset'})
    event = [e.id for e in kb.list_events(board, child) if e.kind == 'blocked'][-1]
    print('open', kb._parents_satisfied(board, child), model_gate('ready', parent, path, valid))
    assert old.recover_block(board, child, event, 'synthetic-attestation') == 'gate_refused'
    with kb.write_txn(board):
        board.execute("UPDATE tasks SET status='done' WHERE id=?", (parent,))
    assert kb._parents_satisfied(board, child)
    print('done missing: current=', kb._parents_satisfied(board, child), 'candidate=', model_gate('done', parent, path, valid))
    assert model_gate('done', parent, path, valid) == 'wait_input'
    assert transition.recover_block_transition(board, child, event, 'synthetic-attestation') == 'resumed'
    assert transition.recover_block_transition(board, child, event, 'synthetic-attestation') == 'unchanged'
    rows = [e.payload for e in kb.list_events(board, child) if e.kind == 'recovery_decision' and 'modelled_action' in e.payload]
    print('transition first/repeat', [(r['modelled_action'],r['action']) for r in rows])
    assert rows[-1]['modelled_action'] == 'repeat_noop'
    path.write_text('valid')
    print('done valid:', model_gate('done', parent, path, valid))
    assert model_gate('done', parent, path, valid) == 'ready'
    path.write_text('wrong')
    assert model_gate('done', parent, path, valid) == 'wait_input'
    print('unrecoverable:', model_gate('done', None, None, None))
    assert model_gate('done', None, None, None) == 'needs_input'
