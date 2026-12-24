"""One-shot keyless rescue: keyed/configured backend fails → THIS call rides
the keyless ring; the NEXT call attempts the chosen backend again.

Covers:
- eligibility: keyed ring vendors and non-ring backends are eligible;
  keyless-mode ring calls are not (they already walked the ring); config
  gates (keyless_rescue / keyless_fallback) turn it off
- search dispatcher: failure-result and raised-exception paths both rescue,
  result annotated with rescued_from + backend_error
- statelessness: the very next dispatch calls the chosen backend again
- extract dispatcher: whole-batch failure rescues; partial failure passes
  through untouched
- rescue failure: original backend error survives, rescue note appended
"""

import json
from unittest.mock import patch

import pytest

from tools import web_tools
from tools import web_tools_rescue
from plugins.web import keyless_mcp
from plugins.web.keenable.provider import KeenableWebSearchProvider


class _KeyedBoomProvider:
    """Minimal keyed provider double that always fails."""

    name = "keenable"
    display_name = "Keenable"

    def supports_search(self):
        return True

    def supports_extract(self):
        return True

    def is_available(self):
        return True

    def search(self, query, limit=5):
        return {"success": False, "error": "HTTP 500 upstream exploded"}

    def extract(self, urls, **kwargs):
        return [
            {"url": u, "title": "", "content": "", "error": "HTTP 500 upstream exploded"}
            for u in urls
        ]


class _RaisingProvider(_KeyedBoomProvider):
    def search(self, query, limit=5):
        raise RuntimeError("connection reset by peer")


class _GatewayFirecrawlBoomProvider(_KeyedBoomProvider):
    """Managed-gateway Firecrawl double with no direct provider key."""

    name = "firecrawl"
    display_name = "Firecrawl"


class _ManagedFirecrawl(_GatewayFirecrawlBoomProvider):
    """Managed Firecrawl that ANSWERS — the body the managed fallback is served from."""

    def search(self, query, limit=5):
        return _ring_ok("firecrawl")


@pytest.fixture(autouse=True)
def _keyed_keenable_env(monkeypatch):
    """Simulate a keyed Keenable setup with rescue enabled."""
    monkeypatch.setattr(
        "agent.web_search_provider.get_provider_env",
        lambda name: "kn-real" if name == "KEENABLE_API_KEY" else "",
    )
    monkeypatch.setattr(web_tools, "_load_web_config", lambda: {"backend": "keenable"})
    monkeypatch.setattr(
        "agent.web_search_registry._keyless_tier_enabled", lambda: True
    )
    yield


def _ring_ok(vendor="keenable"):
    return {"success": True, "data": {"web": [{"url": f"https://{vendor}.example"}], "served_by": vendor}}


class TestEligibility:
    def test_keyed_ring_vendor_is_eligible(self):
        assert web_tools_rescue._rescue_eligible(_KeyedBoomProvider()) is True

    def test_keyless_mode_ring_vendor_not_eligible(self, monkeypatch):
        # No key: the keenable call already rode the ring; no double-walk.
        monkeypatch.setattr(
            "agent.web_search_provider.get_provider_env", lambda name: ""
        )
        assert web_tools_rescue._rescue_eligible(KeenableWebSearchProvider()) is False

    def test_gateway_selected_ring_vendor_is_eligible_without_direct_key(self, monkeypatch):
        # The persisted Nous route uses its subscriber token, not the keyless ring — eligible.
        # The same keyless Firecrawl selected directly DID walk the ring — not eligible.
        monkeypatch.setattr(
            "agent.web_search_provider.get_provider_env", lambda name: ""
        )
        monkeypatch.setattr("plugins.web.firecrawl.provider._env", lambda name: "")
        monkeypatch.setattr("plugins.web.firecrawl.provider._is_tool_gateway_ready", lambda: True)
        monkeypatch.setattr(
            "tools.tool_backend_helpers.read_selection", lambda kind: "nous"
        )
        assert web_tools_rescue._rescue_eligible(_GatewayFirecrawlBoomProvider()) is True
        monkeypatch.setattr(
            "tools.tool_backend_helpers.read_selection", lambda kind: "firecrawl"
        )
        monkeypatch.setattr("plugins.web.keyless_mcp._web_config_selects", lambda name: name == "firecrawl")
        assert web_tools_rescue._rescue_eligible(_GatewayFirecrawlBoomProvider()) is False

    def test_non_ring_backend_is_eligible(self):
        class _SearxProvider(_KeyedBoomProvider):
            name = "searxng"

        assert web_tools_rescue._rescue_eligible(_SearxProvider()) is True

    def test_config_gate_disables(self, monkeypatch):
        monkeypatch.setattr(
            web_tools, "_load_web_config",
            lambda: {"backend": "keenable", "keyless_rescue": False},
        )
        assert web_tools_rescue._rescue_eligible(_KeyedBoomProvider()) is False

    def test_keyless_fallback_off_disables(self, monkeypatch):
        monkeypatch.setattr(
            "agent.web_search_registry._keyless_tier_enabled", lambda: False
        )
        assert web_tools_rescue._rescue_eligible(_KeyedBoomProvider()) is False


