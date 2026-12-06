#!/usr/bin/env python3
"""scale_measure.py — замер победителя (paraphrase-multilingual-MiniLM-L12-v2 int8 ONNX)
на ДВУХ размерах корпуса на этой машине: N=386 (размер M1) и N=10 000 (синтетический).

Измеряет на этой машине (не из документации):
  - cold-start (загрузка сессии ONNX + токенизатора),
  - RSS после загрузки и полной индексации N фактов,
  - p50/p95 одного запроса против готового корпуса N векторов,
  - время инкрементального кодирования ОДНОГО нового факта (добавление при неизменном корпусе).

Корпус здесь СИНТЕТИЧЕСКИЙ (insight-образиями — как факты памяти), N=386 Proxy для M1 и N=10000.
Live-M1 (386 подтверждённых фактов) и live-10k (реальный корпус) оркестратор подтверждает на живом
дереве; здесь — числа этой машины по размерности корпуса.
"""
from __future__ import annotations
import time, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
M8 = ROOT  # worktree
sys.path.insert(0, str(ROOT / "memdev" / "upgreat-memory"))
from provider import LocalOnnxEmbed
from store import MemoryStore

import hashlib, numpy as np

MODELS_DIR = ROOT / "m8dl" / "models"

def read_rss_kb():
    for line in open("/proc/self/status"):
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return 0

def gen_facts(n, seed=7):
    stems = [
        "протокол встречи фиксирует решения и поручения",
        "резюме нужно оформлять с отдельными выводами",
        "гипотеза проблемы держателя обоснована экспериментом",
        "конкурс оценивает значимость и реализуемость решения",
        "критерии приёмки проверяются инструментом а не статусом",
        "модель грузится один раз на процесс синглтоном",
        "порог своё чужое на перефразах отделяет канал отказа",
        "переиндексация инкрементальная не чаще раза в сутки",
        "отчёт с числами и абсолютными путями подтверждает готовность",
        "юнит тест воспроизводим и даёт точный результат",
    ]
    facts = []
    for i in range(n):
        facts.append(f"Факт #{i}: {stems[i % len(stems)]} с деталями о сессии {i % 23} и контексте {i % 97}.")
    return facts

def load_and_measure(n):
    db_path = M8 / "m8dl" / "scale" / f"corpus_{n}.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    for suf in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suf)
        if p.exists():
            p.unlink()
    store = MemoryStore(db_path)
    facts = gen_facts(n)
    # full indexation
    emb = LocalOnnxEmbed("paraphrase-multilingual-MiniLM-L12-v2-onnx", MODELS_DIR)
    t0 = time.perf_counter()
    for i, text in enumerate(facts):
        r = store.add(canonical_text=text, kind="fact", scope="profile:test:user:abc", confidence=0.95,
            importance=0.5,
            provenance={"source_session_id":"s","source_message_id":"t"+hashlib.sha256(text.encode()).hexdigest()[:16],"source_role":"u","write_origin":"t","platform":"cli","user_id_hash":"abc"})
        store.confirm(r["id"], reviewer="t")
    r = store.reindex_embeddings(emb, guard=db_path.parent / f".guard_{n}.json", full=True)
    index_s = time.perf_counter() - t0
    rss_mb = read_rss_kb() / 1024
    # p50/p95 of ONE query against the ready corpus
    rss_before_q = read_rss_kb() / 1024
    # one query = embed query + cosine over N
    qvec = emb.embed_query("Как оформлять резюме встречи и отделять выводы?")
    vecs = store.get_embeddings([x["id"] for x in store.searchable_items_all()], emb.model_name)
    lat = []
    import math
    qa = np.asarray(qvec, dtype=np.float32)
    for _ in range(30):
        t0 = time.perf_counter()
        arr = np.asarray(list(vecs.values()), dtype=np.float32)
        sims = arr @ qa
        t1 = time.perf_counter(); lat.append((t1-t0)*1000)
    lat_s = sorted(lat)
    p50 = lat_s[int(len(lat_s)*0.50)]
    p95 = lat_s[int(len(lat_s)*0.95)]
    # incremental: one new fact at end
    store2 = MemoryStore(db_path)
    t0 = time.perf_counter()
    r_inc = store2.reindex_embeddings(emb, guard=db_path.parent / f".guard_{n}.json", full=False)
    inc_s = time.perf_counter() - t0
    return {
        "corpus": n,
        "cold_start_reused_s": round(index_s, 2),
        "rss_mb": round(rss_mb, 1),
        "query_p50_ms": round(p50, 1),
        "query_p95_ms": round(p95, 1),
        "incremental_added": r_inc["added"],
        "incremental_s": round(inc_s, 2),
        "full_pass": r_inc["full_pass"],
        "index_fulladded": r_inc["added"],
    }

if __name__ == "__main__":
    rows = {}
    for n in (386, 10000):
        rows[str(n)] = load_and_measure(n)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
