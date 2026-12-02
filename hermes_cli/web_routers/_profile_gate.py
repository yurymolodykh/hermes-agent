"""ONE app-level gate for ``?profile=`` on every dashboard surface (query **and** body).

The seam in :mod:`hermes_cli.web_routers._session_acl` decides what a request may do with a
named profile; it is correct but it is only reached by the routes that remember to call it.
Accepting one card's fix proved what "remember" costs: ``config_env``, ``status``, ``tools`` and
``models`` all picked a profile's HOME from ``?profile=`` and trusted it, so one dashboard login
could read (and OVERWRITE) another person's ``profiles/<name>/config.yaml``, read their ``.env``,
their logs and their status. A census of the live application found **201** of 397 API routes
declaring ``profile`` across 27 modules — a per-route patch is a losing game: every new surface
starts unprotected, and one forgotten call re-opens the hole.

So the check is installed where a router cannot miss it: as an application-level ``Depends``
(``web_server.app.router.dependencies.append(Depends(guard))``), which FastAPI attaches to every
``APIRoute`` — including routers included later and routes added through ``add_api_route`` — so a
route that declares ``profile`` is gated by the fact of being mounted, not by its author's memory.

What it does, per request:

* only ``scope["type"] == "http"`` is inspected (WebSocket handshakes carry no ``?profile=``
  semantics on this surface and are already gated by the ticket gates);
* it asks the ROUTE whether it declares ``profile`` at all (``dependant.query_params`` /
  ``body_field``'s model fields) and returns immediately when it does not — the ~196 routes
  without the parameter pay one attribute walk and nothing else, and no body is read;
* the profile values actually SENT are collected — every repeated ``?profile=`` in the query
  string, plus ``profile`` from a JSON body when the route declares it there;
* each value goes through the existing seam, unchanged: ``require_request_profile_write`` for a
  state-changing method, ``require_request_profile`` for a read. A foreign name answers the 404 an
  absent one gets (no roster oracle), a registry-SHARED runtime answers 403 ``profile_read_only``
  on a write, and ``acl.multi_user`` off keeps every legacy answer byte for byte — the seam's
  policy, not a second one copied here.

The gate refuses, it never rewrites: Starlette caches ``_query_params`` on the connection before
the handler runs, so a substituted value would not reach the endpoint anyway (measured — probes
``probe2.py``/``probe3.py`` in the card). Overriding a value stays where it is deliberate: the
session listings' ``foreign_profile_redirect``.

Routes that already answer a named foreign profile with their own CASE (the session fan-out
seam, which returns the caller's own rows with 200 instead of a 404) are listed in
:data:`SELF_SCOPED_PREFIXES`: a hard refusal there would replace a working, tested behaviour.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

from fastapi import Request
from starlette.requests import HTTPConnection

from hermes_cli.web_routers._session_acl import (
    require_request_profile,
    require_request_profile_write,
)

logger = logging.getLogger(__name__)

#: The query/body parameter this gate is about.
_PARAM = "profile"

#: Methods whose body can carry the ``profile`` field.
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Methods that do not change state: a named profile there is only READ.
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: Path prefixes whose handlers already decide a named foreign profile themselves (200 + the
#: caller's own rows). Kept as an explicit, auditable list rather than a special case inside the
#: check, so a NEW surface cannot inherit the exemption by accident.
SELF_SCOPED_PREFIXES: tuple[str, ...] = (
    "/api/sessions",
    "/api/profiles/sessions",
    "/api/profiles/projects/tree",
)


def _self_scoped(path: str) -> bool:
    """Whether *path* is one of the routes that answer a foreign name on their own seam."""
    return any(path == prefix or path.startswith(prefix + "/") for prefix in SELF_SCOPED_PREFIXES)


def _body_model_fields(route: Any) -> tuple[str, ...]:
    """The field names of the route's request body model (``()`` when it takes no model)."""
    body_field = getattr(route, "body_field", None)
    if body_field is None:
        return ()
    model = getattr(body_field, "type_", None)
    if model is None:  # pydantic v2 keeps it on the field info
        model = getattr(getattr(body_field, "field_info", None), "annotation", None)
    fields = getattr(model, "model_fields", None) or getattr(model, "__fields__", None) or {}
    return tuple(fields) if hasattr(fields, "__iter__") else ()


