import collections
import glob
import math
import sys

DATA = (sys.argv[1] if len(sys.argv) > 1 else "data").rstrip("/")
ser = collections.defaultdict(list)
for f in sorted(glob.glob(f"{DATA}/fd/*.tsv")):
    for line in open(f):
        p=line.rstrip('\n').split('\t')
        if len(p)!=4: continue
        sm=p[3].split()
        if len(sm)!=2: continue
        ser[p[2]].append((float(p[0]), int(sm[0]), int(sm[1])))
for v in ser.values(): v.sort()
TOK = open(f"{DATA}/io.log").read().split(); s=[]; i=0
while i+3<len(TOK):
    try: ts=float(TOK[i])
    except ValueError: i+=1; continue
    if TOK[i+1]=='write_bytes:': s.append((ts,int(TOK[i+2]))); i+=5
    else: i+=1
def wal_before(path, ts):
    best=0
    for t,sz,_ in ser.get(path+'-wal') or []:
        if t<=ts: best=sz
    return min(best,16*1048576)
events=[]
for path,arr in ser.items():
    if not path.endswith('/state.db'): continue
    prev=None
    for ts,sz,mt in arr:
        if prev is not None and mt!=prev: events.append((ts, wal_before(path,ts), path))
        prev=mt
events.sort()
AUTO=1000*4096
TOP={24,49}
rows=[]
for k in range(1,len(s)):
    if k in TOP: continue
    lo,hi=s[k-1][0],s[k][0]
    wb=s[k][1]-s[k-1][1]
    n=sum(1 for e in events if lo<=e[0]<hi)
    upl=sum(2*e[1] for e in events if lo<=e[0]<hi)
    rows.append((wb,n,upl))
tot=sum(r[0] for r in rows); totn=sum(r[1] for r in rows); totu=sum(r[2] for r in rows)
print(f"спокойных интервалов {len(rows)}; write={tot/1048576:.1f} МиБ; событий чекпойнта={totn}; модель upper={totu/1048576:.1f} МиБ")
print(f"нижняя граница (4 МиБ×2 × {totn} событий) = {totn*2*AUTO/1048576:.1f} МиБ = {100*totn*2*AUTO/tot:.0f} % измеренного")
print(f"верхняя граница = {100*totu/tot:.0f} % измеренного")
def corr(x,y):
    n=len(x); mx=sum(x)/n; my=sum(y)/n
    sx=math.sqrt(sum((a-mx)**2 for a in x)); sy=math.sqrt(sum((b-my)**2 for b in y))
    return 0 if sx==0 or sy==0 else sum((a-mx)*(b-my) for a,b in zip(x,y))/(sx*sy)
print(f"корреляция write_bytes ↔ число чекпойнт-событий: r={corr([r[1] for r in rows],[r[0] for r in rows]):+.3f}")
print(f"корреляция write_bytes ↔ верхняя граница объёма: r={corr([r[2] for r in rows],[r[0] for r in rows]):+.3f}")
# интервалы спокойные без событий: сколько там записи
noev=[r for r in rows if r[1]==0]
print(f"\nспокойных интервалов БЕЗ чекпойнт-событий: {len(noev)}; их write={sum(r[0] for r in noev)/1048576:.1f} МиБ "
      f"({100*sum(r[0] for r in noev)/tot:.0f} % спокойной записи), в среднем {sum(r[0] for r in noev)/len(noev)/1048576:.2f} МиБ/интервал")
evi=[r for r in rows if r[1]>0]
print(f"спокойных интервалов С событиями: {len(evi)}; их write={sum(r[0] for r in evi)/1048576:.1f} МиБ "
      f"({100*sum(r[0] for r in evi)/tot:.0f} %), в среднем {sum(r[0] for r in evi)/len(evi)/1048576:.2f} МиБ/интервал "
      f"на {sum(r[1] for r in evi)/len(evi):.1f} события")
