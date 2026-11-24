"""Strict proof of per-profile maintenance: each served profile's OWN store must be the one pruned.

Puts a distinct stale project in each store, then checks that each profile's scan saw ITS own
project count — a shared/launch-scoped chore would report the launch store twice.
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

TMP = Path(tempfile.mkdtemp(prefix="cpscoped2-"))
A = TMP / "aa-launch"
B = TMP / "bb-second"


def seed(home: Path, project: Path, label: str) -> None:
    (home / "checkpoints").mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "checkpoints:\n  enabled: true\n  auto_prune: true\n"
        "  retention_days: 3\n  max_total_size_mb: 150\n", encoding="utf-8")
    project.mkdir(parents=True, exist_ok=True)
    for i in range(5):
        (project / f"{label}{i}.txt").write_text(label * 50, encoding="utf-8")


projA = TMP / "work" / "project-A"
projB = TMP / "work" / "project-B"
seed(A, projA, "A")
seed(B, projB, "B")

# Make two DIFFERENT projects in the two stores.
sys.path.insert(0, str(REPO))
import tools.checkpoint_manager as cm

for home, project, tag in ((A, projA, "A"), (B, projB, "B")):
    os.environ["HERMES_HOME"] = str(home)
    cm.CHECKPOINT_BASE = home / "checkpoints"
    mgr = cm.CheckpointManager(enabled=True, max_total_size_mb=0)
    assert mgr.ensure_checkpoint(str(project), f"seed {tag}"), tag

print("seeded:")
for home, project in ((A, projA), (B, projB)):
    listing = subprocess.run(["ls", str(home / "checkpoints" / "store" / "projects")],
                             capture_output=True, text=True).stdout.split()
    print(f"  {home.name}: {len(listing)} project(s)")

# Now run the gateway's wrapped chore over both homes and record WHICH store each call pruned.
runner = SimpleNamespace(config=SimpleNamespace(multiplex_profiles=True))
import gateway.run as gw_run
from gateway import run_profile_reconcile as rpr

gw_run._multiplex_profile_homes = lambda config: [("aa-launch", str(A)), ("bb-second", str(B))]

seen = []


def chore() -> None:
    from tools.checkpoint_maintenance import _resolve_checkpoint_base, prune_checkpoints
    base = _resolve_checkpoint_base()
    result = prune_checkpoints(retention_days=0, delete_orphans=True, checkpoint_base=base)
    listing = [p.name for p in (base / "store" / "projects").iterdir()] if (base / "store" / "projects").is_dir() else []
    seen.append((str(base), len(listing), result["scanned"]))
    print(f"  chore pruned {base} (projects={len(listing)}, scanned={result['scanned']})", flush=True)


rpr.profile_scoped_chore(runner, chore)()

print("\nRESULT per call:")
for base, n_proj, scanned in seen:
    print(f"  {base}  projects={n_proj} scanned={scanned}")

bases = {b for b, _, _ in seen}
print(f"\ndistinct stores pruned: {len(bases)} of 2")
ok = len(bases) == 2 and str(A / "checkpoints") in bases and str(B / "checkpoints") in bases
print("RESULT:", "EACH PROFILE PRUNES ITS OWN STORE" if ok else "CHORE STAYED ON ONE STORE")
sys.exit(0 if ok else 1)