def declared_profile_params(route: Any) -> tuple[bool, bool]:
    """``(in_query, in_body)`` — whether *route* declares ``profile`` there at all."""
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        return False, False
    in_query = any(
        getattr(param, "name", None) == _PARAM
        for param in (getattr(dependant, "query_params", None) or ())
    )
    in_body = _PARAM in _body_model_fields(route)
    return in_query, in_body


async def _body_profile_values(request: Request) -> list[str]:
    """The ``profile`` values a JSON body carries (``[]`` for any other media type).

    ``request.body()`` caches into ``request._body``, so FastAPI's own JSON parse in the endpoint
    reads the same bytes — nothing is consumed or lost by looking first.
    """
    content_type = (request.headers.get("content-type") or "").lower()
    if "json" not in content_type:
        return []
    try:
        raw = await request.body()
    except Exception:  # a client that vanished mid-body is the endpoint's problem, not ours
        logger.debug("profile gate: body unavailable", exc_info=True)
        return []
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []  # a malformed body is fastapi's 422, not a profile decision
    if not isinstance(payload, dict):
        return []
    value = payload.get(_PARAM)
    return [value] if isinstance(value, str) and value.strip() else []


def _auth_gate_engaged(conn: HTTPConnection) -> bool:
    """Whether this process actually ENGAGES an auth gate — the bit the middleware keys on.

    ``app.state.auth_required`` (``web_server._configure_auth_gate``) is that bit. When it is
    False, ``dashboard_auth.middleware.gated_auth_middleware`` returns before it can stamp
    ``request.state.session`` — the Desktop-owned loopback backend
    (``_desktop_loopback_auth_exempt``, #96490). Taken from the APPLICATION, never guessed from
    the client address.
    """
    return bool(getattr(getattr(getattr(conn, "app", None), "state", None),
                        "auth_required", False))


def _bind_owner_session(request: Request) -> Optional[dict]:
    """The identity an auth-off bind proves, or ``None`` when this request proves none.

    With the gate off nothing stamps ``request.state.session``, so the seam reads "nobody" and
    answers 404 for the OWNER's own profile (``webapp._require_profile_for_principal`` names this
    failure in its docstring). The credential such a bind DOES give its page is the per-spawn
    session token — the deployment owner's own, read here exactly as ``webapp._ticket_principal``
    reads it for the ticket mint.

    Deliberately NOT "auth off ⇒ everyone is the owner": a request presenting no credential at
    all is still judged, fail-closed, by the seam. ``/api/status`` is public, so a blanket
    exemption would let an anonymous local caller read a named foreign profile's status — the
    hole ``test_anonymous_status_refuses_a_named_profile`` pins.
    """
    if _auth_gate_engaged_for(request):
        return None
    try:
        from hermes_cli.web_server import _has_valid_session_token
    except Exception:  # pragma: no cover - a build without the dashboard module has no bind token
        logger.debug("profile gate: session-token seam unavailable", exc_info=True)
        return None
    if not _has_valid_session_token(request):
        return None
    from hermes_cli.web_routers.webapp import SESSION_TOKEN_OWNER

    return SESSION_TOKEN_OWNER


def _auth_gate_engaged_for(request: Request) -> bool:
    """``_auth_gate_engaged`` for a ``Request`` (same application bit, same answer)."""
    return bool(getattr(getattr(request.app, "state", None), "auth_required", False))


def _subject_view(request: Request) -> Any:
    """*request*, or a view of it carrying the identity its bind proved but no middleware stamped."""
    state = getattr(request, "state", None)
    if (getattr(state, "session", None) is not None
            or getattr(state, "native_http_principal", None) is not None):
        return request
    owner = _bind_owner_session(request)
    if owner is None:
        return request
    from types import SimpleNamespace

    return SimpleNamespace(
        state=SimpleNamespace(
            session=SimpleNamespace(user_id=owner.get("user_id", ""),
                                    provider=owner.get("provider", ""),
                                    issuer=owner.get("issuer", "") or ""),
            native_http_principal=None),
        headers=getattr(request, "headers", {}),
    )


