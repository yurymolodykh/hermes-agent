#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_probe_lsa.py — run the official baseline battery against the local-LSA provider.
Runs the SAME 10 probes and P@1/P@3 metrics as durable/rgz/memory-upgrade/baseline_probe.py,
with local-LSA semantics enabled (disable_embeddings=False)."""
import sys, os, time, csv, io, hashlib, argparse
ap = argparse.ArgumentParser()
ap.add_argument("--home", default="/home/hermes/.hermes/profiles/01-orchestrator")
ap.add_argument("--plugin", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "upgreat-memory"))
ap.add_argument("--disable", action="store_true", help="run in lexical-only (rollback) mode")
ap.add_argument("--latency-runs", type=int, default=3, help="extra prefetch runs on warm index")
args = ap.parse_args()

home = os.path.abspath(args.home)
identity = os.path.basename(home.rstrip("/"))
for mod in ("provider","store","retrieval","policy","lsa_semantic"):
    sys.modules.pop(mod, None)
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
sys.path.insert(0, args.plugin)
import provider as UP

CONFIG = {"disable_embeddings": args.disable, "prefetch_top_k":1, "prefetch_max_chars":1200, "auto_confirm":True}
PROBES = [
    ("Время в отчётах — МСК или какой часовой пояс?","UTC+3"),
    ("Права sudo у root/пользователя hermes?","NOPASSWD"),
    ("Какая TG-политика для миссий (dual-lane)?","dual-lane"),
    ("Где лежат материалы РГЗ для RAG (Nextcloud, папка)?","07_RAG"),
    ("Какие хосты в tailnet, что за t480s?","t480s"),
    ("Лицензионная чистота прототипов — приоритет владельца?","лицензионная"),
    ("В документах разрешены галочки ✗/✖ наравне с ✓?","Редполитика"),
    ("Можно ли запрашивать материалы eLibrary?","eLibrary"),
    ("Что произошло с локальной моделью Ollama на хосте?","Ollama"),
    ("Когда разрешён или запрещён рестарт шлюза?","Рестарт"),
]
prov = UP.UpGreatMemoryProvider(config=dict(CONFIG))
prov.initialize("probe", hermes_home=home, agent_identity=identity, user_id="local", agent_context="primary", platform="probe")
print("# provider embedder:", type(prov._embedder).__name__ if prov._embedder else None)
# warm
prov.prefetch(PROBES[0][0])
out = io.StringIO(); w = csv.writer(out, lineterminator="\n")
w.writerow(["query","expected_marker","P1","P3","lat_prefetch_ms","lat_search_ms","verdict"])
for q,marker in PROBES:
    t0=time.time(); p1=prov.prefetch(q, session_id="probe"); lat1=(time.time()-t0)*1000
    t0=time.time()
    try: rows=prov._search(q, top_k=3)
    except Exception: rows=[]
    lat3=(time.time()-t0)*1000
    m=marker.lower()
    hit1=m in (p1 or "").lower()
    hit3=m in " ".join((r.get("canonical_text") or "") for r in rows).lower()
    verdict = "PASS" if hit1 else ("P3" if hit3 else "MISS")
    w.writerow([q,marker,"1" if hit1 else "0","1" if hit3 else "0",f"{lat1:.1f}",f"{lat3:.1f}",verdict])
print(out.getvalue(), end="")
data=list(csv.reader(io.StringIO(out.getvalue())))
p1h=sum(1 for r in data[1:] if len(r)>2 and r[2]=="1"); p3h=sum(1 for r in data[1:] if len(r)>3 and r[3]=="1")
print(f"# P@1: {p1h}/{len(data)-1}  P@3: {p3h}/{len(data)-1}")
# latency on warm index
lats=[]
for _ in range(args.latency_runs):
    t0=time.time(); prov.prefetch(PROBES[0][0], session_id="probe"); lats.append((time.time()-t0)*1000)
import statistics
print(f"# warm prefetch p50={statistics.median(lats):.1f}ms p95_latency({len(lats)})")
