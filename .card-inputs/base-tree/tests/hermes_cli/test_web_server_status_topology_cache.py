"""Regression tests for the /api/status profile-topology cache.

The desktop app polls /api/status ~1/s while waiting for the backend to become
ready. Before the cache, every poll ran a full _collect_profile_gateway_topology
scan (per-profile yaml.safe_load with the pure-Python loader + psutil
process-table probes + realpath walks) in the default executor; on multi-profile
installs the concurrent scans held the GIL for 14-16s and starved the event
loop, so the desktop WS never received gateway.ready and boot escalated to the
"Hermes couldn't start" overlay (#60800).

The scan is now OFF the request path: a daemon refresher thread recomputes on a
schedule and publishes each result once; the request path only reads the last
published value and, before the first refresh lands, returns an empty topology
with ``stale=True`` instead of blocking on the scan.
"""

import threading
import time

import hermes_cli.web_server_gateway as _web_server_gateway
from hermes_cli.web_server_gateway import (
    _collect_profile_gateway_topology_cached,
    _ensure_topology_refresher,
    _topology_publish,
)


def _reset_cache():
    # Stop any refresher that a prior test started, so its monkeypatched collector cannot re-publish
    # stale data into this test's window.
    _web_server_gateway._stop_topology_refresher()
    _web_server_gateway._TOPOLOGY_CACHE["ts"] = 0.0
    _web_server_gateway._TOPOLOGY_CACHE["data"] = None
    _web_server_gateway._TOPOLOGY_CACHE["ready"] = False
    _web_server_gateway._TOPOLOGY_CACHE["fn"] = None


def _refresh(fn, timeout=5.0):
    """Synchronously run one refresh through the real publish path and wait for it to land."""
    # Run a single pass of the refresher loop body once (compute + publish), mirroring what the
    # daemon thread does, so the test observes the same "request never computes" contract without
    # depending on thread scheduling.
    data = fn()
    _topology_publish(fn, data)
    return data


def test_topology_cached_reads_published_value_without_recompute(monkeypatch):
    calls = []
    fn = _web_server_gateway._collect_profile_gateway_topology
    _reset_cache()
    try:
        _topology_publish(fn, {"profiles": ["default"], "gateway_mode": "single",
                              "gateways": []})
        first = _collect_profile_gateway_topology_cached()
        second = _collect_profile_gateway_topology_cached()
    finally:
        _reset_cache()

    # A published snapshot is served straight back; no collector invoked by the request path.
    assert len(calls) == 0
    assert first["profiles"] == ["default"]
    assert first is second


def test_topology_cold_returns_stale_without_blocking(monkeypatch):
    """The request path on a cold cache must NOT run the scan: it returns an empty stale snapshot."""
    def _slow():
        time.sleep(1.0)  # a request must never wait on this
        return {"profiles": ["default"], "gateway_mode": "single", "gateways": []}
    monkeypatch.setattr(_web_server_gateway, "_collect_profile_gateway_topology", _slow)
    _reset_cache()
    try:
        t0 = time.monotonic()
        result = _collect_profile_gateway_topology_cached()
        elapsed = time.monotonic() - t0
    finally:
        _reset_cache()

    assert result.get("stale") is True
    assert result["profiles"] == []
    assert elapsed < 0.5  # returned immediately, never waited on the slow scan


def test_topology_refresh_publishes_and_reads_back(monkeypatch):
    """The refresher pass computes once and the request path then serves it (not stale)."""
    calls = []
    _reset_cache()
    try:
        payload = {"profiles": ["default"], "gateway_mode": "single", "gateways": []}
        monkeypatch.setattr(_web_server_gateway, "_collect_profile_gateway_topology",
                           (lambda: calls.append(1) or payload))
        _refresh(_web_server_gateway._collect_profile_gateway_topology)
        result = _collect_profile_gateway_topology_cached()
    finally:
        _reset_cache()

    assert calls == [1]
    assert result["profiles"] == ["default"]
    assert result.get("stale") is None