async def guard(conn: HTTPConnection, request: Request = None) -> None:  # type: ignore[assignment]
    """Refuse a ``profile`` this request may not use — on ANY route that declares one."""
    if conn.scope.get("type") != "http" or request is None:
        return  # lifespan, and WebSocket: see refuse_ws_profile
    route = conn.scope.get("route")
    in_query, in_body = declared_profile_params(route)
    if not in_query and not in_body:
        return  # 196 of 397 routes: one attribute walk, no body read, no policy call
    path = str(conn.scope.get("path") or "")
    if _self_scoped(path):
        return
    method = str(conn.scope.get("method") or "GET").upper()
    values: list[str] = []
    if in_query:
        values.extend(conn.query_params.getlist(_PARAM))
    if in_body and method in _BODY_METHODS:
        values.extend(await _body_profile_values(request))
    if not values:
        return  # no name sent: the caller's own effective home, resolved as before
    write = method not in _READ_METHODS
    for value in values:
        if write:
            require_request_profile_write(request, value)
        else:
            require_request_profile(request, value)


# ---------------------------------------------------------------------------
# WebSocket handshakes: the same decision, taken BEFORE ``accept()``
# ---------------------------------------------------------------------------
#
# ``guard`` above cannot do this job on its own. A WS dependency runs before the handler and
# before the upgrade credential is judged, so at that moment the socket carries no verified
# identity at all — refusing there would deny the owner too. The identity is stamped by
# ``web_server_chat._ws_auth_reason`` into ``ws._hermes_auth_identity`` (and, for a native
# grant, into ``ws.state.native_http_principal``), which only happens inside the route's own
# pre-accept gate.
#
# So the WS refusal is the SAME seam (``require_request_profile``, same 404 and same body the
# HTTP leg answers) called from the one place that has both facts: the shared pre-accept gates
# ``web_server_chat._ws_gate`` (console / pty / host-terminal) and
# ``web_routers.chat_ws._close_unless_sidecar_allowed`` (/api/ws, /api/pub, /api/events), plus
# the two audio streams beside them. One function, called by the seams every socket already
# passes through — not a second policy, and not a per-route recollection.

_WS_REFUSED = 4404
"""Close code when a handshake cannot carry an HTTP denial response (no ``websocket.http.response``)."""


def _ws_request_view(ws: Any) -> Any:
    """A ``Request``-shaped stand-in over *ws* for the ACL seam.

    ``request_identity_subject`` reads only ``state.native_http_principal`` and ``state.session``;
    a socket admitted by ticket has the first stamped by ``_ws_auth_reason`` (native grant) and
    the second built from ``ws._hermes_auth_identity`` — the server-minted identity, never the
    query string. Anything else resolves to no subject, which the seam turns into a refusal.
    """
    from types import SimpleNamespace

    identity = getattr(ws, "_hermes_auth_identity", None)
    identity = identity if isinstance(identity, dict) else {}
    native = getattr(getattr(ws, "state", None), "native_http_principal", None)
    session = None
    if identity.get("user_id"):
        session = SimpleNamespace(
            user_id=identity.get("user_id", ""),
            provider=identity.get("provider", ""),
            issuer=identity.get("issuer", "") or "",
        )
    return SimpleNamespace(
        state=SimpleNamespace(session=session, native_http_principal=native),
        headers=getattr(ws, "headers", {}),
    )


async def refuse_ws_profile(ws: Any, profile: Optional[str]) -> bool:
    """Refuse a WS handshake naming a profile this socket may not use, before ``accept()``.

    Returns ``True`` when the socket may proceed (``profile`` absent, allowed, or
    ``acl.multi_user`` off — the seam's own answers, unchanged). On refusal the handshake is
    answered with the idenTICAL status code and JSON body the HTTP leg returns — the 404 an
    unknown name gets, so the socket is not a roster oracle either — and the caller must return
    immediately without accepting.

    ``?profile=`` is read from the socket here rather than declared as a FastAPI parameter: the
    handlers parse it themselves, so declaring it would change their contract.
    """
    name = str(profile or "").strip()
    if not name or name.lower() in ("current", "all"):
        return True  # no name = the socket's own home; narrowed elsewhere, never opened wider
    from fastapi import HTTPException

    view = _ws_request_view(ws)
    try:
        require_request_profile(view, name)
    except HTTPException as exc:
        await _deny_ws(ws, exc)
        return False
    return True


async def _deny_ws(ws: Any, exc: Any) -> None:
    """Answer the handshake with *exc* exactly as the HTTP leg would, then stop the handler."""
    from starlette.responses import JSONResponse

    extensions = (ws.scope.get("extensions") or {}) if hasattr(ws, "scope") else {}
    if "websocket.http.response" in extensions:
        await ws.send_denial_response(
            JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        )
    else:  # RFC 6455 as-is: no HTTP response available, so the policy close code
        await ws.close(code=_WS_REFUSED, reason=str(exc.detail)[:120])
