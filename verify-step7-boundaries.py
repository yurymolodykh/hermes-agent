"""Live probe for МПД step 7 — boundaries over the REAL app: gate middleware + session cookie.

Unlike ``verify-step6-live.py`` (which stamped ``request.state.session`` from a synthetic
middleware to test the ACL policy in isolation), this probe drives the actual
``hermes_cli.web_server.app``: the real sign-in gate, the real ``/auth/password-login`` route,
the real session cookies, the real middleware that turns them into ``request.state.session``,
and then the real ACL routers underneath. So a refusal here means the whole mobile-facing path
refuses — not just the policy function.

Setup is a throwaway ``HERMES_HOME`` (never the operator's): ``acl.multi_user: true``, a users
file with alice/bob/yury, a bindings registry giving each person one profile home, and one
secret file / skill / memory bucket per person.

Usage:  python verify-step7-boundaries.py
Exit 0 only when every probe matches its expected answer.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path

# A real HERMES home under /tmp: TMPDIR points inside the operator's profile, and a HERMES_HOME
# nested under the native home resolves to the native home — the probe would read the real registry.
HOME = Path(tempfile.mkdtemp(prefix="mpd7b.", dir="/tmp")) / ".hermes"
HOME.mkdir(parents=True)
(HOME / "config.yaml").write_text("{}\n", encoding="utf-8")
os.environ["HERMES_HOME"] = str(HOME)
for key in ("HERMES_KANBAN_DB", "HERMES_KANBAN_ATTACHMENTS_ROOT", "HERMES_KANBAN_WORKSPACES_ROOT",
            "HERMES_DASHBOARD_FILES_ROOT", "HERMES_KANBAN_BOARD", "HERMES_PROFILE",
            "HERMES_KANBAN_TASK", "HERMES_DELEGATED_CHILD_CONTEXT", "HERMES_KANBAN_WORKSPACES_DIR"):
    os.environ.pop(key, None)

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

ALICE, BOB, OWNER = "alice", "bob", "yury"
ALICE_ROOT, BOB_ROOT = "01-alice", "01-bob"
PASSWORDS = {ALICE: "Alice-Pass-1", BOB: "Bob-Pass-1", OWNER: "Owner-Pass-1"}
SECONDS_7_DAYS = 7 * 24 * 60 * 60

# ── users file: the three logins the mobile client signs in with ────────────
from plugins.dashboard_auth.basic import hash_password

users_path = HOME / "dashboard-users.jsonl"
users_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in (
    {"login": ALICE, "display_name": "Alice A", "password_hash": hash_password(PASSWORDS[ALICE]),
     "role": "user", "aliases": [], "disabled": False, "gen": 1},
    {"login": BOB, "display_name": "Bob B", "password_hash": hash_password(PASSWORDS[BOB]),
     "role": "user", "aliases": [], "disabled": False, "gen": 1},
    {"login": OWNER, "display_name": "Owner", "password_hash": hash_password(PASSWORDS[OWNER]),
     "role": "owner", "aliases": [], "disabled": False, "gen": 1},
)) + "\n", encoding="utf-8")
users_path.chmod(0o600)

(HOME / "config.yaml").write_text(f"""dashboard:
  basic_auth:
    users_file: {users_path}
    secret: AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHH
  public_url: https://mpd7.probe.invalid
  extra_allowed_hosts: [mpd7.probe.invalid, 127.0.0.1, localhost]
acl:
  multi_user: true
webapp:
  enabled: false
