import sys, os, json, time
sys.path.insert(0, '/home/hermes/.hermes/lib/runtime-pylibs')
sys.path.insert(0, '/home/hermes/.hermes/plugins/upgreat-memory')
from pathlib import Path

data = json.loads(Path('/home/hermes/.hermes/hermes-agent/memdev/upgreat-memory/benchmarks/ru_memory_v2.json').read_text(encoding='utf-8'))

from provider import UpGreatMemoryProvider
config = {"semantic_threshold":0.42,"lexical_threshold":0.40,"relative_score_floor":0.95,
          "prefetch_top_k":5,"prefetch_max_chars":5000,
          "embedding_model":"upgreat-local-lsa"}
NEW = {"56f64ac20d7440cd818f974efeaf719d","5f7126ad7e7c498dabb86c7099bae838"}
prov = UpGreatMemoryProvider(config=config)
prov.initialize("bench_r1", hermes_home="/home/hermes/.hermes", platform="cli",
                 agent_context="primary", agent_identity="01-orchestrator")

pos=data["positives"]; neg=data["negatives"]; hard=data["hard"]
r1=r3=rec=0; appeared=[]
for item in pos:
    rows = prov._search(item["query"], top_k=5)
    hit_ids = {r.get("id") for r in rows}
    if hit_ids & NEW: appeared.append(("pos",item["query"][:30], list(hit_ids & NEW)))
    r1 += int(any(r.get("id")==item["id"] for r in rows[:1]))
    r3 += int(any(r.get("id")==item["id"] for r in rows[:3]))
    rank = next((i for i,r in enumerate(rows,1) if r.get("id")==item["id"]), None)
    rec += (1.0/rank if rank else 0.0)
fn = 0
for q in neg:
    rows = prov._search(q, top_k=5)
    if {r.get("id") for r in rows} & NEW: appeared.append(("neg",q[:30], list({r.get("id") for r in rows}&NEW)))
    fn += int(bool(rows))
fh = 0
for q in hard:
    rows = prov._search(q, top_k=5)
    if {r.get("id") for r in rows} & NEW: appeared.append(("hard",q[:30], list({r.get("id") for r in rows}&NEW)))
    fh += int(bool(rows))
n=len(pos)
print("AFTER (LSA path, shared corpus, incl. 2 new records)")
print(f"recall@1={r1/n:.3f} recall@3={r3/n:.3f} mrr={rec/n:.3f}")
print(f"neg_false_sub={fn}/{len(neg)} ({fn/len(neg):.1%})  hard_false_sub={fh}/{len(hard)}")
print("new-record-appearances (must be 0 for quality-not-dropped):", appeared if appeared else "NONE")
prov.shutdown()
