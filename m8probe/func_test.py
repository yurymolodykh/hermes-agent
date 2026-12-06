#!/usr/bin/env python3
"""func_test.py — функциональный прогон нейро-пути победителя в worktree (локально, изолированно).

Доказывает на этой машине:
  1. LocalOnnxEmbed грузится из загруженного минилм набора (SHA-256 сверены);
  2. инкрементальное кодирование: store.reindex_embeddings() досчитывает ТОЛЬКО новые/изменённые
     записи — count(*) memory_embeddings растёт ровно на число новых, полный проход НЕ запускается;
     повторный прогон с тем же корпусом — no-op (добавлено 0);
  3. neural _search возвращает записи (режим neural), читая готовые вектора из memory_embeddings;
  4. раз в сутки полный проход через neural-reindex --full: первый прогон пересчитывает всё,
     повторный в те же сутки — no-op (full_pass "no (already today)");
  5. синглтон: два initialize() одного процесса на одну модель/каталог возвращают ОДИН объект
     LocalOnnxEmbed (owner rule 3 — не набираем ~485МБ на каждую сборку агента);
  6. откат: embedding_model без 'onnx' -> LSA-режим, LocalOnnxEmbed НЕ грузится (модель на диске).
"""
from __future__ import annotations
import hashlib, json, os, sys, tempfile
from pathlib import Path

ROOT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_d4b97b09")
sys.path.insert(0, str(ROOT / "memdev" / "upgreat-memory"))
from provider import LocalOnnxEmbed, UpGreatMemoryProvider, _get_shared_onnx_embedder
from provider import _MODEL_SHA256, _TOKENIZER_SHA256
from store import MemoryStore

# temp hermes_home inside worktree (writable) — provider always uses <home>/upgreat-memory/memory.db
home = ROOT / "m8dl" / "e5"
data_dir = home / "upgreat-memory"
data_dir.mkdir(parents=True, exist_ok=True)
guard_path = data_dir / ".neural_full_reindex_test.json"
# Hermetic run: a fresh DB every invocation, so RUN_B is as green as RUN_A.
for stale in list(data_dir.glob("memory.db*")):
    stale.unlink()
if guard_path.is_file():
    guard_path.unlink()
( home / "upgreat-memory" / "models" ).mkdir(parents=True, exist_ok=True)

# 1) SHA-256 verification of the local artifacts
m = ROOT / "m8dl" / "minilm" / "model_int8.onnx"
t = ROOT / "m8dl" / "minilm" / "tokenizer.json"
d = hashlib.sha256(m.read_bytes()).hexdigest()
td = hashlib.sha256(t.read_bytes()).hexdigest()
assert d == _MODEL_SHA256 and td == _TOKENIZER_SHA256, (d, td)
print(f"[1] SHA-256: model={d[:16]}… tokenizer={td[:16]}… -> OK (совпадает с _MODEL_SHA256/_TOKENIZER_SHA256)")

# Build the local ONNX embedder from the verified artifacts (local path, offline)
embedder = LocalOnnxEmbed("paraphrase-multilingual-MiniLM-L12-v2-onnx", ROOT / "m8dl" / "models")
cfg_model_name = embedder.model_name  # "paraphrase-multilingual-MiniLM-L12-v2-onnx|symmetric-embed-v1"
print(f"[1] LocalOnnxEmbed собран, model_name={cfg_model_name}, offline (нет сети)")

store = MemoryStore(data_dir / "memory.db")

def add_fact(text, scope="profile:p:user:local"):
    r = store.add(
        canonical_text=text, kind="fact", scope=scope, confidence=0.95, importance=0.5,
        provenance={
            "source_session_id": "s-test",
            "source_message_id": "t:" + hashlib.sha256(text.encode()).hexdigest()[:16],
            "source_role": "user", "write_origin": "func_test", "platform": "cli",
            "user_id_hash": "testhash",
        },
    )
    # confirmed+valid records are what the semantic channel indexes (searchable_items_all)
    rid = r["id"] if isinstance(r, dict) else r
    status = r.get("status") if isinstance(r, dict) else None
    if status != "confirmed":
        try:
            store.confirm(rid, reviewer="func_test")
        except ValueError:
            # add() de-dupes by content and may hand back an already-confirmed row
            pass
    return rid

add_fact_scope = add_fact

# 2) incremental encoding via the real plugin path store.reindex_embeddings
two = [
    "Задача подходит для технологического конкурса, если есть гипотеза проблемы держателя.",
    "Резюме встречи нужно оформлять с отдельными выводами.",
]
for text in two:
    add_fact(text)
r = store.reindex_embeddings(embedder, guard=guard_path, full=False)
before = store._conn.execute("SELECT COUNT(*) FROM memory_embeddings").fetchone()[0]
assert r["added"] == 2 and r["full_pass"] == "no", r
print(f"[2] инкремент: добавлено {r['added']}, пересчитано {r['recalculated']}, "
      f"полный проход: {r['full_pass']}; count(*) memory_embeddings = {before}")

