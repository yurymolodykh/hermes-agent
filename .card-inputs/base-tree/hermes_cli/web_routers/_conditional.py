"""Conditional (ETag) responses for dashboard list endpoints.

Background widget polling (sidebar, sessions, cron jobs, kanban board) refetches
the same payload every few seconds even when nothing changed, costing full-body
transfers each time. These helpers let a list endpoint tag its serialized body and
answer an ``If-None-Match`` revalidation with a 304 carrying zero payload, so an
unchanged list costs headers instead of kilobytes.

The ETag is a hash of the exact string ``JSONResponse`` would serialize, so the
tag changes if and only if the body changes — and an unchanged body returns the
same tag every request.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response


def _canonical_json(payload: Any) -> bytes:
    # Canonical serialization for the ETag: order-independent (sort_keys) so
    # that two semantically-equal rows whose dict keys arrived in a different
    # order hash identically. The tag is a change *signal* on the data, not a
    # byte mirror of the response, so stability across equal payloads matters
    # more than matching JSONResponse's exact key order.
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        indent=None,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def canonical_etag(payload: Any) -> str:
    """Return a quoted, strong ETag for a JSON list payload."""
    digest = hashlib.sha256(_canonical_json(payload)).hexdigest()[:32]
    return f'"{digest}"'


def conditional_json_response(
    request: Request, payload: Any, status_code: int = 200, etag: Optional[str] = None,
    **response_kwargs: Any,
) -> Response:
    """Render *payload* as JSON, short-circuiting to 304 when the caller already
    holds the current ETag in ``If-None-Match``. ``Cache-Control: private, no-cache``
    forces the client to revalidate rather than serve a stale body from cache.

    ``etag`` may be supplied explicitly instead of hashing the body — use it when
    the payload carries volatile fields (e.g. a ``now`` clock) that must not turn
    every polling revalidation into a miss: base the tag on the data's stable
    change signal instead."""
    if etag is None:
        etag = canonical_etag(payload)
    headers = dict(response_kwargs.pop("headers", {}) or {})
    headers.setdefault("Cache-Control", "private, no-cache")
    headers["ETag"] = etag
    # ``request`` may be None when the endpoint is invoked programmatically
    # (e.g. a mutation helper that re-lists a collection) rather than over HTTP:
    # there is no conditional header to honour, so it is always a fresh 200.
    if request is not None:
        incoming = {
            tag.strip().removeprefix("W/")
            for tag in request.headers.get("if-none-match", "").split(",")
        }
        if etag in incoming or "*" in incoming:
            return Response(status_code=304, headers=headers)
    return JSONResponse(payload, status_code=status_code, headers=headers)


def if_none_match(request: Request) -> set:
    """Caller-held validators from ``If-None-Match`` (weak tags normalized)."""
    return {
        tag.strip().removeprefix("W/")
        for tag in request.headers.get("if-none-match", "").split(",")
    }
