"""Does the handover inbox land in the RECIPIENT's file roots?

Compares the two string forms a subject takes in this codebase:
  * raw login          "alice"        (what a turn actor / SessionSource.user_id may carry)
  * person subject     "person/alice" (what request_identity_subject returns for a password login)

For each writer form we compute delivery_dir_for(actor) and then ask, with the REAL policy
function, whether each reader form may read that copy. A cross-form pair that answers False is a
delivery the recipient cannot download — the exact defect D2 was opened to close.
"""
import json, os, sys, tempfile
from pathlib import Path

tmp = Path(tempfile.mkdtemp(prefix="slugprobe-"))
os.environ["HERMES_HOME"] = str(tmp / ".hermes")
(tmp / ".hermes").mkdir(parents=True)

import hermes_acl_bindings as hb
import hermes_acl_identity
import hermes_acl_results as acl
import hermes_acl_scope

DOC = {"slug": "person/alice", "display_name": "Alice", "shared": False,
       "profiles": ["01-alice"], "subjects": [], "owner": "person/alice", "source": "admin"}
path = tmp / ".hermes" / "acl" / "profile-bindings.json"
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps({"schema": hb.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00",
                            "written_by": "admin", "persons": [DOC]}), encoding="utf-8")
hb.reset_cache()
home = tmp / ".hermes"
(home / "profiles" / "01-alice").mkdir(parents=True, exist_ok=True)
(home / "profiles" / "01-alice" / "config.yaml").write_text("{}\n", encoding="utf-8")

from hermes_cli import profiles as pm
pm._get_default_hermes_home = lambda: home
pm._get_profiles_root = lambda: home / "profiles"

import hermes_constants
hermes_constants.get_hermes_home = lambda: home
acl._real.cache_clear() if hasattr(acl._real, "cache_clear") else None
acl._profile_home.cache_clear() if hasattr(acl._profile_home, "cache_clear") else None
acl._work_dir_cache.clear()

hermes_acl_scope.acl_enabled = lambda: True
hermes_acl_identity.multi_user_enabled = lambda: True
_real_resolve = hermes_acl_identity.resolve_subject
hermes_acl_identity.resolve_subject = lambda v, fallback="": (
    f"person/{v}" if str(v).strip() and not str(v).startswith("person/") else (str(v) or fallback))

WRITERS = ["alice", "person/alice"]
READERS = ["alice", "person/alice"]

print(f"{'writer':16} {'inbox':28} {'reader':16} allowed")
fails = []
for w in WRITERS:
    box = acl.delivery_dir_for(w)
    if box is None:
        print(f"{w:16} {'<none>':28}"); fails.append((w, "-", "no inbox")); continue
    box.mkdir(parents=True, exist_ok=True)
    delivered = box / "secret.txt"
    delivered.write_text("payload", encoding="utf-8")
    for r in READERS:
        ok = acl.path_allowed_for_subject(r, delivered)
        print(f"{w:16} {str(box.relative_to(home)):28} {r:16} {ok}")
        if not ok:
            fails.append((w, r, str(box)))

print()
print("CROSS-FORM FAILURES:", fails)
print("VERDICT:", "MISMATCH — recipient loses the copy" if fails else "consistent")
