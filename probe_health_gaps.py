
import re,glob,datetime
lines=[]
for f in ["/home/hermes/.hermes/logs/agent.log","/home/hermes/.hermes/logs/agent.log.1"]:
    try: lines+=open(f,encoding="utf-8",errors="replace").read().splitlines()
    except OSError: pass
ts=[]
for l in lines:
    if "GET /health" in l:
        m=re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d+)",l)
        if m:
            ts.append(datetime.datetime.strptime(m.group(1),"%Y-%m-%d %H:%M:%S").replace(microsecond=int(m.group(2))*1000))
ts.sort()
gaps=[]
for a,b in zip(ts,ts[1:]):
    d=(b-a).total_seconds()
    if d>120: gaps.append((a,b,d))
print("health probes:",len(ts),"window",ts[0] if ts else None,"..",ts[-1] if ts else None)
print("gaps >120s:")
for a,b,d in gaps: print(f"  {a} -> {b}  {d:.0f}s")