""", encoding="utf-8")

# ── the registry: alice → 01-alice, bob → 01-bob ───────────────────────────
import hermes_acl_bindings as hb

registry_path = HOME / "acl" / "profile-bindings.json"
registry_path.parent.mkdir(parents=True)
registry_path.write_text(json.dumps({
    "schema": hb.SCHEMA, "written_at": "2026-11-21T00:00:00+00:00", "written_by": "admin",
    "persons": [
        {"slug": f"person/{ALICE}", "display_name": "Alice", "shared": False,
         "profiles": [ALICE_ROOT], "subjects": [], "owner": f"person/{ALICE}", "source": "admin"},
        {"slug": f"person/{BOB}", "display_name": "Bob", "shared": False,
         "profiles": [BOB_ROOT], "subjects": [], "owner": f"person/{BOB}", "source": "admin"},
    ],
}), encoding="utf-8")
os.chmod(registry_path, 0o600)
hb.reset_cache()

# ── one profile home, secret file, skill and memory bucket per person ──────
from hermes_cli import profiles as profiles_mod
from hermes_constants import get_hermes_home

default_home = get_hermes_home()  # health: allow HX005 -- a probe, not shipped code
profiles_root = default_home / "profiles"
homes = {"default": default_home}
for name in (ALICE_ROOT, BOB_ROOT):
    home = profiles_root / name
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text("{}\n")
    (home / "secret.txt").write_text(f"{name} only", encoding="utf-8")
    skill = home / "skills" / f"{name}-skill"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}-skill\ndescription: {name}\n---\n\n# {name}\n", encoding="utf-8")
    bucket = home / "memories" / "u" / f"person_{name.split('-')[1]}"
    bucket.mkdir(parents=True, exist_ok=True)
    (bucket / "MEMORY.md").write_text(f"{name} note", encoding="utf-8")
    homes[name] = home
profiles_mod._get_default_hermes_home = lambda: default_home
profiles_mod._get_profiles_root = lambda: profiles_root

# ── the real app ───────────────────────────────────────────────────────────
from fastapi.testclient import TestClient

from hermes_cli.dashboard_auth import clear_providers, register_provider
from hermes_cli.dashboard_auth.routes import _reset_password_rate_limit
from hermes_cli import web_server
from plugins.dashboard_auth.basic import BasicAuthProvider

clear_providers()
register_provider(BasicAuthProvider(
    username="", password_hash="", secret=b"k" * 32, users_file=str(users_path)))
_reset_password_rate_limit()

web_server.app.state.bound_host = "mpd7.probe.invalid"
web_server.app.state.auth_required = True          # the gate the public_url engages
web_server.app.state.webapp_home = HOME
CLIENT = TestClient(web_server.app, base_url="https://mpd7.probe.invalid")

RESULTS: list[bool] = []


def probe(label, code, expect, *, detail=""):
    ok = code == expect
    RESULTS.append(ok)
    print(f"  [{'OK ' if ok else 'LEAK'}] {label}: {code} (ждали {expect}) {detail}")
    return ok


def sign_in(login) -> TestClient:
    """A brand-new client (a restarted app) that only has the cookie jar from sign-in."""
    fresh = TestClient(web_server.app, base_url="https://mpd7.probe.invalid")
    r = fresh.post("/auth/password-login",
                   json={"provider": "basic", "username": login, "password": PASSWORDS[login]})
    probe(f"вход {login} по паролю", r.status_code, 200, detail=r.text[:100])
    return fresh


print("== 1. гейт входа на реальном приложении ==")
anon = TestClient(web_server.app, base_url="https://mpd7.probe.invalid")
for path in ("/api/sessions", "/api/profiles", "/api/files/list", "/api/skills", "/api/memory"):
    probe(f"аноним GET {path}", anon.get(path).status_code, 401)
probe("аноним GET /login", anon.get("/login").status_code, 200)

print("== 2. вход и сохранение сессии после перезапуска приложения ==")
alice = sign_in(ALICE)
me = alice.get("/api/auth/me")
probe("alice: /api/auth/me", me.status_code, 200, detail=me.text[:120])
RESULTS.append(bool(me.status_code == 200 and me.json().get("user_id") == ALICE))
print(f"  [{'OK ' if RESULTS[-1] else 'LEAK'}] сессия помнит вход: {me.json().get('user_id')!r}")

print("== 3. границы: alice не видит файлы/навыки/память bob ==")
own = (homes[ALICE_ROOT] / "secret.txt").resolve()
foreign = (homes[BOB_ROOT] / "secret.txt").resolve()
r = alice.get("/api/fs/read-text", params={"path": str(own)})
probe("alice: свой файл", r.status_code, 200, detail=r.text[:60])
r = alice.get("/api/fs/read-text", params={"path": str(foreign)})
probe("alice: чужой файл", r.status_code, 403, detail=r.text[:80])
ok = "01-bob only" not in r.text
RESULTS.append(ok)
print(f"  [{'OK ' if ok else 'LEAK'}] тело чужого файла не отдано")
r = alice.get("/api/files/read", params={"path": str(foreign)})
probe("alice: /api/files/read чужой файл", r.status_code, 403, detail=r.text[:60])
r = alice.get("/api/fs/read-text", params={"path": f"{homes[ALICE_ROOT]}/../01-bob/secret.txt"})
probe("alice: обход через ..", r.status_code, 403, detail=r.text[:60])
r = alice.get("/api/skills")
probe("alice: GET /api/skills", r.status_code, 200)
names = [s["name"] for s in r.json()] if r.status_code == 200 else []
ok = f"{ALICE_ROOT}-skill" in names and f"{BOB_ROOT}-skill" not in names
RESULTS.append(ok)
print(f"  [{'OK ' if ok else 'LEAK'}] навыки: свой {ALICE_ROOT}-skill={ALICE_ROOT + '-skill' in names}, "
      f"чужой {BOB_ROOT}-skill={BOB_ROOT + '-skill' in names}")
r = alice.get("/api/skills", params={"profile": BOB_ROOT})
probe("alice: /api/skills?profile=01-bob", r.status_code, 404, detail=r.text[:60])
r = alice.get("/api/memory", params={"profile": BOB_ROOT})
probe("alice: /api/memory?profile=01-bob", r.status_code, 404, detail=r.text[:60])

print("== 4. владелец хоста (положительный контроль) ==")
owner = sign_in(OWNER)
r = owner.get("/api/fs/read-text", params={"path": str(foreign)})
probe("yury: чужой файл", r.status_code, 200, detail=r.text[:60])

print("== 5. TTL и отзыв ==")

at = next((v for k, v in alice.cookies.items() if "at" in k.lower()), "")
blob = base64.urlsafe_b64decode(at.strip('"').encode())
claims = json.loads(blob[:-32].decode())
left = int(claims["exp"]) - int(time.time())
ok = abs(left - SECONDS_7_DAYS) <= 900
RESULTS.append(ok)
print(f"  [{'OK ' if ok else 'LEAK'}] access-токен живёт ~7 суток: осталось {left} с (ждали ~{SECONDS_7_DAYS})")

# Generation bump = `hermes auth users revoke <login>`: the same cookie must stop working.
records = [json.loads(line) for line in users_path.read_text().splitlines() if line.strip()]
for rec in records:
    if rec["login"] == ALICE:
        rec["gen"] = 2
users_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n")
users_path.chmod(0o600)
# The provider's store reloads by (mtime_ns, size), so make both move: a revoke written by
# `hermes auth users revoke` in another process must be visible without a restart.
os.utime(users_path, ns=(time.time_ns(), time.time_ns()))
r = alice.get("/api/auth/me")
probe("отзыв (gen 1→2): старый cookie отвергнут", r.status_code, 401, detail=r.text[:100])

passed = sum(1 for r in RESULTS if r)
print(f"\nИТОГ: {passed}/{len(RESULTS)} проверок")
clear_providers()
sys.exit(0 if passed == len(RESULTS) else 1)
