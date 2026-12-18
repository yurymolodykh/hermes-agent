"""SearXNG search via a user-hosted instance (``/search?format=json``).

Search-only — SearXNG aggregates upstream engines but does not fetch URLs.
Env: ``SEARXNG_URL=http://localhost:8080``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from plugins.web._common import BaseWebSearchProvider, http_get_json, provider_env, search_fail, search_ok, setup_schema, titled_rows

logger = logging.getLogger(__name__)

_UNRESPONSIVE_HINT = "no upstream answered"


def _absolutize(url: str, base_url: str) -> str:
    """Return an openable http(s) URL, or ``""`` when the row has no usable host.

    SearXNG returns whatever its engine handed it: brave yields relative ``/go/v1/...``
    links. Those are unusable downstream but still occupy a slot, so resolve them against
    the instance; a URL that is still hostless after that is dropped.
    """
    from urllib.parse import urljoin, urlparse

    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    elif not urlparse(url).scheme:
        url = urljoin(base_url + "/", url.lstrip("/"))
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return url


def _no_results_error(data: Dict[str, Any], raw_results: list) -> str:
    """Explain an empty result list: which upstreams SearXNG reported as failed."""
    unresponsive = data.get("unresponsive_engines") or []
    failing = []
    for item in unresponsive:
        if isinstance(item, (list, tuple)) and item:
            name = str(item[0])
            why = str(item[1]) if len(item) > 1 else ""
            failing.append(f"{name} ({why})" if why else name)
        else:
            failing.append(str(item))
    if failing:
        return f"SearXNG returned no usable results; upstreams failed: {', '.join(failing)}"
    if raw_results:
        return "SearXNG returned results but none had an openable URL (all unusable links)"
    return f"SearXNG returned no results ({_UNRESPONSIVE_HINT})"


class SearXNGWebSearchProvider(BaseWebSearchProvider):
    """Search via a user-hosted SearXNG instance."""

    NAME = "searxng"
    DISPLAY_NAME = "SearXNG"
    KEY_ENV = "SEARXNG_URL"

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        base_url = provider_env("SEARXNG_URL").rstrip("/")
        if not base_url:
            return search_fail("SEARXNG_URL is not set")
        data, failure = http_get_json(
            "SearXNG", f"{base_url}/search", params={"q": query, "format": "json", "pageno": 1},
            headers={"Accept": "application/json"}, timeout=15, logger=logger, reach_target=f"SearXNG at {base_url}",
        )
        if failure is not None:
            return failure
        raw_results = data.get("results", [])
        # Drop rows whose URL is not openable: brave returns relative /go/v1/... links and
        # SearXNG 1.0.0 does not absolutize them, so a caller that keeps them burns a call
        # per dead URL. Absolutize against the instance first; drop whatever still has no host.
        usable = []
        for r in raw_results:
            url = _absolutize(str(r.get("url", "")), base_url)
            if url:
                usable.append({**r, "url": url})
        # SearXNG may return a score field; sort descending and cap to limit.
        sorted_results = sorted(usable, key=lambda r: float(r.get("score", 0)), reverse=True)[:limit]
        web_results = titled_rows(sorted_results, "content")
        logger.info("SearXNG search '%s': %d results (from %d raw, %d unusable, limit %d)",
                    query, len(web_results), len(raw_results), len(raw_results) - len(usable), limit)
        if not web_results:
            # An empty result list is not the same facts as "the channel is down": report every
            # upstream SearXNG says failed, so the caller can tell no-data from a degraded ring.
            return search_fail(_no_results_error(data, raw_results))
        return search_ok(web_results)

    def get_setup_schema(self) -> dict[str, Any]:
        return setup_schema(
            "SearXNG", "free · self-hosted", "Free, privacy-respecting metasearch. Point SEARXNG_URL at your instance.",
            "SEARXNG_URL", "SearXNG instance URL (e.g. http://localhost:8080)", "https://searx.space/",
        )
