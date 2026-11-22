"""Byte-level comparison of the functions the round-2 refactor MOVED
(snapshot tools/checkpoint_manager.py -> branch tools/checkpoint_locks.py), to prove the
move was a move and not a silent rewrite."""
import ast
import difflib
from pathlib import Path

SNAP = Path("/home/hermes/.hermes/profiles/01-orchestrator/durable/checkpoint-locks-recovery/tools/checkpoint_manager.py")
BRANCH = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209/tools/checkpoint_locks.py")
BR_MGR = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209/tools/checkpoint_manager.py")

WANTED = ["_notify", "_sweep_index_locks_once", "lock_report", "_failure_message",
          "_record_failure", "_record_stage_failure", "_stage_with_lock_retry",
          "_nothing_to_snapshot"]


def funcs(path: Path, cls: str | None = None) -> dict[str, str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = {}
    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef) and (cls is None or child.name == cls):
                for f in child.body:
                    if isinstance(f, ast.FunctionDef):
                        out[f.name] = ast.get_source_segment(path.read_text(encoding="utf-8"), f) or ""
                continue
            visit(child)
    visit(tree)
    return out


snap = funcs(SNAP)
br = funcs(BRANCH, "LockHygiene")
brm = funcs(BR_MGR, "CheckpointManager")

for name in WANTED:
    a = snap.get(name)
    b = br.get(name) or brm.get(name)
    where = "Locks.py" if br.get(name) else ("manager.py" if brm.get(name) else "-")
    if a is None or b is None:
        print(f"{name:28} MISSING snap={a is not None} branch={b is not None} ({where})")
        continue
    d = [l for l in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=1) if l[:1] in "+-" and l[:3] not in ("---", "+++")]
    print(f"{name:28} {where:12} diff_lines={len(d)}")
    for line in d:
        print("     ", line[:150])
