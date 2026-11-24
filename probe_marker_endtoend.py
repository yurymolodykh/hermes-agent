"""End-to-end: the wired gateway chore writes ``.last_prune`` into EVERY served profile's store.

The marker is written only by the periodic path (``auto_prune_from_config`` ->
``maybe_auto_prune_checkpoints``), never by an explicit ``hermes checkpoints prune``. Its
presence per profile is therefore the proof that unattended maintenance actually ran there —
the exact thing that was missing on 12 of 13 live profiles.

Two profiles get different stores; each store records its OWN resolved base at prune time.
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

TMP = Path(tempfile.mkdtemp(prefix="cpmarker-"))
A, B = TMP / "aa-launch", TMP / "bb-second"

SEED = """
import sys
from pathlib import Path
from tools import checkpoint_manager as cm
home = Path(sys.argv[1]); project = Path(sys.argv[2])
cm.CHECKPOINT_BASE = home / 'checkpoints'
home.mkdir(parents=True, exist_ok=True)
(home / 'config.yaml').write_text(
    'checkpoints:\\n  enabled: true\\n  auto_prune: true\\n  retention_days: 3\\n'
    '  min_interval_hours: 24\\n  max_total_size_mb: 150\\n', encoding='utf-8')
project.mkdir(parents=True, exist_ok=True)
(project / 'a.txt').write_text('x' * 100)
mgr = cm.CheckpointManager(enabled=True, max_total_size_mb=0)
assert mgr.ensure_checkpoint(str(project), 'seed')
"""
env = {**os.environ, "PYTHONPATH": str(REPO)}
for home, tag in ((A, "A"), (B, "B")):
    out = subprocess.run([sys.executable, "-u", "-c", SEED, str(home), str(TMP / "w" / tag)],
                         env=env, capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stdout + out.stderr
    print(f"seeded {home.name}: store={(home / 'checkpoints').is_dir()} "
          f"marker={(home / 'checkpoints' / '.last_prune').exists()}")

runner = SimpleNamespace(config=SimpleNamespace(multiplex_profiles=True))
import gateway.run as gw_run
from gateway import run_profile_reconcile as rpr

gw_run._multiplex_profile_homes = lambda config: [("aa-launch", str(A)), ("bb-second", str(B))]

bases: list[str] = []


def chore() -> None:
    from tools.checkpoint_maintenance import _resolve_checkpoint_base, auto_prune_from_config
    before = _resolve_checkpoint_base()
    auto_prune_from_config()
    bases.append(str(before))
    print(f"  periodic prune ran for base={before}", flush=True)


rpr.profile_scoped_chore(runner, chore)()

print("\nmarkers after the wired chore:")
ok = True
for home in (A, B):
    marker = home / "checkpoints" / ".last_prune"
    present = marker.exists()
    ok &= present
    print(f"  {home.name}: .last_prune {'PRESENT' if present else 'MISSING'}"
          + (f" ({marker.read_text().strip()})" if present else ""))

print(f"\nresolved bases: {bases}")
ok &= len(set(bases)) == 2
print("RESULT:", "unattended maintenance reaches every profile" if ok else "PROFILE NOT MAINTAINED")
sys.exit(0 if ok else 1)