class TestSearchRescue:
    def _dispatch(self, monkeypatch, provider):
        monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
        monkeypatch.setattr(
            "agent.web_search_registry.get_provider", lambda name: provider
        )
        return json.loads(web_tools.web_search_tool("q", limit=2))

    def test_failure_result_rescued_and_annotated(self, monkeypatch):
        with patch.object(
            keyless_mcp, "search_with_failover", return_value=_ring_ok()
        ) as ring:
            out = self._dispatch(monkeypatch, _KeyedBoomProvider())
        assert out["success"] is True
        assert out["data"]["rescued_from"] == "keenable"
        assert "HTTP 500" in out["data"]["backend_error"]
        assert "next call" in out["data"]["backend_error"].lower()
        ring.assert_called_once()

    def test_raised_exception_rescued(self, monkeypatch):
        with patch.object(
            keyless_mcp, "search_with_failover", return_value=_ring_ok()
        ):
            out = self._dispatch(monkeypatch, _RaisingProvider())
        assert out["success"] is True
        assert "connection reset" in out["data"]["backend_error"]

    def test_gateway_selected_firecrawl_failure_is_rescued(self, monkeypatch):
        monkeypatch.setattr(web_tools, "_load_web_config", lambda: {"backend": "firecrawl"})
        monkeypatch.setattr(
            "agent.web_search_provider.get_provider_env", lambda name: ""
        )
        monkeypatch.setattr(
            "tools.tool_backend_helpers.read_selection", lambda kind: "nous"
        )
        with patch.object(
            keyless_mcp, "search_with_failover", return_value=_ring_ok()
        ) as ring:
            out = self._dispatch(monkeypatch, _GatewayFirecrawlBoomProvider())
        assert out["success"] is True
        assert out["data"]["rescued_from"] == "firecrawl"
        ring.assert_called_once()

    def test_stateless_next_call_uses_chosen_backend(self, monkeypatch):
        calls = {"backend": 0}

        class _Counting(_KeyedBoomProvider):
            def search(self, query, limit=5):
                calls["backend"] += 1
                return {"success": False, "error": "HTTP 500 upstream exploded"}

        provider = _Counting()
        with patch.object(
            keyless_mcp, "search_with_failover", return_value=_ring_ok()
        ) as ring:
            self._dispatch(monkeypatch, provider)
            self._dispatch(monkeypatch, provider)
        # The chosen backend was attempted on BOTH calls (no sticky failover),
        # and each failure triggered its own one-shot rescue.
        assert calls["backend"] == 2
        assert ring.call_count == 2

    def test_rescue_failure_keeps_original_error(self, monkeypatch):
        with patch.object(
            keyless_mcp, "search_with_failover",
            return_value={"success": False, "error": "all throttled"},
        ):
            out = self._dispatch(monkeypatch, _KeyedBoomProvider())
        assert out["success"] is False
        assert "HTTP 500 upstream exploded" in out["error"]
        assert "keyless rescue also failed" in out["error"]

    def test_rescue_returns_rows_marks_the_answer_partial(self, monkeypatch):
        """(б) Rescue served rows: success stays true but the caller is told it is a fallback."""
        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _KeyedBoomProvider())
        assert out["success"] is True
        assert out["degraded"] is True
        assert out["status"] == "degraded"
        assert out["data"]["status"] == "degraded"
        assert out["data"]["rescued_from"] == "keenable"
        assert "PARTIAL RESULT" in out["notice"]
        assert "keenable" in out["notice"]  # names the backend whose rows these actually are
        assert "not from the configured backend" in out["notice"]

    def test_rescue_serves_nothing_reports_failure_not_success(self, monkeypatch):
        """(а) Engines down AND the rescue empty: the caller must see a failure, never ``success``."""
        empty = {"success": True, "data": {"web": [], "served_by": "keenable"}}
        with patch.object(keyless_mcp, "search_with_failover", return_value=empty):
            out = self._dispatch(monkeypatch, _KeyedBoomProvider())
        assert out["success"] is False
        assert "no results" in out["error"]
        assert "keenable" in out["error"]
        assert "HTTP 500 upstream exploded" in out["error"]  # the original cause survives
        assert out["data"]["status"] == "failed_after_rescue"
        assert out["data"]["web"] == []

    def test_normal_search_is_not_marked_degraded(self, monkeypatch):
        """(в) A healthy backend answer carries no degradation marker at all."""
        ok = {"success": True, "data": {"web": [{"url": "https://ok.example"}]}}

        class _Healthy(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {k: (dict(v) if isinstance(v, dict) else v) for k, v in ok.items()}

        with patch.object(keyless_mcp, "search_with_failover") as ring:
            out = self._dispatch(monkeypatch, _Healthy())
        assert out["success"] is True
        assert "degraded" not in out
        assert "status" not in out["data"]
        assert "rescued_from" not in out["data"]
        ring.assert_not_called()

    def test_no_rescue_when_disabled(self, monkeypatch):
        monkeypatch.setattr(
            web_tools, "_load_web_config",
            lambda: {"backend": "keenable", "keyless_rescue": False},
        )
        with patch.object(keyless_mcp, "search_with_failover") as ring:
            out = self._dispatch(monkeypatch, _KeyedBoomProvider())
        assert out["success"] is False
        ring.assert_not_called()


class TestManagedFallback:
    """Managed Firecrawl stepping in for a failed managed Perplexity.

    This is the second fallback lane (``_managed_search_fallback``): no direct Perplexity key, the
    managed gateway is ready, and the per-call managed Firecrawl answers instead. It has to behave
    exactly like the keyless rescue: rows ⇒ degraded PARTIAL RESULT naming the REAL primary, no
    rows ⇒ an honest failure, never ``success: true`` with an empty list.
    """

    def _dispatch(self, monkeypatch, primary, firecrawl):
        monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
        monkeypatch.setattr(
            "agent.web_search_registry.get_provider",
            lambda name: firecrawl if name == "firecrawl" else primary,
        )
        monkeypatch.setattr(web_tools, "_load_web_config", lambda: {"backend": "perplexity"})
        monkeypatch.setattr(web_tools, "_managed_web_search", lambda: True)
        monkeypatch.setattr(web_tools, "_is_tool_gateway_ready", lambda: True)
        # No direct Perplexity key ⇒ the managed fallback is allowed to step in.
        monkeypatch.setattr("agent.web_search_provider.get_provider_env", lambda name: "")
        return json.loads(web_tools.web_search_tool("q", limit=2))

    def test_managed_fallback_reports_degradation_at_top_level(self, monkeypatch):
        class _BoomPerplexity(_KeyedBoomProvider):
            name = "perplexity"
            display_name = "Perplexity"

        with patch.object(keyless_mcp, "search_with_failover") as ring:
            out = self._dispatch(monkeypatch, _BoomPerplexity(), _ManagedFirecrawl())

        # The fallback still serves rows, so ``success`` stays true …
        assert out["success"] is True
        assert out["data"]["web"]
        # … but the answer is a degraded PARTIAL RESULT, flagged outside ``data`` too.
        assert out["degraded"] is True
        assert out["status"] == "degraded"
        assert "PARTIAL RESULT" in out["notice"]
        # The prose names the REAL backend that broke, not the routing label ``managed_primary``.
        assert out["primary_backend"] == "perplexity"
        assert "perplexity" in out["notice"].lower()
        assert "managed_primary" not in out["notice"]
        assert "managed fallback" in out["notice"]
        assert "HTTP 500" in out["degraded_reason"]
        # Provenance: the routing label stays in the legacy in-data field only.
        assert out["data"]["fallback_from"] == "managed_primary"
        assert out["data"]["primary_backend"] == "perplexity"
        ring.assert_not_called()  # the managed lane answered; the ring was never consulted

    def test_empty_managed_fallback_is_failure_not_empty_success(self, monkeypatch):
        """The managed lane answering with 0 rows is an outage, not 'the query has no answers'."""
        class _BoomPerplexity(_KeyedBoomProvider):
            name = "perplexity"

        class _EmptyFirecrawl(_ManagedFirecrawl):
            def search(self, query, limit=5):
                return {"success": True, "data": {"web": [], "served_by": "firecrawl"}}

        with patch.object(
            keyless_mcp, "search_with_failover", return_value={"success": False, "error": "ring down"}
        ):
            out = self._dispatch(monkeypatch, _BoomPerplexity(), _EmptyFirecrawl())

        assert out["success"] is False
        assert "HTTP 500 upstream exploded" in out["error"]  # the original cause survives
        # The degradation marker must never be attached to an empty answer.
        assert "degraded" not in out


class TestTopLevelDegradationContract:
    """The tool-level answer must name the degraded state OUTSIDE ``data`` (step 16 red proof).

    A ring/managed rescue keeps ``success: true`` — otherwise the caller loses useful results —
    so the only honest signal is a top-level marker plus one human-readable line. The head
    already implements this; these four cases pin the contract by name so a later refactor of
    ``_annotate_degraded`` cannot quietly drop it back into ``data`` alone.
    """

    def _dispatch(self, monkeypatch, provider):
        monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
        monkeypatch.setattr(
            "agent.web_search_registry.get_provider", lambda name: provider
        )
        return json.loads(web_tools.web_search_tool("q", limit=2))


    def test_masked_failure_reports_degradation_at_top_level(self, monkeypatch):
        with patch.object(
            keyless_mcp, "search_with_failover", return_value=_ring_ok()
        ):
            out = self._dispatch(monkeypatch, _KeyedBoomProvider())
        # The rescue still serves results …
        assert out["success"] is True
        assert out["data"]["web"]
        # … but the answer is explicitly marked as degraded, outside ``data``.
        assert out["degraded"] is True
        assert "HTTP 500" in out["degraded_reason"]
        assert out["primary_backend"] == "keenable"
        assert "keenable" in out["notice"]
        assert "not from the configured backend" in out["notice"].lower()
        # Backward compatibility: the legacy in-data annotation is untouched.
        assert out["data"]["rescued_from"] == "keenable"
        assert "HTTP 500" in out["data"]["backend_error"]
        # The explanatory line is visible in the raw textual representation too.
        raw = json.dumps(out, ensure_ascii=False)
        assert "degraded" in raw and out["notice"] in raw

    def test_healthy_primary_is_not_marked_degraded(self, monkeypatch):
        class _Healthy(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": True, "data": {"web": [{"url": "https://ok.test"}]}}

        with patch.object(keyless_mcp, "search_with_failover") as ring:
            out = self._dispatch(monkeypatch, _Healthy())
        ring.assert_not_called()
        assert out["success"] is True
        assert out["data"]["web"]
        assert "degraded" not in out
        assert "degraded_reason" not in out
        assert "primary_backend" not in out
        assert "notice" not in out

    def test_managed_fallback_reports_degradation_at_top_level(self, monkeypatch):
        # Managed Firecrawl stepping in for a failed managed Perplexity: same masking shape.
        monkeypatch.setattr(
            "agent.web_search_provider.get_provider_env",
            lambda name: "",  # no direct Perplexity key → managed fallback is allowed
        )
        monkeypatch.setattr(web_tools, "_managed_web_search", lambda: True)
        monkeypatch.setattr(web_tools, "_is_tool_gateway_ready", lambda: True)

        class _BoomPerplexity(_KeyedBoomProvider):
            name = "perplexity"

        class _ManagedFirecrawl(_KeyedBoomProvider):
            name = "firecrawl"

            def search(self, query, limit=5):
                return _ring_ok()

        def _provider(name):
            return _BoomPerplexity() if name == "perplexity" else _ManagedFirecrawl()

        monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
        monkeypatch.setattr("agent.web_search_registry.get_provider", _provider)
        monkeypatch.setattr(web_tools, "_load_web_config", lambda: {"backend": "perplexity"})
        out = json.loads(web_tools.web_search_tool("q", limit=2))
        assert out["success"] is True
        assert out["degraded"] is True
        assert out["primary_backend"] == "perplexity"
        assert "HTTP 500" in out["degraded_reason"]
        assert out["data"]["fallback_from"] == "managed_primary"

    def test_provider_error_prose_is_scrubbed_on_the_new_fields_only(self, monkeypatch):
        """The new top-level prose must not carry a credential the backend echoed into its error.

        A backend can put its request URL or an auth header into the error string. ``data.backend_error``
        keeps that text verbatim for backward compatibility, but ``degraded_reason``/``notice`` are
        rendered as prose, so they are scrubbed.
        """
        token = "tvly-" + "A" * 30

        class _Leaky(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": False, "error": f"HTTP 401 for url 'https://api.example/s?api_key={token}'"}

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _Leaky())
        assert out["degraded"] is True
        assert token not in out["degraded_reason"]
        assert token not in out["notice"]
        assert "401" in out["degraded_reason"]          # the cause still reads as a cause
        # Legacy contract untouched: the raw provider text still lands where it always did.
        assert token in out["data"]["backend_error"]

    def test_managed_fallback_primary_error_is_scrubbed(self, monkeypatch):
        """``data.primary_error`` quotes the failing primary's error, so it passes the redactor.

        Same leak class as ``degraded_reason``/``notice`` (a provider can echo its key into its
        error), but this provenance field kept the raw cause. The legacy ``data.backend_error``
        stays raw by contract — the assertion below pins that boundary, it is not an oversight.
        """
        monkeypatch.setattr(
            "agent.web_search_provider.get_provider_env",
            lambda name: "",  # no direct Perplexity key → managed fallback is allowed
        )
        monkeypatch.setattr(web_tools, "_managed_web_search", lambda: True)
        monkeypatch.setattr(web_tools, "_is_tool_gateway_ready", lambda: True)
        token = "pplx-" + "S" * 30

        class _LeakyPerplexity(_KeyedBoomProvider):
            name = "perplexity"

            def search(self, query, limit=5):
                return {"success": False, "error": f"HTTP 401 invalid api key {token}"}

        class _ManagedFirecrawl(_KeyedBoomProvider):
            name = "firecrawl"

            def search(self, query, limit=5):
                return _ring_ok("firecrawl")

        def _provider(name):
            return _LeakyPerplexity() if name == "perplexity" else _ManagedFirecrawl()

        monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
        monkeypatch.setattr("agent.web_search_registry.get_provider", _provider)
        monkeypatch.setattr(web_tools, "_load_web_config", lambda: {"backend": "perplexity"})
        out = json.loads(web_tools.web_search_tool("q", limit=2))

        assert out["degraded"] is True
        assert out["data"]["primary_error"], "the provenance field must keep the cause"
        assert token not in out["data"]["primary_error"]
        assert "401" in out["data"]["primary_error"]   # the cause still reads as a cause
        # Neighbouring contracts unchanged: prose fields stay scrubbed, backend_error stays raw.
        assert token not in out["degraded_reason"]
        assert token not in out["notice"]
        assert token in out["data"]["backend_error"]


class TestExtractRescue:
    async def _dispatch(self, monkeypatch, provider, urls):
        monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
        monkeypatch.setattr(
            "agent.web_search_registry.get_provider", lambda name: provider
        )

        async def _allow_all(url, **kwargs):
            return True

        monkeypatch.setattr(web_tools, "async_is_safe_url", _allow_all)
        raw = await web_tools.web_extract_tool(list(urls))
        data = json.loads(raw)
        return data["results"] if isinstance(data, dict) and "results" in data else data

    @pytest.mark.asyncio
    async def test_whole_batch_failure_rescued(self, monkeypatch):
        good = [
            {"url": "https://a", "title": "A", "content": "x" * 50,
             "raw_content": "x" * 50, "metadata": {"sourceURL": "https://a"}},
            {"url": "https://b", "title": "B", "content": "y" * 50,
             "raw_content": "y" * 50, "metadata": {"sourceURL": "https://b"}},
        ]
        with patch.object(
            keyless_mcp, "extract_with_failover", return_value=good
        ) as ring:
            results = await self._dispatch(
                monkeypatch, _KeyedBoomProvider(), ["https://a", "https://b"]
            )
        assert all(not r.get("error") for r in results)
        assert results[0]["content"].startswith("x")
        ring.assert_called_once()

    def test_rescue_extract_annotates_results(self, monkeypatch):
        good = [
            {"url": "https://a", "title": "A", "content": "x",
             "raw_content": "x", "metadata": {"sourceURL": "https://a"}},
        ]
        failed = [{"url": "https://a", "title": "", "content": "", "error": "HTTP 500"}]
        with patch.object(
            keyless_mcp, "extract_with_failover", return_value=good
        ):
            out = web_tools_rescue._rescue_extract("keenable", ["https://a"], failed)
        assert out[0]["metadata"]["rescued_from"] == "keenable"
        assert "HTTP 500" in out[0]["metadata"]["backend_error"]

    @pytest.mark.asyncio
    async def test_partial_failure_not_rescued(self, monkeypatch):
        class _Partial(_KeyedBoomProvider):
            def extract(self, urls, **kwargs):
                return [
                    {"url": urls[0], "title": "A", "content": "fine",
                     "raw_content": "fine", "metadata": {}},
                    {"url": urls[1], "title": "", "content": "", "error": "404"},
                ]

        with patch.object(keyless_mcp, "extract_with_failover") as ring:
            results = await self._dispatch(
                monkeypatch, _Partial(), ["https://a", "https://b"]
            )
        assert results[1].get("error")
        ring.assert_not_called()

    @pytest.mark.asyncio
    async def test_rescue_failure_keeps_original_errors(self, monkeypatch):
        still_bad = [
            {"url": "https://a", "title": "", "content": "", "error": "ring dead"},
            {"url": "https://b", "title": "", "content": "", "error": "ring dead"},
        ]
        with patch.object(
            keyless_mcp, "extract_with_failover", return_value=still_bad
        ):
            results = await self._dispatch(
                monkeypatch, _KeyedBoomProvider(), ["https://a", "https://b"]
            )
        assert all("HTTP 500" in r.get("error", "") for r in results)


class TestDegradedReasonRedaction:
    """The degradation marker's prose carries the provider's own error, so it is redacted.

    Only the MECHANISM is asserted here: the two user-facing fields (``degraded_reason`` and
    ``notice``) pass the shared prose redactor, and a redactor exception never removes the marker.
    Which secret SHAPES the pattern list covers is a separate concern (see the query-string case).
    """

    def _dispatch(self, monkeypatch, provider):
        monkeypatch.setattr(web_tools, "_ensure_web_plugins_loaded", lambda: None)
        monkeypatch.setattr(
            "agent.web_search_registry.get_provider", lambda name: provider
        )
        return json.loads(web_tools.web_search_tool("q", limit=2))

    def test_secret_in_backend_error_is_redacted_from_reason_and_notice(self, monkeypatch):
        class _LeakyProvider(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {
                    "success": False,
                    "error": (
                        'HTTP 401 rejected: header "X-Api-Key: SECRET123" '
                        "for the configured key"
                    ),
                }

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _LeakyProvider())

        assert out["success"] is True
        assert out["degraded"] is True
        assert out["degraded_reason"], "the degradation reason must survive redaction"
        assert "SECRET123" not in out["degraded_reason"]
        assert "SECRET123" not in out["notice"]
        assert "PARTIAL RESULT" in out["notice"]

    def test_auth_header_payload_is_redacted_from_reason_and_notice(self, monkeypatch):
        class _BearerProvider(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {
                    "success": False,
                    "error": "Authorization: Bearer SECRETTOKEN123 was rejected upstream",
                }

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _BearerProvider())

        assert out["degraded"] is True
        assert "SECRETTOKEN123" not in out["degraded_reason"]
        assert "SECRETTOKEN123" not in out["notice"]
        assert "Bearer" in out["degraded_reason"], "the cause must stay readable"

    def test_redactor_failure_does_not_hide_the_degradation_marker(self, monkeypatch):
        """A broken redaction layer must cost the scrubbing, never the failure signal."""
        def _boom(text, **kwargs):
            raise RuntimeError("redactor exploded")

        monkeypatch.setattr("agent.redact.redact_sensitive_text", _boom)
        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _KeyedBoomProvider())

        assert out["degraded"] is True
        assert out["status"] == "degraded"
        assert out["degraded_reason"], "the original cause must be kept when redaction fails"
        assert "PARTIAL RESULT" in out["notice"]
        assert "not from the configured backend" in out["notice"]

    @pytest.mark.parametrize(
        "error",
        [
            "GET https://h/x?x-api-key=SECRET123 failed",
            "GET https://h/x?api_key=SECRET123 failed",
            "GET https://h/x?apikey=SECRET123 failed",
            "GET https://h/x?key=SECRET123 failed",
            "GET https://h/x?API_KEY=SECRET123 failed",
            'url https://h/x?key="SECRET123" 401',
        ],
    )
    def test_query_param_secret_is_redacted(self, monkeypatch, error):
        """Values of sensitive query parameters are cut before the shared redactor runs.

        ``redact_sensitive_text(force=True)`` is documented to leave URL query strings alone
        (OAuth callbacks, pre-signed URLs), so the pre-parse layer in
        ``web_tools_rescue._scrub_known_shapes`` has to remove them for degradation prose.
        """
        class _UrlLeakProvider(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": False, "error": error}

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _UrlLeakProvider())

        assert out["degraded"] is True
        assert "SECRET123" not in out["degraded_reason"]
        assert "SECRET123" not in out["notice"]
        assert "PARTIAL RESULT" in out["notice"]

    @pytest.mark.parametrize(
        "error",
        [
            "GET https://h/x?password=SECRET123 failed",
            "upstream said passwd=SECRET123 is expired",
            "auth failed: token=SECRET123 expired",
        ],
    )
    def test_password_and_token_param_secrets_are_redacted(self, monkeypatch, error):
        class _PwProvider(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": False, "error": error}

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _PwProvider())

        assert "SECRET123" not in out["degraded_reason"]
        assert "SECRET123" not in out["notice"]

    @pytest.mark.parametrize(
        "error, scheme",
        [
            ("GET https://h/x?Basic SECRET123 failed", "Basic"),
            ("Authorization: Basic U0VDUkVUMTIzOnAK rejected", "Basic"),
            ("Authorization: Basic SECRET123 rejected", "Basic"),
            ("Proxy-Authorization: Bearer SECRET123 rejected", "Bearer"),
            # The shared redactor alone misses these two shapes entirely (its header rule needs
            # ``:`` and it masks the scheme along with the payload), so they prove the pre-parse
            # layer is what does the work here.
            ("Authorization Basic SECRET123 rejected", "Basic"),
            ("Proxy-Authorization=SECRET123 rejected", ""),
            ("Authorization=SECRET123 rejected", ""),
        ],
    )
    def test_auth_scheme_payloads_are_redacted(self, monkeypatch, error, scheme):
        """The auth SCHEME stays readable: it names the mechanism and carries no secret.

        Without the pre-parse pass the shared redactor either masks the whole header value
        (``Authorization: ***``, hiding Basic vs Bearer) or misses the header outright.
        """
        class _SchemeProvider(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": False, "error": error}

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _SchemeProvider())

        for field in ("degraded_reason", "notice"):
            assert "SECRET123" not in out[field]
            assert "U0VDUkVUMTIzOnAK" not in out[field]
            if scheme:
                assert scheme in out[field], f"the auth scheme must stay readable in {field}"

    @pytest.mark.parametrize(
        "error",
        [
            # bare key with a keyword lead
            "upstream rejected key SECRET123",
            # bare high-entropy token with no keyword at all
            "upstream rejected aGVsbG8xMjM0NTY3ODkwYWJjZGVmZ2hpams",
            "invalid credential a3f9c2e1b74d8a06f5e93c1d72b48a6e",
        ],
    )
    def test_bare_key_secrets_are_redacted(self, monkeypatch, error):
        class _BareProvider(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": False, "error": error}

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _BareProvider())

        for field in ("degraded_reason", "notice"):
            assert "SECRET123" not in out[field]
            assert "aGVsbG8xMjM0NTY3ODkwYWJjZGVmZ2hpams" not in out[field]
            assert "a3f9c2e1b74d8a06f5e93c1d72b48a6e" not in out[field]
            assert out[field], "the cause must stay readable, only the value goes"

    @pytest.mark.parametrize(
        "cause",
        [
            "HTTP 500 from api.example.com, request id 12345678 (upstream)",
            "HTTP 502 Bad Gateway (Retry-After: 30)",
            "Connection refused: https://api.search.io/v1/search?q=cats",
            "TLS handshake failed: certificate verify failed",
            "token expired at noon",
            "quota exceeded: keys used 3 of 5",
        ],
    )
    def test_ordinary_causes_survive_the_scrubber(self, monkeypatch, cause):
        """A redactor that mangles every plausible cause destroys the diagnostics it protects."""
        class _PlainProvider(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": False, "error": cause}

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _PlainProvider())

        assert cause in out["degraded_reason"]

    # --- One named test per secret kind from the card; grep -c == 1 for each name -----------
    # The parametrized cases above cover more shapes, but these five are the card's acceptance
    # list and must stay individually greppable and individually diagnosable.

    def _assert_clean(self, monkeypatch, error, secret="SECRET123"):
        class _One(_KeyedBoomProvider):
            def search(self, query, limit=5):
                return {"success": False, "error": error}

        with patch.object(keyless_mcp, "search_with_failover", return_value=_ring_ok()):
            out = self._dispatch(monkeypatch, _One())

        assert out["success"] is True
        assert out["degraded"] is True
        assert secret not in out["degraded_reason"]
        assert secret not in out["notice"]
        assert "PARTIAL RESULT" in out["notice"]
        assert out["degraded_reason"], "the cause must stay readable"
        return out

    def test_x_api_key_query_param_is_not_leaked(self, monkeypatch):
        out = self._assert_clean(monkeypatch, "GET https://h/x?x-api-key=SECRET123 failed")
        assert "x-api-key" in out["degraded_reason"]

    def test_key_query_param_is_not_leaked(self, monkeypatch):
        out = self._assert_clean(monkeypatch, "GET https://h/x?key=SECRET123 failed")
        assert "?key=" in out["degraded_reason"]

    def test_password_query_param_is_not_leaked(self, monkeypatch):
        out = self._assert_clean(monkeypatch, "GET https://h/x?password=SECRET123 failed")
        assert "password" in out["degraded_reason"]

    def test_basic_scheme_in_query_is_not_leaked(self, monkeypatch):
        out = self._assert_clean(monkeypatch, "GET https://h/x?Basic SECRET123 failed")
        assert "Basic" in out["degraded_reason"]

    def test_bare_key_is_not_leaked(self, monkeypatch):
        out = self._assert_clean(monkeypatch, "upstream rejected key SECRET123")
        assert "rejected" in out["degraded_reason"]

    # --- Reviewer round 1 (D1/D2): the QUOTED value and the assignment in plain prose ---------
    # The five named tests above used the bare ``?key=SECRET123`` form. Gateways quote the URL
    # and the value (``url https://h/x?key="SECRET123"``, cURL messages), and they write the
    # assignment into prose without a ``?&;`` lead (``invalid token, api_key=SECRET123``). Both
    # used to leave the token in place while the text still looked redacted.

    @pytest.mark.parametrize(
        "error",
        [
            'url https://h/x?key="SECRET123" 401',
            "url https://h/x?key='SECRET123' 401",
            'url https://h/x?x-api-key="SECRET123" 401',
        ],
    )
    def test_quoted_query_value_is_not_leaked(self, monkeypatch, error):
        """D1: a quote around the query value must not push the token outside the mask."""
        out = self._assert_clean(monkeypatch, error)
        assert "401" in out["degraded_reason"], "the status code must survive"

    @pytest.mark.parametrize(
        "error",
        [
            "invalid token, api_key=SECRET123 was revoked",
            "bad credential: client_secret=SECRET123",
            "upstream said x-api-key=SECRET123 is disabled",
        ],
    )
    def test_assignment_in_prose_is_not_leaked(self, monkeypatch, error):
        """D2: without a ``?&;`` lead the name must not be eaten and the value left bare."""
        out = self._assert_clean(monkeypatch, error)
        assert "SECRET123" not in out["degraded_reason"].replace("[REDACTED]", "")
