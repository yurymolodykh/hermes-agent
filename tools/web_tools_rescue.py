"""One-shot keyless-ring rescue for failed keyed/configured web calls.

Stateless by design: a rescue routes THIS call through the free-tier ring (plugins/web/keyless_mcp.py);
the next web_search/web_extract call attempts the chosen backend again. Callers must never cache a
rescue-served response, or the one-shot rescue becomes sticky for a whole TTL. Logs under the origin
(tools.web_tools) logger.
"""

import logging
import re

logger = logging.getLogger("tools.web_tools")

# --- Pre-parse secret patterns -------------------------------------------------
# ``redact_sensitive_text(force=True)`` is the single prose redactor, but by design it leaves
# URL query strings and bare tokens alone (OAuth callbacks, magic links and pre-signed URLs must
# survive ordinary tool flows). Degradation prose is not such a flow: it quotes the provider's own
# error, which echoes request URLs and auth headers, so the values are cut BEFORE the shared
# redactor runs. Patterns are deliberately name/value shaped — no broad "any long word" rule —
# so ordinary causes (request ids, HTTP codes, hostnames) stay readable.
_SENSITIVE_QUERY_NAMES = (
    "x-api-key", "api[-_]?key", "apikey", "key", "password", "passwd", "pass",
    "token", "secret", "auth", "credential", "bearer",
    "authorization", "proxy[-_]?authorization",
)
# ``?name=value`` / ``&name=value`` / ``;name=value`` inside a URL, optional quotes and scheme.
_QUERY_SECRET_RE = re.compile(
    r"(?P<lead>[?&;](?:" + "|".join(_SENSITIVE_QUERY_NAMES) + r")=)"
    r"(?P<quote>['\"]?)"
    r"(?P<value>[^&\s'\"]+)"
    r"(?P=quote)",
    re.IGNORECASE,
)
# ``?Basic SECRET123`` / ``&Basic …`` — the scheme word written where a parameter name belongs.
_QUERY_BASIC_RE = re.compile(
    r"(?P<lead>[?&;](?:basic|bearer)\s+)(?P<value>[^&\s'\"]+)",
    re.IGNORECASE,
)
# ``Authorization: …`` / ``Proxy-Authorization: …`` headers. The header name and the scheme word
# (``Basic``, ``Bearer``) are kept — they name the auth kind and carry no secret — but the payload
# must not sit in the header-value position, or the shared redactor masks the scheme too and the
# cause stops being readable. Hence: ``Authorization (Basic) [REDACTED]``. A match needs either a
# ``:``/``=`` separator or a scheme word, so plain prose ("authorization failed") is untouched.
_AUTH_SCHEMES = r"(?:basic|bearer|token|digest|apikey)"
_AUTH_HEADER_VALUE_RE = re.compile(
    r"(?P<lead>(?:proxy-)?authorization\s*)"
    r"(?:(?P<sep>[:=])\s*(?P<scheme1>" + _AUTH_SCHEMES + r")?\s*"
    r"|(?P<scheme2>" + _AUTH_SCHEMES + r")\s+)"
    r"(?P<value>[^\s'\",;]+)",
    re.IGNORECASE,
)


def _mask_auth_header(m) -> str:
    """``Authorization: Bearer TOKEN`` → ``Authorization (Bearer) [REDACTED]``."""
    scheme = (m.group("scheme1") or m.group("scheme2") or "").strip()
    name = re.sub(r"[=:\s]+$", "", m.group("lead")) or "Authorization"
    return f"{name}{f' ({scheme})' if scheme else ''} {_REDACTED}"
