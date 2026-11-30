import json, sys, time
from unittest.mock import patch
from tools import web_tools
from plugins.web import keyless_mcp

web_tools._ensure_web_plugins_loaded()
print("MODULE tools.web_tools =", web_tools.__file__)
print("MODULE keyless_mcp    =", keyless_mcp.__file__)
import tools.web_tools_rescue as _r
print("MODULE rescue         =", _r.__file__, "| annotates:", hasattr(_r, "_annotate_degraded"))
stamp = int(time.time())
out_records = []


def run(tag, query, fixture=None):
    if fixture is None:
        raw = web_tools.web_search_tool(query, limit=3)
    else:
        with patch.object(keyless_mcp, "search_with_failover", lambda *a, **k: json.loads(json.dumps(fixture))):
            raw = web_tools.web_search_tool(query, limit=3)
    out = json.loads(raw)
    d = out.get("data") or {}
    rec = {
        "tag": tag,
        "query": query,
        "success": out.get("success"),
        "degraded": out.get("degraded"),
        "top_status": out.get("status"),
        "data_status": d.get("status"),
        "rescued_from": d.get("rescued_from"),
        "fallback_from": d.get("fallback_from"),
        "served_by": d.get("served_by"),
        "rows": len(d.get("web") or []),
        "backend_error": str(d.get("backend_error"))[:300] if d.get("backend_error") else None,
        "notice": str(out.get("notice"))[:300] if out.get("notice") else None,
        "error": str(out.get("error"))[:300] if out.get("error") else None,
        "keys_top": sorted(out.keys()),
    }
    print("=== " + tag)
    for k, v in rec.items():
        print(f"  {k}: {v}")
    out_records.append(rec)
    return rec


run("VBROKEN !google (configured engine refuses, rescue ring answers)", "!google hermes agent " + str(stamp))
run("VHEALTHY !brave (engine alive, rescue not needed)", "!brave hermes agent " + str(stamp))
run(
    "VEMPTY engines down + rescue answers with zero rows",
    "!google nothing at all " + str(stamp),
    fixture={"success": True, "data": {"web": [], "served_by": "keenable"}},
)

with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(out_records, f, ensure_ascii=False, indent=2)
print("\nsaved:", sys.argv[1])
