"""Mobile transport probe: sign in, take a WS ticket, open ``/api/ws`` — over the real endpoint.

The mobile client (Pomelu) speaks JSON-RPC over a WebSocket at ``{base}/api/ws`` and uses the
dashboard REST routes for the rest. A REST probe alone would not prove that transport works, and
the nginx in front of the app is a real hop (HTTP/1.1, Upgrade/Connection forwarding, the bot
filter that 403s an empty User-Agent). So this probe opens the socket through the SAME public
address a phone uses.

Usage:  python verify-step7-ws.py https://t480s.tail05edf0.ts.net alice Alice-Pass-1
Exit 0 when the socket opens, answers a JSON-RPC frame, and refuses an unauthenticated one.
"""
from __future__ import annotations

import asyncio
import json
import ssl
import sys
import urllib.request
import urllib.error

BASE = (sys.argv[1] if len(sys.argv) > 1 else "https://t480s.tail05edf0.ts.net").rstrip("/")
LOGIN = sys.argv[2] if len(sys.argv) > 2 else "alice"
PASSWORD = sys.argv[3] if len(sys.argv) > 3 else "Alice-Pass-1"
# A phone is not a browser and does not send a browser User-Agent; the nginx bot filter in front
# of this host drops an empty UA, so the probe presents the client's own.
UA = "Pomelu/1.0 (Dart)"
WS_BASE = BASE.replace("https://", "wss://").replace("http://", "ws://")

RESULTS: list[bool] = []


def probe(label, cond, *, detail=""):
    RESULTS.append(bool(cond))
    print(f"  [{'OK ' if cond else 'FAIL'}] {label} {detail}")
    return bool(cond)


def rest(path, *, body=None, cookie="", bearer=""):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode(), r.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get_all("Set-Cookie") or []


print(f"== 0. адрес {BASE} ==")
code, body, _ = rest("/api/status")
probe("GET /api/status (публичная проба живучести)", code == 200, detail=f"{code} {body[:60]}")

print("== 1. вход и тикет на сокет ==")
code, body, setcookies = rest("/auth/password-login",
                             body={"provider": "basic", "username": LOGIN, "password": PASSWORD})
probe(f"вход {LOGIN}", code == 200, detail=f"{code} {body[:80]}")
jar = "; ".join(c.split(";", 1)[0] for c in setcookies)
access = ""
for c in setcookies:
    pair = c.split(";", 1)[0]
    # Cookie names are gateway-scoped on a real deployment: hermes_session_at or
    # __Host-hermes_session_at_<hash>, depending on whether TLS is detected.
    name = pair.split("=", 1)[0]
    if "hermes_session_at" in name and "webapp" not in name:
        access = pair.split("=", 1)[1].strip('"')
probe("выдан access-токен", bool(access))

# Pomelu keeps the whole cookie jar (its own HTTP client), so the ticket call is cookie-authenticated.
# A bare ``Authorization: Bearer`` is NOT a general dashboard credential (only routes registered via
# ``register_token_route`` take one), so the probe reports that separately and never relies on it.
code, body, _ = rest("/api/auth/ws-ticket", body={"socket": "chat"}, cookie=jar)
ticket = ""
if code == 200:
    try:
        ticket = json.loads(body).get("ticket", "")
    except ValueError:
        pass
probe("POST /api/auth/ws-ticket (cookie)", code == 200 and bool(ticket), detail=f"{code} {body[:80]}")
bcode, _, _ = rest("/api/auth/ws-ticket", body={"socket": "chat"}, bearer=access)
print(f"    (справочно) только Bearer без cookie: {bcode} — общий Bearer не является учёткой дашборда")

print("== 2. сокет /api/ws ==")


async def open_socket(url, subprotocols, *, send=None, headers=None):
    import websockets

    kwargs = {"open_timeout": 30, "additional_headers": headers or {}}
    if url.startswith("wss://"):
        kwargs["ssl"] = ssl.create_default_context()
    try:
        async with websockets.connect(url, subprotocols=subprotocols, **kwargs) as ws:
            payload = None
            if send is not None:
                await ws.send(json.dumps(send))
                payload = await asyncio.wait_for(ws.recv(), timeout=30)
            return "open", payload
    except Exception as e:  # the point is the refusal class, not its type
        return type(e).__name__, str(e)[:200]


async def main():
    import os
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(k, None)

    # Unauthenticated upgrade must be refused.
    outcome, detail = await open_socket(WS_BASE + "/api/ws", ["hermes-gateway-v1"],
                                        headers={"User-Agent": UA})
    probe("сокет без тикета отвергнут", outcome != "open", detail=f"{outcome} {detail}")

    # The gated socket carries its credential as a subprotocol (Pomelu's documented shape).
    outcome, detail = await open_socket(
        WS_BASE + "/api/ws", ["hermes-gateway-v1", f"hermes-gateway-ticket.{ticket}"],
        headers={"User-Agent": UA},
        send={"jsonrpc": "2.0", "id": 1, "method": "gateway.ready", "params": {}})
    probe("сокет с тикетом открыт", outcome == "open", detail=f"{outcome} {str(detail)[:160]}")
    if outcome == "open" and detail:
        try:
            parsed = json.loads(detail)
            probe("JSON-RPC ответ получен", isinstance(parsed, dict),
                  detail=json.dumps(parsed, ensure_ascii=False)[:160])
        except ValueError:
            probe("JSON-RPC ответ получен", False, detail=str(detail)[:160])

    # A replayed ticket must not open a second socket.
    outcome, detail = await open_socket(
        WS_BASE + "/api/ws", ["hermes-gateway-v1", f"hermes-gateway-ticket.{ticket}"],
        headers={"User-Agent": UA})
    probe("повтор тикета отвергнут (одноразовый)", outcome != "open", detail=f"{outcome} {str(detail)[:120]}")


asyncio.run(main())
passed = sum(1 for r in RESULTS if r)
print(f"\nИТОГ: {passed}/{len(RESULTS)} проверок")
sys.exit(0 if passed == len(RESULTS) else 1)
