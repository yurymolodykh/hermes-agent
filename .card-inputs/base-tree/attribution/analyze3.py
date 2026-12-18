#!/usr/bin/env python3
"""analyze3.py — атрибуция по АКТИВНЫМ писателям: mtime-обновления в new_*.tsv + WAL-вариации по fd."""
import sys, os, glob, collections, re
out = sys.argv[1]
def mib(b): return b/1048576.0
def gib_day(b, dt): return b/1073741824.0/dt*86400.0
win = dict(tok.split('=') for tok in open(f"{out}/window.txt").read().split())
t0,t1=int(win['T0']),int(win['T1']); dt=max(t1-t0,1)

toks = open(f"{out}/io.log").read().split()
wbs=[]; i=0
while i+3 < len(toks):
    try: ts=float(toks[i])
    except ValueError: i+=1; continue
    if toks[i+1]=='write_bytes:': wbs.append((ts,int(toks[i+2]))); i+=5
    else: i+=1
proc_total = wbs[-1][1]-wbs[0][1]; span=wbs[-1][0]-wbs[0][0]
print(f"эталон write_bytes: {mib(proc_total):.1f} МиБ/{span:.0f}с = {gib_day(proc_total,span):.1f} ГиБ/сутки")

# --- АКТИВНЫЕ ПИСАТЕЛИ: сколько раз путь появился в fd-снимках с РАЗНЫМ mtime, и вариация размера ---
# mtime меняется => файл реально писался (даже если размер вернулся)
print("\n=== АКТИВНЫЕ ПИСАТЕЛИ по mtime (из fd-снимков, path -> число разных mtime, диапазон mtime) ===")
mtime_changes = collections.defaultdict(set)
size_minmax = collections.defaultdict(lambda: [10**18,-1])
for f in glob.glob(f"{out}/fd/*.tsv"):
    for line in open(f):
        p=line.rstrip('\n').split('\t')
        if len(p)<5: continue
        path,size,mtime=p[2],p[3],p[4]
        try: size=int(size); mtime=float(mtime)
        except ValueError: continue
        mtime_changes[path].add(int(mtime))
        mm=size_minmax[path]; mm[0]=min(mm[0],size); mm[1]=max(mm[1],size)
# пути с меняющимся mtime = активные писатели
act=[]
for path,mt in mtime_changes.items():
    if len(mt)>=2:
        lo,hi=size_minmax[path]
        act.append((path,len(mt),hi-lo,lo,hi))
act.sort(key=lambda r:-r[2])
print(f"активных писателей (mtime поменялся): {len(act)}")
for path,n,var,lo,hi in act[:60]:
    print(f"  mtime-variations={n:>2}  size-var={var:>9} (lo={lo},hi={hi})  {path}")
print()

# --- агрегация по категориям: суммы размера-вариации по top-level каталогу ~/.hermes ---
print("=== СУММА size-вариации (hi-lo) по категории каталога ===")
cat = collections.defaultdict(lambda:[0,0])  # sum_var, count
for path,n,var,lo,hi in act:
    parts=path.split('/')
    # после /home/hermes/.hermes
    try: idx=parts.index('.hermes')
    except ValueError: key=path
    else:
        key='/'.join(parts[idx:idx+2])
        if parts[idx+1]=='profiles' and len(parts)>idx+2: key='profiles/'+parts[idx+2]
        elif parts[idx+1]=='profiles': key='profiles/'
    cat[key][0]+=var; cat[key][1]+=1
for k,v in sorted(cat.items(), key=lambda kv:-kv[1][0]):
    print(f"  {gib_day(v[0],dt):>9.2f} Г/сут  (files={v[1]:>4})  {k}")

# --- тоже по tree new_*: сколько раз файл попадал в новые-изменённые (индикатор write hotness) ---
print("\n=== ЧАСТОТА появлений в new_*.tsv (write hotness, top) + категория ===")
tcount=collections.Counter(); tsizes=collections.defaultdict(int)
for f in glob.glob(f"{out}/tree/new_*.tsv"):
    for line in open(f):
        p=line.rstrip('\n').split('\t')
        if len(p)<2: continue
        tcount[p[0]]+=1; tsizes[p[0]]=max(tsizes[p[0]],int(p[1]))
for path,c in tcount.most_common(40):
    print(f"  hit={c:>2}  size={tsizes[path]:>10}  {path}")
