"""Debug: why does the isolated probe answer 404 for alice's OWN profile?"""
import json
import os
import pathlib
import shutil
import sys

TREE = pathlib.Path(os.environ["PROBE_TREE"]).resolve()
HOME = TREE / ".baseline" / "dbg"
if HOME.exists():
    shutil.rmtree(HOME)
HOME.mkdir(parents=True)
os.environ["HERMES_HOME"] = str(HOME)
sys.path.insert(0, str(TREE))
(HOME / "config.yaml").write_text("{}\n")
root = HOME / "profiles"
for n in ("01-alice", "01-bob"):
    h = root / n
    (h / "logs").mkdir(parents=True)
    (h / "config.yaml").write_text("{}\n")
    (h / ".env").write_text("X=1\n")

import hermes_acl_bindings as hb

reg = HOME / "acl" / "profile-bindings.json"
reg.parent.mkdir(parents=True)
reg.write_text(json.dumps({"schema": hb.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00",
                           "written_by": "admin", "persons": [
    {"slug": "person/alice", "display_name": "A", "shared": False, "profiles": ["01-alice"],
     "subjects": [], "owner": "person/alice", "source": "admin"},
    {"slug": "person/bob", "display_name": "B", "shared": False, "profiles": ["01-bob"],
     "subjects": [], "owner": "person/bob", "source": "admin"}]}))
os.chmod(reg, 0o600)
hb.reset_cache()

import hermes_acl_identity
import hermes_acl_profiles as prof_acl
import hermes_acl_scope
from gateway.owner_identity import host_owner_subject

hermes_acl_scope.acl_enabled = lambda: True
hermes_acl_scope.identity_trust = lambda: "untrusted"
hermes_acl_identity.multi_user_enabled = lambda: True
prof_acl.multi_user_enabled = lambda: True
hermes_acl_identity.resolve_subject = (
    lambda v, fallback="": host_owner_subject() if str(v).strip() == "owner" else f"person/{v}")

from hermes_cli import profiles as pm

pm._get_profiles_root = lambda: root
pm._get_default_hermes_home = lambda: HOME

import hermes_cli.web_server as ws
from starlette.testclient import TestClient


class S:
    user_id = "alice"
    provider = "basic"
    issuer = ""


class Id:
    def __init__(self, a):
        self.app = a

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            st = scope.setdefault("state", {})
            st["session"] = S()
            st.setdefault("native_http_principal", None)
        await self.app(scope, receive, send)


c = TestClient(Id(ws.app), raise_server_exceptions=False)
c.headers[ws._SESSION_HEADER_NAME] = ws._SESSION_TOKEN

print("list_profile_names:", pm.list_profile_names())
print("visible_profiles:", prof_acl.visible_profiles("person/alice", pm.list_profile_names()))
print("request_allows(person/alice):", prof_acl.request_allows(type("R", (), {"state": type("St", (), {"session": S(), "native_http_principal": None})(), "headers": {}})(), "01-alice"))
for p in ("01-alice", "01-bob", "99-nobody"):
    r = c.get("/api/config", params={"profile": p})
    print(p, r.status_code, r.text[:120])

print("bindings_path:", hb.bindings_path())
print("registry exists:", hb.bindings_path().exists())
r = prof_acl._load_registry()
print("registry:", None if r is None else type(r).__name__)
if r is not None:
    print("person_of(person/alice):", r.person_of("person/alice"))
    print("personal_profiles_of:", r.personal_profiles_of("person/alice"))
from gateway.owner_identity import principal_subject
subj = principal_subject({"user_id": "alice", "provider": "basic", "issuer": ""})
print("principal_subject:", subj)
print("registry_slug:", prof_acl.registry_slug(subj))
print("owner_stamps:", hermes_acl_scope.owner_stamps(subj))
