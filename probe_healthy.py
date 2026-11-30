"""Criterion-2 control: the configured backend answers normally -> response must be unchanged by the patch.

C1 deterministic: a fake healthy provider is injected at the real resolution seam
(agent.web_search_registry.get_provider), so web_search_tool runs its normal path (slicing, JSON dump)
and never reaches rescue. The FULL response JSON is dumped for a byte diff between pre- and post-patch.
C2 live: a plain query with no engine operator, no fixtures.
"""
import json, sys, time
from unittest.mock import patch
from tools import web_tools

web_tools._ensure_web_plugins_loaded()
import tools.web_tools_rescue as _r
print("MODULE rescue =", _r.__file__, "| annotates:", hasattr(_r, "_annotate_degraded"))

stamp = int(time.time())
records = []


class HealthyProvider:
    name = "searxng"
    display_name = "Healthy fixture"

    def supports_search(self):
        return True

    def search(self, query, limit):
        return {
            "success": True,
            "data": {
                "web": [
                    {"title": f"Fixture result {i}", "url": f"https://example.com/{i}", "description": "fixture", "position": i + 1}
                    for i in range(int(limit))
                ]
            },
        }


def dump(tag, raw):
    out = json.loads(raw)
    print("=== " + tag)
    print(raw)
    records.append({"tag": tag, "raw": raw, "parsed_keys": sorted(out.keys())})
    return out


with patch("agent.web_search_registry.get_provider", lambda name: HealthyProvider()), \
     patch("agent.web_search_registry.get_active_search_provider", lambda: HealthyProvider()):
    dump("C1 healthy configured backend (deterministic fixture)", web_tools.web_search_tool(
        f"healthy fixture query {stamp}", limit=3))

dump("C2 live plain query, no engine operator", web_tools.web_search_tool(
    f"python asyncio tutorial {stamp}", limit=3))

with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(records, f, ensure_ascii=False, indent=2)
print("\nsaved:", sys.argv[1])