# ``name=value`` anywhere in prose (``invalid token, api_key=SECRET123``): the query form above
# needs a ``?&;`` lead, this one catches the same name families in free text. The name must be a
# whole word, so ``keenable=...`` and ``monkey=...`` stay untouched.
_NAMED_ASSIGN_RE = re.compile(
    r"(?P<lead>(?<![\w\-])(?:" + "|".join(_SENSITIVE_QUERY_NAMES) + r")\s*=\s*)"
    r"(?P<quote>['\"]?)"
    r"(?P<value>[^&\s'\",;]*[^&\s'\",;])"
    r"(?P=quote)",
    re.IGNORECASE,
)
# ``key SECRET123`` / ``token: abc…`` — a sensitive word followed by a bare value with no ``=``
# (the ``=`` forms are above). The candidate is filtered by ``_looks_like_credential`` so prose
# like "token expired at noon" keeps its words.
_KEYWORD_VALUE_RE = re.compile(
    r"(?P<lead>(?<![\w\-])(?:" + "|".join(_SENSITIVE_QUERY_NAMES) + r")(?:\s*:\s*|\s+))"
    r"(?P<value>[^\s'\",;()\[\]<>]{6,})",
    re.IGNORECASE,
)
# A bare credential: a long, mixed-class token with no URL-path punctuation around it.
_BARE_TOKEN_RE = re.compile(
    r"(?<![\w./%:=-])(?P<value>(?=[A-Za-z0-9_\-]*[A-Za-z])"
    r"(?=[A-Za-z0-9_\-]*[0-9])[A-Za-z0-9_\-]{16,})(?![\w./%:=])"
)
_REDACTED = "[REDACTED]"
_WORD_ONLY_RE = re.compile(r"^[A-Za-z]+$")


def _looks_like_credential(value: str) -> bool:
    """A token, not an English word or a hostname: mixed classes or an obvious key shape.

    Keeps the keyword form from eating ordinary prose ("token expired at noon"): a plain
    alphabetic word, or a dotted hostname, is not a credential even when the length fits.
    """
    if not value:
        return False
    if "://" in value or value.startswith(("http", "www.")):
        return False
    if _WORD_ONLY_RE.match(value):
        return False
    if "." in value and "/" not in value:  # api.example.com — a host, not a secret
        return False
    return True


# Ring vendor -> env var holding its paid key (keyed mode ⇒ eligible for rescue).
_RING_KEY_VARS = {
    "exa": "EXA_API_KEY", "parallel": "PARALLEL_API_KEY",
    "firecrawl": "FIRECRAWL_API_KEY", "keenable": "KEENABLE_API_KEY",
}


def _keyless_rescue_enabled() -> bool:
    """``web.keyless_rescue`` (default on), implicitly off when the keyless tier is disabled."""
    from tools.web_tools import _load_web_config
    if not _load_web_config().get("keyless_rescue", True):
        return False
    try:
        from agent.web_search_registry import _keyless_tier_enabled
        return _keyless_tier_enabled()
    except Exception as exc:
        logger.debug("keyless rescue tier check failed: %s", exc)
        return False


def _ring_vendor_keyless(name: str) -> bool:
    """Did *name*'s own provider route this call through the anonymous keyless ring?

    Mirrors the predicate each ring provider evaluates before calling, so eligibility reflects what
    actually happened. Firecrawl owns extra routes that bypass the ring without a key — the managed
    Nous Tool Gateway (persisted ``nous`` selection, or the legacy never-configured fallback when the
    gateway is ready) and a self-hosted ``FIRECRAWL_API_URL`` — so it is asked directly.
    """
    if name == "firecrawl":
        from plugins.web.firecrawl.provider import _use_keyless_ring
        return _use_keyless_ring()
    from agent.web_search_provider import get_provider_env
    from plugins.web.keyless_mcp import use_keyless
    key_var = _RING_KEY_VARS.get(name, "")
    return use_keyless(name, get_provider_env(key_var) if key_var else "")


