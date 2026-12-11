#!/usr/bin/env python3
"""analyze7.py — ФИНАЛЬНАЯ таблица атрибуции: реальные net-дельты start->end из дерева."""
import sys, glob, os, collections
out = sys.argv[1]
def mib(b): return b/1048576.0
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
print(f"ЭТАЛОН write_bytes: {proc_total/1048576:.1f} МиБ/{span:.0f}с = {gib_day(proc_total,span):.1f} ГиБ/сутки")
print("СИСТЕМА (diskstats nvme0n1, из comment оркестратора): 123.2 МиБ/60с = 173.3 ГиБ/сутки")

# net start->end для ВСЕХ путей (не только touch) — устойчивые приросты
start={}
for l in open(f"{out}/tree/start.tsv"):
    sp=l.rstrip('\n').split('\t')
    if len(sp)>=2: start[sp[0]]=int(sp[1])
end={}
for l in open(f"{out}/tree/end.tsv"):
    sp=l.rstrip('\n').split('\t')
    if len(sp)>=2: end[sp[0]]=int(sp[1])
# artifact: убрать собственный семплинг оркестратора
ART='/01-orchestrator/cache/scratch/attrib-t_0a2b4be1/'
rows=[]
for p, e in end.items():
    if ART in p and ('tree/' in p or p.endswith('io.log') or p.endswith('loadavg.log') or 'fd/' in p): continue
    d = e-start.get(p,0)
    if d>0: rows.append((p,d,'+'))
    elif d<0: rows.append((p,-d,'-'))
rows.sort(key=lambda r:-r[1])
netpos=sum(r[1] for r in rows if r[2]=='+')
print(f"\n=== РЕАЛЬНЫЙ NET-ПРИРОСТ размера по файлам ({dt}s) — то, что РАСТЁТ (видно по размеру) ===")
print(f"сумма net+ по всем файлам: {netpos/1048576:.1f} МиБ = {gib_day(netpos,dt):.1f} ГиБ/сутки")
print(f"(это лишь {100.0*netpos/proc_total:.0f} % от write_bytes — остальное перепись в стабильном размере)\n")
# сгруппируем по типу
cat=collections.defaultdict(lambda:[0,0])
for p,d,s in rows:
    base=p.split('/')
    if 'logs/' in p:
        if p.endswith('.jsonl'): k='logs/.jsonl'
        else: k='logs/*.log'
    elif p.endswith('.db-wal'): k='*.db-wal'
    elif p.endswith('.state.db') or '/state.db' in p or p.endswith('kanban.db') or p.endswith('lessons.db'): k='*.db'
    elif '/checkpoints/' in p: k='checkpoints/store/objects/*'
    elif '/worker-outboxes/' in p: k='worker-outboxes/*'
    elif p.endswith('.json') or p.endswith('.csv'): k='*.json/*.csv'
    else:
        # категория по профилю
        if '.hermes/profiles/' in p: k='profiles/прочее'
        else: k='прочее'
    cat[k][0]+=d; cat[k][1]+=1
print("=== АГРЕГАЦИЯ net-прироста по типу ===")
for k,v in sorted(cat.items(), key=lambda kv:-kv[1][0]):
    if v[0]>0:
        print(f"  {gib_day(v[0],dt):>8.2f} Г/сут  {mib(v[0]):>9.1f} МиБ/окно  n={v[1]:>4}  {k}")

print("\n=== ТОП-30 файлов по net-приросту ===")
for p,d,s in rows[:30]:
    print(f"  {gib_day(d,dt):>8.2f} Г/сут  {mib(d):>9.1f} МиБ/окно  {s} {p}")
