import sys, os, psutil, statistics, time
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_1100fedd/memdev/upgreat-memory")
import provider as UP
prov = UP.UpGreatMemoryProvider(config=dict({"disable_embeddings": False, "prefetch_top_k": 1}))
prov.initialize("mem", hermes_home="/home/hermes/.hermes/profiles/01-orchestrator", agent_identity="01-orchestrator", user_id="local", platform="m")
# warm once, discard
prov.prefetch("Какая TG-политика для миссий (dual-lane)?", session_id="m")
proc = psutil.Process(os.getpid())
rss = proc.memory_info().rss/1048576
q="Какая TG-политика для миссий (dual-lane)?"
lats=[]
for _ in range(30):
    t0=time.time(); prov.prefetch(q, session_id="m"); lats.append((time.time()-t0)*1000)
lats.sort()
p50=statistics.median(lats); p95=lats[int(len(lats)*0.95)]
print(f"RSS_MB_after_init={rss:.1f}")
print(f"warm prefetch n=30 p50={p50:.1f}ms p95={p95:.1f}ms min={lats[0]:.1f} max={lats[-1]:.1f}")