def _managed_search_fallback(provider, original_error: str, query: str, limit: int):
    """Try managed Firecrawl for this call only; None leaves the original error for keyless rescue.
    Managed Firecrawl is billed, so a caller on free fast search alone never reaches it."""
    from agent.web_search_provider import get_provider_env
    from tools import web_tools as _wt
    if (getattr(provider, "name", "") != "perplexity"
            or get_provider_env("PERPLEXITY_API_KEY") or not _wt._managed_web_search() or not _wt._is_tool_gateway_ready()):
        return None
    logger.warning("web_search managed Perplexity failed (%s); serving this call from managed Firecrawl", (original_error or "")[:200])
    try:
        from agent.web_search_registry import get_provider
        resp = get_provider("firecrawl").search(query, limit)
    except Exception as exc:
        resp = {"success": False, "error": str(exc)}
    if not resp.get("success"):
        logger.warning("managed Firecrawl fallback failed too: %s", str(resp.get("error", ""))[:200])
        return None
    return _annotate_degraded(
        resp, "managed_primary",
        f"Primary managed search failed this call ({(original_error or 'unknown error')[:300]}); "
        "result served by the managed fallback. The next call will use the primary again.",
        cause=(original_error or "unknown error")[:300],
        # "managed_primary" is a routing label, not a backend name: the prose must name the real
        # primary that broke and the real body that answered instead.
        primary=getattr(provider, "name", "") or "managed_primary",
        served_by_label="the managed fallback",
    )


def _rescue_eligible(provider) -> bool:
    """True when a failed call on *provider* should get a one-shot rescue.

    Eligible: any call that did NOT go through the keyless ring — a non-ring backend, a ring vendor
    in keyed mode, or a ring vendor routed through the managed gateway / a self-hosted instance. A
    ring vendor that walked the ring is NOT eligible: its failure means the ring already failed.
    """
    if not _keyless_rescue_enabled() or provider is None:
        return False
    try:
        from plugins.web.keyless_mcp import _KEYLESS_RING
        name = getattr(provider, "name", "")
        return name not in _KEYLESS_RING or not _ring_vendor_keyless(name)
    except Exception as exc:
        logger.debug("rescue eligibility check failed: %s", exc)
        return False


def _search_rows(resp: dict) -> list:
    """The usable rows of a search response (``data.web``), or an empty list."""
    data = resp.get("data")
    web = data.get("web") if isinstance(data, dict) else None
    return web if isinstance(web, list) else []


def _scrub_known_shapes(text: str) -> str:
    """Cut the secret shapes the shared redactor is documented to leave alone.

    Runs BEFORE ``redact_sensitive_text``: query-parameter values whose name is sensitive
    (``?x-api-key=``, ``?key=``, ``?password=``), a scheme word written as a parameter
    (``?Basic SECRET``), ``Authorization``/``Proxy-Authorization`` header payloads, and a bare
    long mixed-class token that is not part of a URL path. Only the VALUE is replaced, so the
    cause still reads as a cause.
    """
    scrubbed = _QUERY_SECRET_RE.sub(lambda m: m.group("lead") + _REDACTED, text)
    scrubbed = _QUERY_BASIC_RE.sub(lambda m: m.group("lead") + _REDACTED, scrubbed)
    scrubbed = _AUTH_HEADER_VALUE_RE.sub(_mask_auth_header, scrubbed)
    # Last among the name/value forms: it would otherwise rewrite a query value the earlier,
    # value-aware pattern has already fully consumed, leaving the tail visible.
    scrubbed = _NAMED_ASSIGN_RE.sub(lambda m: m.group("lead") + _REDACTED, scrubbed)
    # A sensitive word followed by a bare value (``key SECRET123``, ``token: abc…``).
    def _keyword(m):
        value = m.group("value")
        if not _looks_like_credential(value):
            return m.group(0)
        return m.group("lead") + _REDACTED

    scrubbed = _KEYWORD_VALUE_RE.sub(_keyword, scrubbed)
    scrubbed = _BARE_TOKEN_RE.sub(_REDACTED, scrubbed)
    return scrubbed


