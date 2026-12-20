from pathlib import Path


def test_imports_from_card_tree():
    from hermes_cli import kanban_recovery, kanban_recovery_transition, kanban_db
    from block_triage import recover, diagnose
    root = Path(__file__).resolve().parent
    for module in (kanban_recovery, kanban_recovery_transition, kanban_db, recover, diagnose):
        path = Path(module.__file__).resolve()
        print(f"IMPORT {module.__name__}={path}")
        assert path.is_relative_to(root)
