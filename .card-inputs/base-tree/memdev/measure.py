import sys, os, psutil, statistics
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_1100fedd/memdev/upgreat-memory")
import provider as UP
prov = UP.UpGreatMemoryProvider(config=dict({"disable_embeddings": False, "prefetch_top_k": 1}))
prov.initialize("mem", hermes_home="/home/hermes/.hermes/profiles/01-orchestrator", agent_identity="01-orchestrator", user_id="local", platform="m")
prov.prefetch("Какая TG-политика для миссий (dual-lane)?", session_id="m")
proc = psutil.Process(os.getpid())
# warm latency sample
import time
lats=[]
q="Какая TG-политика для миссий (dual-lane)?"
for _ in range(30):
    t0=time.time(); prov.prefetch(q, session_id="m"); lats.append((time.time()-t0)*1000)
lats.sort()
p50=statistics.median(lats); p95=lats[int(len(lats)*0.95)]
print("RSS_MB_after_init=", round(proc.memory_info().rss/1048576,1))
print(f"warm prefetch n={len(lats)} p50={p50:.1f}ms p95={p95:.1f}ms")
