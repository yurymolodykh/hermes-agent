#!/usr/bin/env python3
"""measure.py — независимый замер int8 ONNX-энкодеров на этой машине (не из документации).

Корпус: 20 эталонных фактов (expected из ru_memory_v1.json) + 40 фактов-вопросов из ru_memory_v2.json
(=60 фактов). recall@3: каждый из 20 запросов v1 ищет СВОЙ канонический факт в топ-3 (без самосовпадения —
запрос not в корпусе). false-sub: v2 40 отриц + 10 hard, макс. косинус >= threshold -> подстановка.
Также p50/p95 на запрос, холодный старт, RSS, размер на диске.
"""
from __future__ import annotations
import os, sys, json, time, argparse
from tokenizers import Tokenizer
import onnxruntime as ort
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
M8 = ROOT
BENCH_V1 = os.path.join(ROOT, "memdev", "upgreat-memory", "benchmarks", "ru_memory_v1.json")
BENCH_V2 = os.path.join(ROOT, "memdev", "upgreat-memory", "benchmarks", "ru_memory_v2.json")

MODELS = {
    "multilingual-e5-small": {
        "dir": os.path.join(M8, "m8dl", "e5"), "file": "model_qint8_avx512_vnni.onnx", "tok": "tokenizer.json",
        "prefix_query": "query: ", "prefix_doc": "passage: ", "dim": 384,
    },
    "paraphrase-minilm-L12-v2": {
        "dir": os.path.join(M8, "m8dl", "minilm"), "file": "model_int8.onnx", "tok": "tokenizer.json",
        "prefix_query": "", "prefix_doc": "", "dim": 384,
    },
    "distiluse-multiling": {
        "dir": os.path.join(M8, "m8dl", "distiluse"), "file": "model_qint8_avx512.onnx", "tok": "tokenizer.json",
        "prefix_query": "", "prefix_doc": "", "dim": 768,
    },
}

def read_rss_kb():
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except Exception:
        pass
    return 0

def embed(sess, tok, text, prefix=""):
    enc = tok.encode(prefix + text)
    ids = enc.ids
    if len(ids) == 0:
        ids = [0]
    n = len(ids)
    inp = {
        "input_ids": np.asarray([ids], dtype=np.int64),
        "attention_mask": np.asarray([[1] * n], dtype=np.int64),
    }
    if any(i.name == "token_type_ids" for i in sess.get_inputs()):
        inp["token_type_ids"] = np.zeros((1, n), dtype=np.int64)
    out = sess.run(None, inp)[0]
    mask = inp["attention_mask"].astype(np.float32)
    emb = (out[0] * mask[:, :, None]).sum(1) / np.maximum(mask.sum(1)[:, None], 1e-9)
    emb = emb[0]
    nrm = np.linalg.norm(emb)
    return emb / nrm if nrm > 0 else emb

def measure(name, spec, corpus, pos_pairs, neg_queries, hard_queries, threshold):
    d = spec["dir"]
    model_path = os.path.join(d, spec["file"])
    tok_path = os.path.join(d, spec["tok"])
    disk_mb = (os.path.getsize(model_path) + os.path.getsize(tok_path)) / 1e6

    t0 = time.perf_counter()
    sess = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
    tok = Tokenizer.from_file(tok_path)
    cold = time.perf_counter() - t0
    rss_mb = read_rss_kb() / 1024

    corp_q = [t for t, _ in pos_pairs]          # 20 запросов (НЕ в корпусе фактов)
    corp_f = corpus                                  # 20 expected + 40 v2 факт-вопросов
    dvec = np.stack([embed(sess, tok, t, spec["prefix_doc"]) for t in corp_f])

    lat = []
    for q, _ in pos_pairs:
        t0 = time.perf_counter(); embed(sess, tok, q, spec["prefix_query"]); lat.append((time.perf_counter()-t0)*1000)
    # note: also re-embed queries (разные от фактов) — добавка замеров запроса
    for q in neg_queries:
        t0 = time.perf_counter(); embed(sess, tok, q, spec["prefix_query"]); lat.append((time.perf_counter()-t0)*1000)
    lat_s = sorted(lat)
    p50 = lat_s[min(len(lat_s)-1, int(len(lat_s)*0.50))]
    p95 = lat_s[min(len(lat_s)-1, int(len(lat_s)*0.95))]

    # recall@3: v1 запрос -> его expected-факт в топ-3 фактов
    # expected-факт позиция = его индекс в corp_f (первые 20 = expected в том же порядке, что pos_pairs)
    recall3 = 0
    pos_hit = 0
    for i, (q, exp) in enumerate(pos_pairs):
        qv = embed(sess, tok, q, spec["prefix_query"])
        sims = dvec @ qv
        order = np.argsort(-sims)[:3]
        if i in order:
            recall3 += 1
        if float(np.max(sims)) >= threshold:
            pos_hit += 1
    fs_neg = sum(1 for q in neg_queries if float(np.max(dvec @ embed(sess, tok, q, spec["prefix_query"]))) >= threshold)
    fs_hard = sum(1 for q in hard_queries if float(np.max(dvec @ embed(sess, tok, q, spec["prefix_query"]))) >= threshold)
    return {
        "model": name, "dim": spec["dim"], "disk_mb": round(disk_mb, 1),
        "cold_start_s": round(cold, 2), "rss_mb": round(rss_mb, 1),
        "lat_ms": {"p50": round(p50, 1), "p95": round(p95, 1)},
        "recall@3": f"{recall3}/{len(pos_pairs)}", "recall3_rate": round(recall3/len(pos_pairs), 3),
        "pos_hit@thr": f"{pos_hit}/{len(pos_pairs)}", "pos_hit_rate": round(pos_hit/len(pos_pairs), 3),
        "neg_false_sub": f"{fs_neg}/{len(neg_queries)}", "neg_false_sub_rate": round(fs_neg/len(neg_queries), 3),
        "hard_false_sub": f"{fs_hard}/{len(hard_queries)}", "hard_false_sub_rate": round(fs_hard/len(hard_queries), 3),
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--threshold", type=float, default=0.50)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    v1 = json.load(open(BENCH_V1, encoding="utf-8"))
    v2 = json.load(open(BENCH_V2, encoding="utf-8"))
    pos_pairs = v1["positives"]            # 20 (query, expected)
    corpus = [e for _, e in v1["positives"]] + [x["query"] for x in v2["positives"]]  # 20+40=60
    neg_queries = v2["negatives"]
    hard_queries = v2["hard"]
    rows = []
    for name in [m for m in a.models.split(",") if m]:
        r = measure(name, MODELS[name], corpus, pos_pairs, neg_queries, hard_queries, a.threshold)
        rows.append(r)
        print(json.dumps(r, ensure_ascii=False))
        json.dump(rows, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "measure_result.json"), "w"), ensure_ascii=False, indent=2)
    print("WROTE measure_result.json")

if __name__ == "__main__":
    main()
