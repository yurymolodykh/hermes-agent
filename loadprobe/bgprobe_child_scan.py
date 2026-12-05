#!/usr/bin/env python3
"""bgprobe_child_scan.py — охарактеризовать короткоживущие дети внутри cgroup шлюза.

Окно замера: считаем рождения процессов в cgroup шлюза (cgroup.procs), их
время жизни и вклад в CPU (delta cpu.stat). Используется чтобы решить, каким
механизмом гнать фоновые рутины в hermes-bg.slice (router vs spawn-time).

Источники — /proc и файлы cgroup. Только чтение.
"""
import time, collections, sys, json

CGROUP_ROOT = "/sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service/app.slice"
GATE = f"{CGROUP_ROOT}/hermes-gateway.service"
WINDOW = float(sys.argv[1]) if len(sys.argv) > 1 else 60.0
POLL = float(sys.argv[2]) if len(sys.argv) > 2 else 0.1

def snap():
    try:
        return set(int(x) for x in open(f"{GATE}/cgroup.procs").read().split())
    except OSError:
        return set()

def procinfo(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            st = f.read()
        comm = st[st.index('(')+1:st.index(')')]
        rest = st[st.index(')')+2:].split()
        return (int(rest[19]), comm, int(rest[0]))  # starttime, comm, ppid
    except (OSError, ValueError, IndexError):
        return None

def cpu_usec():
    try:
        for l in open(f"{GATE}/cpu.stat"):
            if l.startswith("usage_usec "):
                return int(l.split()[1])
    except OSError:
        return None
    return None

last_live = {p: procinfo(p) for p in snap()}
births = {}  # pid -> [start_wall, starttime]
t0 = time.time()
start_cpu = cpu_usec()
while time.time() - t0 < WINDOW:
    cur = {p: procinfo(p) for p in snap()}
    for p, info in cur.items():
        if info is None:
            continue
        prev = last_live.get(p)
        if prev is None or (p in births and births[p][1] != info[0]):
            births[p] = [time.time(), info[0]]
    for p in list(births):
        if p not in cur:
            births[p].append(time.time() - births[p][0])
    last_live = cur
    time.sleep(POLL)
end_cpu = cpu_usec()
for p, rec in list(births.items()):
    if len(rec) == 2:
        rec.append(time.time() - rec[0])

agg = collections.Counter()
lifetimes = []
for p, rec in births.items():
    agg[rec[1]] += 1
    if len(rec) == 3:
        lifetimes.append(rec[2])
longer = sum(1 for l in lifetimes if l > 0.2)
srt = sorted(lifetimes)
out = {
    "window_s": WINDOW,
    "poll_s": POLL,
    "births_count": len(births),
    "by_comm": dict(agg),
    "longer_than_0.2s": longer,
    "median_lifetime_s": srt[len(srt)//2] if srt else None,
    "max_lifetime_s": srt[-1] if srt else None,
    "gateway_cpu_s": round((end_cpu - start_cpu) / 1e6, 3) if (start_cpu and end_cpu) else None,
}
print(json.dumps(out, indent=2))
