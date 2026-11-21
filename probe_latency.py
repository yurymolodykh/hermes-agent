
import re,glob,statistics
pat=re.compile(r"API call #\d+:.*?latency=([\d.]+)s")
vals=[]
for f in glob.glob("/home/hermes/.hermes/profiles/*/logs/agent.log*"):
    if f.endswith(".gz"): continue
    try: t=open(f,encoding="utf-8",errors="replace").read()
    except OSError: continue
    vals+= [float(x) for x in pat.findall(t)]
vals.sort()
print("successful API calls measured:",len(vals))
if vals:
    print("min %.1f  median %.1f  p90 %.1f  p99 %.1f  max %.1f"%(vals[0],statistics.median(vals),vals[int(len(vals)*.9)],vals[int(len(vals)*.99)],vals[-1]))
    for th in (110,180,300,600,900):
        n=sum(1 for v in vals if v>th)
        print(f"  calls slower than {th}s: {n} ({100*n/len(vals):.1f}%)")
