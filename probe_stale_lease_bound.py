"""Verify the stale threshold is lease-bounded, using the real resolvers on the real profile config."""
import os, sys, json

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_93130d4b")
os.environ.setdefault("HERMES_HOME", "/home/hermes/.hermes/profiles/02-hermes-platform")

from agent import turn_facade_lease as lease_mod
from agent import chat_completion_helpers as helpers
from hermes_cli.timeouts import get_provider_stale_timeout

print("LEASE_TTL_SECONDS       =", lease_mod.LEASE_TTL_SECONDS)
print("MAX_STREAM_STALE_SECONDS=", lease_mod.MAX_STREAM_STALE_SECONDS)

# 1. The configured value that caused the incident, fed through the real clamp.
for configured in (110.0, 180.0, 900.0):
    print(f"  configured stale={configured:>5.0f}s -> bounded {helpers._bound_stale_to_lease(configured):>5.0f}s")

# 2. Real resolver through a minimal agent object (no network): local branch uses the config file.
from types import SimpleNamespace
from run_agent import AIAgent
from agent.chat_completion_helpers import _StreamingCall


class Probe:
    """Real AIAgent with the network parts unused; only the stale resolvers run."""

    def __init__(self, base_url, provider="letovo", model="deepseek-v4-flash"):
        self.base_url = base_url
        self._base_url = base_url
        self.provider = provider
        self.model = model
        self.api_mode = "chat_completions"
        self.api_kwargs = {"model": model, "messages": [{"role": "user", "content": "hi"}]}
        self.run_budget_seconds = None
        self._run_budget_started_at = None

    pass
    _compute_non_stream_stale_timeout = AIAgent._compute_non_stream_stale_timeout
    _resolved_api_call_stale_timeout_base = AIAgent._resolved_api_call_stale_timeout_base
    _stale_timeout_is_explicit = AIAgent._stale_timeout_is_explicit

    def _stream(self):
        """Drives the real _resolve_stale_timeout, which sets _stream_stale_timeout."""
        holder = SimpleNamespace(agent=self, api_kwargs=self.api_kwargs)
        holder._stream_stale_timeout = None
        holder._resolve_stale_timeout = _StreamingCall._resolve_stale_timeout.__get__(holder)
        holder._resolve_stale_timeout()
        return holder._stream_stale_timeout


print("\nReal resolver, profile 02 config (provider letovo: stale_timeout_seconds=900):")
print("  provider stale lookup =", get_provider_stale_timeout("letovo", "deepseek-v4-flash"))

for label, base_url in (("cloud (llm.letovo.site)", "https://llm.letovo.site/openai"),
                        ("local loopback (127.0.0.1)", "http://127.0.0.1:8080/v1")):
    p = Probe(base_url)
    stream_val = p._stream()
    non_stream = p._compute_non_stream_stale_timeout(p.api_kwargs)
    ok = stream_val <= lease_mod.MAX_STREAM_STALE_SECONDS and non_stream <= lease_mod.MAX_STREAM_STALE_SECONDS
    print(f"  {label:<26} stream={stream_val:>7.1f}s  non_stream={non_stream:>7.1f}s  "
          f"{'OK (under lease)' if ok else 'FAIL — EXCEEDS LEASE'}")

# 3. The invariant itself, stated as the card requires.
assert lease_mod.MAX_STREAM_STALE_SECONDS < lease_mod.LEASE_TTL_SECONDS
print(f"\ninvariant: MAX_STREAM_STALE_SECONDS < LEASE_TTL_SECONDS -> "
      f"{lease_mod.MAX_STREAM_STALE_SECONDS} < {lease_mod.LEASE_TTL_SECONDS} -> OK")
