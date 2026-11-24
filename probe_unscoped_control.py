"""Control: the ORIGINAL unscoped chore touches only the launch home's store.

Same two-store fixture as probe_profile_scoped_strict.py, but the chore runs bare (as the old
chore list entry ``(1, "Checkpoint prune tick", _housekeeping_checkpoint_prune)`` did), i.e.
inside the launch profile's scope only. Proves the profile_scoped_chore wrap is what changed the
outcome rather than the fixture.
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

TMP = Path(tempfile.mkdtemp(prefix="cpunscoped-"))
A, B = TMP / "aa-launch", TMP / "bb-second"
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
assert mgr.ensure_checkpoint(sys.argv[2], 'seed ' + sys.argv[3])
"""
env = {**os.environ, "PYTHONPATH": str(REPO)}
for home, tag in ((A, "A"), (B, "B")):
    project = TMP / "work" / tag
    project.mkdir(parents=True, exist_ok=True)
    (project / f"{tag}.txt").write_text(tag * 50, encoding="utf-8")
    out = subprocess.run([sys.executable, "-u", "-c", SEED, str(home), str(project), tag],
                         env=env, capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stdout + out.stderr

seen = []


def chore() -> None:
    from tools.checkpoint_maintenance import _resolve_checkpoint_base, prune_checkpoints
    base = _resolve_checkpoint_base()
    prune_checkpoints(retention_days=0, checkpoint_base=base)
    seen.append(str(base))
    print(f"  bare chore pruned {base}", flush=True)


# The old chore-list entry ran the bare callable once per tick, in the launch scope.
chore()

print(f"\nUNSCOPED distinct stores pruned: {len(set(seen))} of 2")
print("RESULT:", "LAUNCH STORE ONLY (the defect)" if len(set(seen)) == 1 else "unexpected")
sys.exit(0 if len(set(seen)) == 1 else 1)