def _redact_degraded_text(text: str) -> str:
    """Scrub credentials from degradation prose; a redactor failure never hides the marker.

    Degradation prose carries the provider's own error string, which can echo a request URL or an
    auth header. Two layers, both inside the same guard:

    1. ``_scrub_known_shapes`` — explicit pre-parse for the shapes the shared redactor leaves
       alone by design (URL query values, ``?Basic``, ``Authorization`` payloads, bare tokens).
       ``redact_sensitive_text(force=True)`` alone is not enough here: the probe in
       ``tests/tools/test_web_keyless_rescue.py`` shows ``?key=SECRET123`` surviving it.
    2. ``redact_sensitive_text(force=True)`` — the single shared secret-pattern list, run on the
       already-scrubbed text so vendor-prefixed keys and other shapes it does catch are covered.

    When either layer raises, the ORIGINAL text is returned: the caller still gets the
    degradation marker plus a readable cause, and one broken redaction layer cannot swallow the
    failure signal.
    """
    if not isinstance(text, str) or not text:
        return text
    try:
        text = _scrub_known_shapes(text)
        from agent.redact import redact_sensitive_text
        return redact_sensitive_text(text, force=True)
    except Exception as exc:  # a redaction layer failure must never hide the degradation marker
        logger.debug("degraded-prose redaction unavailable: %s", exc)
        return text


def _annotate_degraded(resp: dict, served_from: str, explanation: str, cause: str = "",
                       primary: str = "", served_by_label: str = ""):
    """Mark a fallback-served response as degraded; None when it served nothing.

    A fallback that returned rows must not read as an ordinary success: the configured backend
    is still broken, so the caller gets both a top-level ``degraded`` flag and a ``status`` in
    ``data`` next to the provenance (``rescued_from``/``fallback_from``). A fallback that
    answered with zero rows means the search never worked, and None sends the caller down the
    failure path instead of a silent empty success.

    The cause prose is scrubbed once (``_redact_degraded_text``) and the SAME scrubbed text feeds
    both user-facing fields, ``degraded_reason`` and ``notice``; ``data.primary_error`` is scrubbed
    from the same cause for the same reason — a provider can echo its own key into its error. The
    legacy ``data.backend_error`` is deliberately left raw, where that text already lived before
    this marker existed.

    ``served_from`` can be a routing label rather than a backend (``managed_primary`` means "the
    managed Firecrawl fallback answered"); ``primary`` then names the backend that actually failed,
    so the prose and ``primary_backend`` never present a label as if it were a backend.
    """
    if not resp.get("success") or not _search_rows(resp):
        return None
    field = "rescued_from" if served_from != "managed_primary" else "fallback_from"
    primary_name = primary or served_from
    data = resp.setdefault("data", {})
    data.update({field: served_from, "status": "degraded", "backend_error": explanation})
    if primary:
        # Provenance for the top-level marker: which backend failed and with what error, kept
        # separate from the routing label so a reader cannot mistake one for the other. Scrubbed
        # like the prose fields; the scrub runs BEFORE the length cut so a cut landing inside a
        # secret cannot leave a fragment no redactor pattern recognises.
        data.update({
            "primary_backend": primary_name,
            "primary_error": _redact_degraded_text(cause or "")[:300],
        })
    # Top-level markers too: an agent that reads the response as text (and a program that only
    # checks ``success``) must be able to see that the results came from a fallback, not from the
    # configured backend. ``notice`` states it in one sentence; both fields quote the scrubbed cause.
    safe_reason = _redact_degraded_text(explanation)
    resp["degraded"] = True
    resp["status"] = "degraded"
    resp["degraded_reason"] = safe_reason
    resp["primary_backend"] = primary_name
    rows_source = served_by_label or (
        f"'{data.get('served_by') or served_from}'"
    )
    # The notice quotes the provider's own error, so it is built from the RAW cause and the whole
    # line passes the redactor — one scrubbed field cannot vouch for an unscrubbed neighbour.
    notice = (
        f"PARTIAL RESULT: the configured backend '{primary_name}' failed this call"
        + (f" ({cause})" if cause else "")
        + f" — these rows came from {rows_source}, not from the configured backend."
        " Treat coverage as reduced."
    )
    resp["notice"] = _redact_degraded_text(notice)
    return resp


