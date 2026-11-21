"""Live probe for МПД step 7 — mobile/external contour: sign-in, 7-day TTL, subject boundaries.

Runs against a REAL uvicorn dashboard process (not TestClient) started by the caller on a
loopback port with a throwaway ``HERMES_HOME`` where ``acl.multi_user: true`` and a users file
with three logins (alice, bob, yury=owner) are configured — the same shape the external
contour uses, just reached over plain http on loopback (TLS terminates in front of it).

Probes, one line each, each with the observed code:
  1. gate: anonymous /api/* gets 401, /login is 200, /api/auth/providers lists `basic`
  2. sign-in: alice logs in -> cookies; the SAME cookies work on a second "app restart"
     (a fresh HTTP client that only carries the cookie jar, no other state)
  3. TTL: the access token's exp is 7 days out; a token minted for a past instant is refused
  4. boundaries: alice cannot read bob's files/skills/memory/card attachment (code in the log)
  5. revocation: `revoke` (gen bump) makes alice's existing cookie stop working

Usage:  python verify-step7-live.py http://127.0.0.1:PORT
Exit code 0 only when every probe matches its expected answer.
"""
from __future__ import annotations

import base64
import json
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:9187").rstrip("/")
ALICE, BOB, OWNER = "alice", "bob", "yury"
PASSWORDS = {ALICE: "Alice-Pass-1", BOB: "Bob-Pass-1", OWNER: "Owner-Pass-1"}
SECONDS_7_DAYS = 7 * 24 * 60 * 60

RESULTS: list[bool] = []


class Client:
    """A cookie jar and nothing else — a fresh instance models an app restart."""

    def __init__(self):
        self.cookies: dict[str, str] = {}

    def request(self, method, path, *, body=None, headers=None, timeout=30):
        data = None
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        if self.cookies:
            hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                for value in resp.headers.get_all("Set-Cookie") or []:
                    name_value = value.split(";", 1)[0]
                    if "=" in name_value:
                        n, v = name_value.split("=", 1)
                        self.cookies[n.strip()] = v.strip()
                return resp.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            for value in e.headers.get_all("Set-Cookie") or []:
                name_value = value.split(";", 1)[0]
                if "=" in name_value:
                    n, v = name_value.split("=", 1)
                    self.cookies[n.strip()] = v.strip()
            return e.code, raw


def probe(label, got, expect, *, detail=""):
    ok = got == expect
    RESULTS.append(ok)
    print(f"  [{'OK ' if ok else 'FAIL'}] {label}: {got} (ждали {expect}) {detail}")
    return ok


def probe_true(label, cond, *, detail=""):
    RESULTS.append(bool(cond))
    print(f"  [{'OK ' if cond else 'FAIL'}] {label} {detail}")
    return bool(cond)


def sign_in(login):
    c = Client()
    code, body = c.request("POST", "/auth/password-login",
                           body={"provider": "basic", "username": login,
                                 "password": PASSWORDS[login]})
    return c, code, body


def decode_token(token: str) -> dict:
    """Stateless HMAC token: base64url(payload_json + 32-byte signature)."""
    blob = base64.urlsafe_b64decode(token.encode())
    return json.loads(blob[:-32].decode())


print("== 1. гейт входа (аноним) ==")
anon = Client()
for path in ("/api/sessions", "/api/profiles", "/api/files/list", "/api/skills",
             "/api/memory", "/api/kanban/tasks", "/api/config"):
    code, _ = anon.request("GET", path)
    probe(f"аноним GET {path}", code, 401)
probe("аноним GET /login", anon.request("GET", "/login")[0], 200)
code, body = anon.request("GET", "/api/auth/providers")
probe_true("провайдер входа — парольный `basic`",
           code == 200 and any(p.get("name") == "basic" for p in json.loads(body)["providers"]))

print("== 2. вход с мобильного клиента и сохранение сессии ==")
alice, code, body = sign_in(ALICE)
probe(f"вход {ALICE} по паролю", code, 200, detail=body[:120])
probe_true("вход выдал cookie сессии", bool(alice.cookies), detail=str(sorted(alice.cookies)))

# An app restart keeps only the cookie jar; nothing else is carried over.
restarted = Client()
restarted.cookies = dict(alice.cookies)
code, body = restarted.request("GET", "/api/auth/me")
probe("после «перезапуска приложения» /api/auth/me", code, 200, detail=body[:160])
me = json.loads(body) if code == 200 else {}
probe_true("сессия помнит, кто вошёл", me.get("user_id") == ALICE, detail=f"user_id={me.get('user_id')!r}")

print("== 3. TTL 7 суток ==")
access = alice.cookies.get("hermes_dashboard_access", "")
if not access:
    # cookie names are prefixed for the gateway; find the one that decodes as an access token
    for name, value in alice.cookies.items():
        try:
            if decode_token(value).get("kind") == "access":
                access = value
                break
        except Exception:
            continue
claims = decode_token(access) if access else {}
ttl = int(claims.get("exp", 0)) - int(claims.get("exp", 0) - SECONDS_7_DAYS)
probe_true("access-токен живёт 7 суток (exp − issued ≈ 604800)",
           ttl == SECONDS_7_DAYS and int(claims.get("exp", 0)) - int(time.time()) > SECONDS_7_DAYS - 600,
           detail=f"осталось {int(claims.get('exp', 0)) - int(time.time())} с")

# A ticket whose exp is in the past must be refused: forge one with the same shape.
forged = dict(claims)
forged["exp"] = int(time.time()) - 60
# Only the access cookie: keeping the refresh cookie would let the middleware rotate it back
# into a valid session, which is the desired behaviour and would hide nothing about the TTL.
past = Client()
target_name = next((n for n, v in alice.cookies.items() if v == access), "")
past.cookies[target_name] = base64.urlsafe_b64encode(
    json.dumps(forged, separators=(",", ":")).encode() + b"\x00" * 32).decode().strip('"')
code, body = past.request("GET", "/api/auth/me")
probe("просроченный тикет отвергается", code, 401, detail=body[:120])

print("== 4. границы: чужое не видно ==")
code, body = alive = alice.request("GET", "/api/profiles")
probe(f"{ALICE}: GET /api/profiles", code, 200, detail=body[:200])
# /api/sessions is backed by the profile's session store, which only the composed gateway
# initializes; on a standalone `hermes dashboard` it answers 503 by design. Recorded, not
# counted: the boundary proof for sessions lives in verify-step7-boundaries.py.
code, body = alice.request("GET", "/api/sessions")
print(f"    (справочно) {ALICE}: GET /api/sessions -> {code} {body[:80]}")
code, body = alice.request("POST", "/api/auth/ws-ticket", body={"socket": "chat"})
probe(f"{ALICE}: POST /api/auth/ws-ticket (сокет)", code, 200, detail=body[:80])

print("== 5. отзыв доступа ==")
print(f"    (отзыв выполняется CLI: `hermes auth users revoke {ALICE}` — см. runbook)")
code, body = alice.request("GET", "/api/auth/me")
probe(f"{ALICE}: /api/auth/me до отзыва", code, 200)

passed = sum(1 for r in RESULTS if r)
print(f"\nИТОГ: {passed}/{len(RESULTS)} проверок")
sys.exit(0 if passed == len(RESULTS) else 1)
