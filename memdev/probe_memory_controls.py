#!/usr/bin/env python3
"""Контрольные замеры памяти до/после: число записей, ключевые записи, контрольные поиски.

Только чтение: провайдер создаётся и вызывается action=search (без record_retrieval).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(os.environ.get("MEM_ROOT") or "/home/hermes/.hermes")
PLUGIN = Path(os.environ.get("MEM_PLUGIN") or "/home/hermes/.hermes/profiles/01-orchestrator/plugins/upgreat-memory")

QUERIES = [
    "решение владельца 17.12.2026",
    "порядок приёмки карточки",
    "правило про канбан",
    "как откатить изменение",
    "память профилей",
]
PROFILES = ["01-orchestrator", "01-aleksei-tumanov"]


def snapshot_profile(name: str) -> dict:
    home = ROOT / "profiles" / name
    data_dir = home / "upgreat-memory"
    db = data_dir / "memory.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    tabs = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
    counts = {}
    for t in tabs:
        try:
            counts[t] = con.execute(f"select count(*) from {t}").fetchone()[0]
        except Exception as exc:
            counts[t] = f"ERR:{exc}"
    rows = con.execute("select id, canonical_text, scope, status from memory_items order by id").fetchall()
    key_digest = hashlib.sha256(
        "\n".join(f"{r['id']}|{r['canonical_text']}|{r['scope']}|{r['status']}" for r in rows).encode()
    ).hexdigest()
    con.close()

    if str(PLUGIN) not in sys.path:
        sys.path.insert(0, str(PLUGIN))
    if str(ROOT / "hermes-agent") not in sys.path:
        sys.path.insert(0, str(ROOT / "hermes-agent"))
    os.environ.setdefault("HERMES_HOME", str(home))
    from provider import UpGreatMemoryProvider

    from ruamel.yaml import YAML

    cdata = YAML(typ="safe").load((home / "config.yaml").read_text("utf-8")) or {}
    cfg = dict((cdata.get("memory") or {}).get("upgreat_memory") or {})
    prov = UpGreatMemoryProvider(cfg)
    prov.initialize(session_id="acceptance-probe", hermes_home=home, agent_identity=name,
                    agent_context="primary", platform="probe")
    results = {}
    for q in QUERIES:
        out = prov.handle_tool_call("memory_extended", {"action": "search", "content": q, "top_k": 3})
        data = json.loads(out)
        results[q] = {
            "count": data.get("count"),
            "ids": [r.get("id") for r in data.get("results", [])],
            "texts": [(r.get("canonical_text") or "")[:120] for r in data.get("results", [])],
            "scores": [round(float(r.get("score") or 0), 4) for r in data.get("results", [])],
            "reasons": [r.get("retrieval_reason") for r in data.get("results", [])],
        }
    prov.shutdown()
    return {
        "profile": name,
        "table_counts": counts,
        "memory_items_count": counts.get("memory_items"),
        "key_digest": key_digest,
        "searches": results,
        "current_index_sig": (data_dir / "current_index.sig").read_text("utf-8").strip()
        if (data_dir / "current_index.sig").is_file() else None,
        "index_files": sorted(p.name for p in data_dir.glob("lsa_index_*")),
    }


def main(out: str) -> int:
    snap = {name: snapshot_profile(name) for name in PROFILES}
    Path(out).write_text(json.dumps(snap, ensure_ascii=False, indent=2), "utf-8")
    for name, s in snap.items():
        print(name, "items=", s["memory_items_count"], "digest=", s["key_digest"][:16],
              "sig=", (s["current_index_sig"] or "-")[:12], "files=", len(s["index_files"]))
        for q, r in s["searches"].items():
            print("   ", q[:34], "->", r["count"], r["ids"], r["reasons"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "probe.json"))