def _rescue_search(provider_name: str, original_error: str, query: str, limit: int) -> dict:
    """Rescue a failed search via the ring; annotate the result with the original failure."""
    from plugins.web.keyless_mcp import search_with_failover
    logger.warning(
        "web_search backend '%s' failed (%s); one-shot keyless rescue",
        provider_name, (original_error or "")[:200],
    )
    rescued = search_with_failover(provider_name, query, limit)
    data = rescued.get("data") if isinstance(rescued.get("data"), dict) else {}
    annotated = _annotate_degraded(
        rescued, provider_name,
        f"Configured backend '{provider_name}' failed this call "
        f"({(original_error or 'unknown error')[:300]}); result served by the keyless free tier. "
        f"The next call will use '{provider_name}' again.",
        cause=(original_error or "unknown error")[:300],
    )
    if annotated is not None:
        return annotated
    if rescued.get("success"):
        # The ring answered without an error but served nothing: an empty result set is not
        # evidence that the query has no answers, it is the outage wearing success's clothes.
        # Report a failure that names both causes so the caller cannot read this as "no data".
        vendor = data.get("served_by") or "the keyless free tier"
        logger.warning(
            "web_search one-shot keyless rescue served 0 results via %s; reporting failure", vendor,
        )
        return {
            "success": False,
            "error": (
                f"{original_error or 'search failed'} "
                f"(keyless rescue reached {vendor} but returned no results — search did not work; "
                f"retry later or configure another backend via `hermes tools`)"
            ),
            "data": {
                "web": [],
                "status": "failed_after_rescue",
                "rescued_from": provider_name,
                "backend_error": (original_error or "unknown error")[:300],
            },
        }
    # Ring also failed: the ORIGINAL error names the user's setup, so lead with it.
    return {
        "success": False,
        "error": (
            f"{original_error or 'search failed'} "
            f"(keyless rescue also failed: {rescued.get('error', 'unknown')})"
        ),
    }


def _policy_blocked_result(result: dict) -> bool:
    """True for a website-policy refusal — intentional, never rescued (it would fetch blocked content)."""
    error = str(result.get("error") or "").lower()
    return bool(result.get("blocked_by_policy")) or "blocked by website policy" in error


def _rescue_extract(provider_name: str, urls: list, results: list) -> list:
    """Rescue a whole-batch extract failure via the ring.

    Only genuine failures are re-fetched; policy-blocked entries are preserved verbatim. If the provider
    broke url/result order parity, every entry is treated as rescueable and the ring's list replaces the
    batch wholesale.
    """
    from plugins.web.keyless_mcp import extract_with_failover

    parity = len(results) == len(urls)
    rescue_idx = [i for i, r in enumerate(results) if not parity or not _policy_blocked_result(r)]
    if not rescue_idx:
        return results  # every failure is an intentional policy block

    rescue_urls = [urls[i] for i in rescue_idx] if parity else list(urls)
    errors = (results[i].get("error") for i in rescue_idx if results[i].get("error"))
    original_error = next(errors, "extract failed")
    logger.warning(
        "web_extract backend '%s' failed all %d URL(s) (%s); one-shot keyless rescue",
        provider_name, len(rescue_urls), (original_error or "")[:200],
    )
    rescued = extract_with_failover(provider_name, list(rescue_urls))
    if rescued and all(r.get("error", "") for r in rescued):
        return results  # rescue also failed everywhere: keep original errors
    for r in rescued:
        meta = None if r.get("error") else r.setdefault("metadata", {})
        if isinstance(meta, dict):
            meta["rescued_from"] = provider_name
            meta["backend_error"] = (original_error or "")[:300]
    if parity and len(rescued) == len(rescue_idx):
        replacements = dict(zip(rescue_idx, rescued))
        return [replacements.get(i, r) for i, r in enumerate(results)]
    return rescued
