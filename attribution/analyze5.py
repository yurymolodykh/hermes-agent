#!/usr/bin/env python3
"""analyze5.py — ПРАВИЛЬНЫЙ разбор fd: 4-е поле = 'size mtime' (stat -c '%s %Y')."""
import sys, glob, os, collections
out = sys.argv[1]
def gib_day(b, dt): return b/1073741824.0/dt*86400.0
win = dict(tok.split('=') for tok in open(f"{out}/window.txt").read().split())
t0,t1=int(win['T0']),int(win['T1']); dt=max(t1-t0,1)
toks=open(f"{out}/io.log").read().split()
wbs=[]; i=0
while i+3<len(toks):
    try: ts=float(toks[i])
    except ValueError: i+=1; continue
    if toks[i+1]=='write_bytes:': wbs.append((ts,int(toks[i+2]))); i+=5
    else: i+=1
proc_total=wbs[-1][1]-wbs[0][1]; span=wbs[-1][0]-wbs[0][0]
print(f"эталон write_bytes: {proc_total/1048576:.1f} МиБ/{span:.0f}с = {gib_day(proc_total,span):.1f} ГиБ/сутки")

per=collections.defaultdict(dict)   # path -> {ts: (size,mtime)}
for f in glob.glob(f"{out}/fd/*.tsv"):
    for line in open(f):
        p=line.rstrip('\n').split('\t')
        if len(p)<4: continue
        ts=float(p[0]); path=p[2]
        sm=p[3].split()
        if len(sm)<2: continue
        size=int(sm[0]); mtime=float(sm[1])
        cur=per[path]
        if ts not in cur or size>cur[ts][0]: cur[ts]=(size,mtime)

print("\n=== WAL/база: РАСТУЩИЙ размер между fd-срезами ===")
rows=[]
for path,snaps in per.items():
    ss=sorted(snaps)
    if len(ss)<2: continue
    growth=0; rewrites=0
    prev=snaps[ss[0]][0]
    for t in ss[1:]:
        s=snaps[t][0]
        if s>prev: growth+=s-prev
        prev=s
    lo=min(snaps[t][0] for t in ss); hi=max(snaps[t][0] for t in ss)
    if growth>0 or (hi>lo):
        rows.append((path,growth,hi-lo,hi,lo,len(ss)))
rows.sort(key=lambda r:-r[1])
tot=sum(r[1] for r in rows)
print(f"сумма +приростов: {tot/1048576:.1f} МиБ")
for path,g,rng,hi,lo,n in rows[:40]:
    print(f"  {gib_day(g,dt):>8.2f} Г/сут  +{g/1048576:>7.1f} МиБ  rng={rng:>8}  hi={hi:>9}  n={n:>3}  {path}")

# общее da размеров по категории (что вообще открыто)
print("\n=== Самые большие открытые файлы (hi) ===")
big=sorted(per.items(), key=lambda kv:-max(v[0] for v in kv[1].values()))[:25]
for path,snaps in big:
    hi=max(s[0] for s in snaps.values())
    print(f"  {hi:>12}  {path}")
