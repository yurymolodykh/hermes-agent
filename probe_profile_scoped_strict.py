"""Strict proof of per-profile maintenance: each served profile's OWN store is the one pruned.

Puts a DIFFERENT project in each store, then runs the gateway's wrapped chore over a runner that
serves both homes, and records which store each call actually pruned. A launch-scoped chore
would prune the launch store twice and never touch the second profile's store.

Seeding happens in subprocesses so ``CHECKPOINT_BASE`` is never mutated in this process (mutating
it pins ``_resolve_checkpoint_base`` and would fake the very result we are checking).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

TMP = Path(tempfile.mkdtemp(prefix="cpscoped3-"))
A = TMP / "aa-launch"
B = TMP / "bb-second"
projA = TMP / "work" / "project-A"
projB = TMP / "work" / "project-B"

SEED = """
import sys
from pathlib import Path
from tools import checkpoint_manager as cm
cm.CHECKPOINT_BASE = Path(sys.argv[1]) / 'checkpoints'
Path(sys.argv[1]).mkdir(parents=True, exist_ok=True)
(Path(sys.argv[1]) / 'config.yaml').write_text(
    'checkpoints:\\n  enabled: true\\n  auto_prune: true\\n  retention_days: 3\\n'
    '  max_total_size_mb: 150\\n', encoding='utf-8')
mgr = cm.CheckpointManager(enabled=True, max_total_size_mb=0)
assert mgr.ensure_checkpoint(sys.argv[2], 'seed ' + sys.argv[3]), 'seed failed'
print('seeded', sys.argv[1])
"""

env = {**os.environ, "PYTHONPATH": str(REPO)}
for home, project, tag in ((A, projA, "A"), (B, projB, "B")):
    project.mkdir(parents=True, exist_ok=True)
    for i in range(5):
        (project / f"{tag}{i}.txt").write_text(tag * 50, encoding="utf-8")
    out = subprocess.run([sys.executable, "-u", "-c", SEED, str(home), str(project), tag],
                         env=env, capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stdout + out.stderr
    print(out.stdout.strip())

runner = SimpleNamespace(config=SimpleNamespace(multiplex_profiles=True))
import gateway.run as gw_run
from gateway import run_profile_reconcile as rpr

gw_run._multiplex_profile_homes = lambda config: [("aa-launch", str(A)), ("bb-second", str(B))]

seen = []


def chore() -> None:
    from tools.checkpoint_maintenance import _resolve_checkpoint_base, prune_checkpoints
    base = _resolve_checkpoint_base()
    result = prune_checkpoints(retention_days=0, delete_orphans=True, checkpoint_base=base)
    projects = base / "store" / "projects"
    names = sorted(p.name for p in projects.iterdir()) if projects.is_dir() else []
    seen.append((str(base), names, result["scanned"]))
    print(f"  chore pruned {base} (projects={names}, scanned={result['scanned']})", flush=True)


rpr.profile_scoped_chore(runner, chore)()

print("\nRESULT per call:")
for base, names, scanned in seen:
    print(f"  {base}  projects={names} scanned={scanned}")

bases = [b for b, _, _ in seen]
want = {str(A / "checkpoints"), str(B / "checkpoints")}
ok = len(bases) == 2 and set(bases) == want
print(f"\ndistinct stores pruned: {len(set(bases))} of 2")
print("RESULT:", "EACH PROFILE PRUNES ITS OWN STORE" if ok else "CHORE STAYED ON ONE STORE")
sys.exit(0 if ok else 1)