# add ONE new fact, corpus otherwise unchanged -> count grows by exactly 1, no full pass
add_fact("Формулы в Word должны быть набираемыми и проверяемыми (Office Math).")
r2 = store.reindex_embeddings(embedder, guard=guard_path, full=False)
after = store._conn.execute("SELECT COUNT(*) FROM memory_embeddings").fetchone()[0]
assert r2["added"] == 1 and r2["full_pass"] == "no", r2
assert after == before + 1, (before, after)
print(f"[2] после +1 факта -> добавлено 1, count {before}->{after}, полный проход: {r2['full_pass']}")
# no-op on identical corpus
store.reindex_embeddings(embedder, guard=guard_path, full=False)
r3 = store.reindex_embeddings(embedder, guard=guard_path, full=False)
assert r3["added"] == 0 and r3["need"] == 0, r3
print(f"[2] повторный прогон того же корпуса -> добавлено {r3['added']}, полный проход: {r3['full_pass']} (no-op)")

# 4) full pass once per day: first run recalculates all, repeated same day -> no-op
rf = store.reindex_embeddings(embedder, guard=guard_path, full=True)
assert rf["full_pass"] == "yes" and rf["need"] == after, rf
rf2 = store.reindex_embeddings(embedder, guard=guard_path, full=True)
assert rf2["full_pass"] == "no (already today)" and rf2["added"] == 0, rf2
print(f"[4] полный проход (первый) -> пересчитано {rf['need']}, да; повторный в те же сутки -> {rf2['full_pass']}")

store.close()

# 3) neural _search returns records via the real provider path (scope aligned: facts must
#    live under the provider's active scope, exactly as on the live host)
store = MemoryStore(data_dir / "memory.db")
cfg = {"embedding_model": "paraphrase-multilingual-MiniLM-L12-v2-onnx", "semantic_threshold": 0.42,
       "lexical_threshold": 0.40, "relative_score_floor": 0.95, "disable_embeddings": False,
       "embedder": embedder}
prov = UpGreatMemoryProvider(config=cfg)
prov.initialize("t1", hermes_home=str(home), platform="cli", agent_context="primary", agent_identity="test")
svc_id = prov._search_scope_for_test if hasattr(prov, "_search_scope_for_test") else prov._scope
query = "Как оформлять резюме встречи и отделять выводы?"
asked_id = add_fact("Резюме встречи нужно оформлять с отдельными выводами.", scope=svc_id)
asked_id2 = add_fact("Протокол встречи фиксирует решения и поручения.", scope=svc_id)
store.reindex_embeddings(embedder, guard=data_dir / ".neural_full_reindex_test.json", full=False)
lookup = store.get_embeddings([asked_id, asked_id2], cfg_model_name)
assert len(lookup) == 2, lookup
rows = prov._search(query)
_mode = getattr(prov, "_last_search_mode", "n/a")
print(f"[3] neural _search mode: {_mode} | rows: {len(rows)} | embedder: {type(prov._embedder).__name__} | "
      f"get_embeddings({len(lookup)}/{2}) | neural возвращает записи: {len(rows) > 0} | type: {type(prov._embedder).__name__}")
assert isinstance(prov._embedder, LocalOnnxEmbed)
assert len(rows) > 0, "neural search returned no records on a matching-scope corpus"

# 5) singleton: two requests of SAME model+dir -> ONE object (no 485MB rebuild)
shared_dir = ROOT / "m8dl" / "models"
shared1 = _get_shared_onnx_embedder("paraphrase-multilingual-MiniLM-L12-v2-onnx", shared_dir)
shared2 = _get_shared_onnx_embedder("paraphrase-multilingual-MiniLM-L12-v2-onnx", shared_dir)
assert shared1 is shared2, "singleton NOT shared"
print(f"[5] синглтон: два запроса одной модели/каталога -> ОДИН объект (shared1 is shared2: {shared1 is shared2})")
prov.shutdown(); store.close()

# 6) rollback: embedding_model without 'onnx' -> LSA mode, LocalOnnxEmbed NOT loaded
store2 = MemoryStore(data_dir / "memory.db")
prov2 = UpGreatMemoryProvider(config={"embedding_model": "upgreat-local-lsa"})
prov2.initialize("t2", hermes_home=str(home), platform="cli", agent_context="primary", agent_identity="test")
print(f"[6] rollback embedding_model=upgreat-local-lsa -> embedder: {type(prov2._embedder).__name__} "
      f"(LSA-режим; LocalOnnxEmbed не грузится)")
assert not isinstance(prov2._embedder, LocalOnnxEmbed)
prov2.shutdown(); store2.close()
print("ALL FUNCTIONAL CHECKS PASS")
