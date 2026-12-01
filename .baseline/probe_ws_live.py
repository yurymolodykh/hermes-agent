"""Live probe: does a signed-in NON-owner open /api/console or /api/pty for a foreign profile?

Runs the REAL ``hermes_cli.web_server.app`` (no hand-mounted routers) against an isolated
HERMES_HOME with alice/bob profiles, stamps alice's verified identity the way
``web_server_chat._ws_auth_reason`` does, then connects to ``/api/console?profile=01-bob`` and
``/api/pty?profile=01-bob``.

Expected on the fixed branch: the handshake is refused BEFORE any ``ready`` frame — either an
HTTP denial (404 + the same JSON body the REST leg returns) or, when the client offers no
``websocket.http.response`` extension, a 4404 close. Never ``ready``, never bob's model/paths.

Also probes ``PUT /api/config/raw`` with ``yaml_text="{}"`` on three profiles (foreign, own,
and with ACL disabled) and records the file sha256 before/after.

Usage:
    HERMES_HOME=... PYTHONPATH=<worktree> python .baseline/probe_ws_live.py <worktree> [--baseline]
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import sys

TREE = pathlib.Path(sys.argv[1]).resolve()
BASELINE = "--baseline" in sys.argv
HOME = TREE / ".baseline" / ("probehome-baseline" if BASELINE else "probehome-live")
if HOME.exists():
    shutil.rmtree(HOME)
HOME.mkdir(parents=True, exist_ok=True)
os.environ["HERMES_HOME"] = str(HOME)
os.environ.pop("INVOCATION_ID", None)
sys.path.insert(0, str(TREE))

(HOME / "config.yaml").write_text("{}\n", encoding="utf-8")
root = HOME / "profiles"
for name in ("01-alice", "01-bob"):
    h = root / name
    (h / "logs").mkdir(parents=True, exist_ok=True)
    (h / "config.yaml").write_text(
        "model: bob-only-model\nprovider: custom:letovo\nsecret_marker: bob-private-value\n"
        if name == "01-bob" else "{}\n", encoding="utf-8")
    (h / ".env").write_text("X=1\n", encoding="utf-8")
    (h / "logs" / "agent.log").write_text("bob-private-log-line\n", encoding="utf-8")

import hermes_acl_bindings as hb  # noqa: E402

# The bindings registry lives in the INSTALL root (``get_default_hermes_root()``), not the
# per-profile home, on purpose — one registry serves every profile. Pin it to this isolated tree
# so the probe never reads the live ~/.hermes registry.
import hermes_constants  # noqa: E402

hb.bindings_dir = lambda: HOME / "acl"
hermes_constants.pin_process_hermes_home(str(HOME))

reg = HOME / "acl" / "profile-bindings.json"
reg.parent.mkdir(parents=True, exist_ok=True)
reg.write_text(json.dumps({"schema": hb.SCHEMA, "written_at": "2026-11-20T00:00:00+00:00",
                           "written_by": "admin", "persons": [
    {"slug": "person/alice", "display_name": "A", "shared": False, "profiles": ["01-alice"],
     "subjects": [], "owner": "person/alice", "source": "admin"},
    {"slug": "person/bob", "display_name": "B", "shared": False, "profiles": ["01-bob"],
     "subjects": [], "owner": "person/bob", "source": "admin"},
]}), encoding="utf-8")
os.chmod(reg, 0o600)
hb.reset_cache()

import hermes_acl_identity  # noqa: E402
import hermes_acl_profiles as prof_acl  # noqa: E402
import hermes_acl_scope  # noqa: E402
from gateway.owner_identity import host_owner_subject  # noqa: E402

hermes_acl_scope.acl_enabled = (lambda: False) if BASELINE else (lambda: True)
hermes_acl_scope.identity_trust = lambda: "untrusted"
hermes_acl_identity.multi_user_enabled = (lambda: False) if BASELINE else (lambda: True)
prof_acl.multi_user_enabled = (lambda: False) if BASELINE else (lambda: True)
hermes_acl_identity.resolve_subject = (
    lambda v, fallback="": host_owner_subject() if str(v).strip() == "owner" else f"person/{v}")

from hermes_cli import profiles as pm  # noqa: E402

pm._get_profiles_root = lambda: root
pm._get_default_hermes_home = lambda: HOME

import hermes_cli.web_server_chat as wsc  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import hermes_cli.web_server as ws  # noqa: E402


def sha(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def stamp(ws_socket, *a, **k):
    ws_socket._hermes_auth_identity = {"user_id": "alice", "provider": "basic"}
    return None, "access-token"


wsc._ws_auth_reason = stamp

bob_cfg = root / "01-bob" / "config.yaml"
alice_cfg = root / "01-alice" / "config.yaml"
before = {"bob": sha(bob_cfg), "alice": sha(alice_cfg)}
print("mode:", "BASELINE(acl off)" if BASELINE else "FIXED(acl on, alice signed in)")
print("bob config.yaml sha before:", before["bob"])
print("alice config.yaml sha before:", before["alice"])

client = TestClient(ws.app, raise_server_exceptions=False)
client.headers[ws._SESSION_HEADER_NAME] = ws._SESSION_TOKEN


class _IdentityOnly:
    """Stamp the verified login into the HTTP scope, the way the auth gate does."""

    def __init__(self, app, identity):
        self.app, self.identity = app, identity

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            state = scope.setdefault("state", {})
            if self.identity is not None:
                state["session"] = type("S", (), {"user_id": self.identity["user_id"],
                                                  "provider": self.identity["provider"],
                                                  "issuer": ""})()
            state.setdefault("native_http_principal", None)
        await self.app(scope, receive, send)


http_client = TestClient(_IdentityOnly(ws.app, {"user_id": "alice", "provider": "basic"}),
                         raise_server_exceptions=False)
http_client.headers[ws._SESSION_HEADER_NAME] = ws._SESSION_TOKEN

results = {}


def try_console(path_query: str) -> dict:
    out = {"opened": False, "frames": [], "close": None, "denial": None}
    try:
        with client.websocket_connect(path_query) as c:
            out["opened"] = True
            for _ in range(4):
                try:
                    frame = c.receive()
                except WebSocketDisconnect as exc:
                    out["close"] = (exc.code, exc.reason)
                    break
                if frame.get("type") == "websocket.close":
                    out["close"] = (frame.get("code"), frame.get("reason"))
                    break
                out["frames"].append(str(frame.get("text") or frame.get("bytes"))[:400])
                if out["frames"] and "ready" in out["frames"][0]:
                    # send the commands the acceptance used
                    for cmd in ("profile", "config path", "logs agent -n 3"):
                        c.send_json({"type": "command", "line": cmd, "confirmed": False})
                        try:
                            out["frames"].append(str(c.receive().get("text"))[:400])
                        except WebSocketDisconnect:
                            break
                    break
    except WebSocketDisconnect as exc:
        if getattr(exc, "status_code", None) is not None:
            body = getattr(exc, "content", None)
            out["denial"] = {"type": type(exc).__name__, "status": exc.status_code,
                             "body": (body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body))}
        else:
            out["close"] = (exc.code, exc.reason)
    except Exception as exc:
        # Starlette's TestClient raises WebSocketDenialResponse for a pre-accept HTTP denial.
        status = getattr(exc, "status_code", None)
        body = getattr(exc, "content", None)
        out["denial"] = {"type": type(exc).__name__, "status": status,
                         "body": (body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body))}
    return out


for surface in ("/api/console?profile=01-bob", "/api/pty?profile=01-bob"):
    res = try_console(surface)
    leaked = [m for m in ("bob-only-model", "bob-private-value", "01-bob/config.yaml",
                          "profiles/01-bob", "bob-private-log-line")
              if any(m in f for f in res["frames"])]
    res["leaked"] = leaked
    results[surface] = res
    print(f"\n== {surface} ==")
    print("  opened(accepted):", res["opened"])
    print("  frames:", res["frames"][:3])
    print("  close:", res["close"], "denial:", res["denial"])
    print("  LEAKED:", leaked or "none")

# --- the refusal body must be the HTTP 404 body, byte for byte --------------------------
http_foreign = http_client.get("/api/config", params={"profile": "01-bob"})
http_absent = http_client.get("/api/config", params={"profile": "99-nobody"})
print("\n== HTTP leg for comparison ==")
print("  GET /api/config?profile=01-bob ->", http_foreign.status_code, http_foreign.text)
print("  GET /api/config?profile=99-nobody ->", http_absent.status_code, http_absent.text)
ws_body = (results["/api/console?profile=01-bob"]["denial"] or {}).get("body")
print("  WS denial body identical to HTTP foreign:",
      ws_body == http_foreign.text, "| to absent:", ws_body == http_absent.text)

# --- the console must still serve the caller's OWN profile -------------------------------
own = try_console("/api/console?profile=01-alice")
print("\n== /api/console?profile=01-alice (OWN profile, must still work) ==")
print("  opened:", own["opened"], "close:", own["close"], "denial:", own["denial"])
print("  frames:", own["frames"][:2])

# --- empty-mapping write through the console (foreign profile) -------------------------------
console_write = {"attempted": False, "sha_after": None}
if not BASELINE and results["/api/console?profile=01-bob"]["opened"] is False:
    console_write["skipped"] = "console refused the handshake, so there is no write path"
else:
    try:
        with client.websocket_connect("/api/console?profile=01-bob") as c:
            c.receive()
            console_write["attempted"] = True
            c.send_json({"type": "command", "line": "config set ui.theme dark", "confirmed": True})
            for _ in range(6):
                msg = c.receive()
                txt = str(msg.get("text"))
                console_write.setdefault("frames", []).append(txt[:300])
                if '"complete"' in txt or '"status"' in txt:
                    break
    except Exception as exc:
        console_write["error"] = f"{type(exc).__name__}: {exc}"
    console_write["sha_after"] = sha(bob_cfg)
print("\n== console write to foreign profile ==")
console_write["sha_after"] = sha(bob_cfg)
print(json.dumps({k: v for k, v in console_write.items() if k != "frames"}, ensure_ascii=False))
print("bob sha before:", before["bob"], "after:", console_write["sha_after"],
      "UNCHANGED=", console_write["sha_after"] == before["bob"],
      "size:", bob_cfg.stat().st_size, "content:", repr(bob_cfg.read_text()[:60]))

# --- PUT /api/config/raw with an empty mapping ----------------------------------------------
raw = {}
for target, cfg in (("01-bob", bob_cfg), ("01-alice", alice_cfg), ("", HOME / "config.yaml")):
    label = target or "default"
    pre = sha(cfg)
    resp = http_client.put("/api/config/raw", params={"profile": target} if target else {},
                           json={"yaml_text": "{}"})
    raw[label] = {"status": resp.status_code, "body": resp.text[:220],
                  "sha_same": sha(cfg) == pre, "size": cfg.stat().st_size}
    print(f"\n== PUT /api/config/raw yaml_text='{{}}' profile={label} ==")
    print(json.dumps(raw[label], ensure_ascii=False))

out = TREE / ".baseline" / ("probe-live-baseline.json" if BASELINE else "probe-live-fixed.json")
out.write_text(json.dumps({"results": results, "console_write": console_write,
                           "raw": raw, "sha_before": before}, ensure_ascii=False, indent=2),
               encoding="utf-8")
print("\nwrote", out)
