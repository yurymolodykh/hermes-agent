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
(``web_server.app = FastAPI(dependencies=[Depends(guard)])``), which FastAPI attaches to every
``APIRoute`` — including routers included later and routes added through ``add_api_route`` — and
which it also runs for WebSocket routes. A route that declares ``profile`` is therefore gated by
the fact of being mounted, not by its author's memory.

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


async def guard(conn: HTTPConnection, request: Request = None) -> None:  # type: ignore[assignment]
    """Refuse a ``profile`` this request may not use — on ANY route that declares one."""
    if conn.scope.get("type") != "http" or request is None:
        return  # WebSocket / lifespan: not this surface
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
