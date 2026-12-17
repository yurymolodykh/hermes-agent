#!/usr/bin/env python3
"""Проверка поиска на стенде с общим кэшем: два профиля, одинаковое содержимое.

Запускается в подпроцессе с PYTHONPATH на плагин рабочей копии; печатает
результаты memory_extended search для обоих профилей стенда и признак того,
что семантика читалась из общего кэша (retrieval_reason=hybrid).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(sys.argv[1])
PROVIDER_HOME = Path(sys.argv[2])


def run(profile: str) -> dict:
    home = ROOT / "profiles" / profile
    sys.path.insert(0, str(PROVIDER_HOME))
    from provider import UpGreatMemoryProvider

    prov = UpGreatMemoryProvider({"disable_embeddings": False, "prefetch_top_k": 1,
                                  "prefetch_max_chars": 1200, "auto_confirm": True})
    prov.initialize("probe", hermes_home=home, agent_identity=profile,
                    user_id="local", agent_context="primary", platform="probe")
    out = {}
    for q in ("решение владельца", "карточка проверяется замером"):
        data = json.loads(prov.handle_tool_call("memory_extended", {"action": "search", "content": q, "top_k": 3}))
        out[q] = {"count": data.get("count"), "ids": [r["id"] for r in data.get("results", [])],
                  "reasons": [r.get("retrieval_reason") for r in data.get("results", [])]}
    embedder = prov._embedder
    emb_info = {"type": type(embedder).__name__, "cache_dir": str(getattr(embedder, "cache_dir", "")),
                "pointer_dir": str(getattr(embedder, "_pointer_dir", "")),
                "current_signature": embedder.current_signature(),
                "vectors_in_cache": len(prov._cached_vectors),
                "semantic_loaded": prov._load_fresh_lsa_vectors()} if embedder is not None else {}
    prov.shutdown()
    return {"profile": profile, "embedder": emb_info, "searches": out}


print(json.dumps([run(p) for p in ("p1", "p2")], ensure_ascii=False, indent=2))
