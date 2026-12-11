"""SPIKE (not enabled in production): engine-side fork/keep request headers.

Some self-hosted inference engines (halogen-flash-server, ``docs/sessions.md``) can name the
state a reply ends in and start the next request of the same conversation from it, so the
shared prefix is not re-prefilled. The client's whole job is two request headers:

* ``X-Halogen-Keep: <name>`` — keep the state where this reply ends, under *name*.
* ``X-Halogen-From: <name>`` — start from a kept state (``used`` / ``unmatched`` /
  ``unknown`` in the response header; the last two are answered as ordinary requests).

Hermes already re-sends the full history and relies on the engine's prompt cache
(``HALOGEN_PROMPT_CACHE=2`` resumes at the end of the last request), so fork/keep buys little
on a single-threaded turn loop; it pays off for fan-out (delegate trees, several workers on one
prefix) and for keeping the state under a Hermes-owned name across sessions.

Opt-in per provider entry, off by default::

    providers:
      halogen:
        base_url: http://127.0.0.1:8741/v1
        fork_keep_headers: {keep: X-Halogen-Keep, from: X-Halogen-From}

An entry without ``fork_keep_headers`` sends nothing, so every other provider (and this one
before the owner opts in) is untouched.

Handle naming: derived from the conversation's rotation-stable affinity key
(:func:`agent.opencode_affinity.resolve_affinity_key`, the same key the OpenCode/xAI sticky
headers use), so every turn of one conversation — and only that conversation — polls the same
name. Names must not be guessable by other clients of the server, which share one name space;
``hermes-<sha256(key)[:24]>`` keeps the session id off the wire while staying stable on restart.
"""

from __future__ import annotations

import hashlib
from typing import Any, Optional

HANDLE_PREFIX = "hermes-"


def fork_keep_handle(affinity_key: str) -> str:
    """Engine handle name for one conversation key ("" when there is no key)."""
    key = str(affinity_key or "").strip()
    if not key:
        return ""
    return HANDLE_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def merge_fork_keep_headers(
    kwargs: dict[str, Any],
    provider: Optional[str],
    base_url: Optional[str],
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Merge keep/from headers into ``kwargs["extra_headers"]`` for an opted-in route.

    Both headers carry the SAME handle: start from the state the previous turn of this
    conversation kept, and keep the state this turn ends in. An engine that cannot start from
    the name releases it and answers normally (a changed history costs time, never an answer),
    so no client-side bookkeeping of "is there a kept state" is needed.

    Caller-pinned headers win (``setdefault``), so a request override can pin or drop a name.
    """
    try:
        from hermes_cli.config import get_custom_provider_fork_keep_headers

        declared = get_custom_provider_fork_keep_headers(str(base_url or ""))
    except Exception:
        return kwargs
    if not declared:
        return kwargs
    from agent.opencode_affinity import resolve_affinity_key

    handle = fork_keep_handle(resolve_affinity_key(session_id))
    if not handle:
        return kwargs
    headers: dict[str, str] = {}
    if declared.get("from"):
        headers[declared["from"]] = handle
    if declared.get("keep"):
        headers[declared["keep"]] = handle
    if not headers:
        return kwargs
    existing = kwargs.get("extra_headers")
    merged = dict(existing) if isinstance(existing, dict) else {}
    for key, value in headers.items():
        merged.setdefault(key, value)
    kwargs["extra_headers"] = merged
    return kwargs
