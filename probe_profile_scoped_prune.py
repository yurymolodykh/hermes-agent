"""Prove the periodic entry point maintains EVERY served profile's store, not just the launch one.

Reproduces the real defect: with ``multiplex_profiles: true`` the launch home is the default
profile, so an unscoped chore only ever wrote ``profiles/02``'s ``.last_prune`` while 09 sat at
154 MB against its own 150 MB cap.

Runs ``profile_scoped_chore`` == the wrapper now installed by the gateway chore list, over a
synthetic runner serving two homes, and asserts BOTH stores got a ``.last_prune`` marker.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

TMP = Path(tempfile.mkdtemp(prefix="cpscoped-"))
A = TMP / "profiles" / "aa-launch"
B = TMP / "profiles" / "bb-second"
for home in (A, B):
    (home / "checkpoints" / "store").mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "checkpoints:\n  enabled: true\n  auto_prune: true\n"
        "  retention_days: 3\n  max_total_size_mb: 150\n", encoding="utf-8")

runner = SimpleNamespace(
    config=SimpleNamespace(multiplex_profiles=True),
    _profile_bot_platforms={},
)

# _multiplex_profile_homes resolves from config/env; patch it to our two homes.
import gateway.run as gw_run
from gateway import run_profile_reconcile as rpr

orig = gw_run._multiplex_profile_homes
gw_run._multiplex_profile_homes = lambda config: [("aa-launch", str(A)), ("bb-second", str(B))]


def chore() -> None:
    from tools.checkpoint_maintenance import auto_prune_from_config
    result = auto_prune_from_config()
    print(f"  chore ran in home {os.environ.get('HERMES_HOME')} -> {result}", flush=True)


wrapped = rpr.profile_scoped_chore(runner, chore)
wrapped()

print("\nmarkers:")
ok = True
for home in (A, B):
    marker = home / "checkpoints" / ".last_prune"
    exists = marker.exists()
    ok &= exists
    print(f"  {home.name}: .last_prune {'PRESENT' if exists else 'MISSING'}")
print("\nRESULT:", "every served profile maintained" if ok else "SOME PROFILE NEVER MAINTAINED")
sys.exit(0 if ok else 1)
