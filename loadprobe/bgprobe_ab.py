#!/usr/bin/env python3
"""bgprobe_ab.py — A/B замер шлюза для карточки «фоновая рутина шлюза в отдельный срез».

Один и тот же скрипт для окна ДО и ПОСЛЕ. Каждые SAMPLE_S окна пишет одну строку:
    ts; gate_cpu_interval_s; persist_cpu_interval_s; shortlive_interval_s; shortlive_frac
где
- gate_cpu_interval_s    — delta cgroup usage_usec шлюза за интервал (с) = весь CPU, включая
                          короткоживущих детей.
- persist_cpu_interval_s — delta суммы se.sum_exec_runtime по ТЕКУЩЕ живых потоков/процессов
                          cgroup шлюза за интервал: только устойчивые потоки, попавшие в обе
                          границы.
- shortlive_interval_s  = gate − persist (CPU, что дали процессы/потоки, которых нет в обеих
                          границах = короткоживущие дети).
- shortlive_frac         = shortlive/gate (доля короткоживущих в CPU cgroup за интервал).

В конце — сводка: медиана и пик (p99) gate_cpu и shortlive_frac за окно. То же окно даёт
критерий 3 (gate CPU медиана/пик) и критерий 2 (shortlive_frac).

Использование:
    python3 bgprobe_ab.py <window_s> out <label>
Записывает по одной строке-посылке каждые 10 с в stdout через ';'. Числа — только инструмент.
"""
import time, sys, json

CGROUP_ROOT = "/sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service/app.slice"
GATE = f"{CGROUP_ROOT}/hermes-gateway.service"
WINDOW = float(sys.argv[1]) if len(sys.argv) > 1 else 600.0
LABEL = sys.argv[2] if len(sys.argv) > 2 else "unknown"

def cgroup_usage():
    try:
        for l in open(f"{GATE}/cpu.stat"):
            if l.startswith("usage_usec "):
                return int(l.split()[1])
    except OSError:
        return None
    return None

def mem_pids():
    try:
        return [int(x) for x in open(f"{GATE}/cgroup.procs").read().split()]
    except OSError:
        return []

def persistent_runtime_usec():
    """Сумма se.sum_exec_runtime по всем живым потокам процессов cgroup."""
    total = 0
    for p in mem_pids():
        tdir = f"/proc/{p}/task"
        try:
            tids = os_listdir(tdir)
        except OSError:
            continue
        for t in tids:
            try:
                with open(f"{tdir}/{t}/schedstat") as f:
                    v = f.read().split()
                if v:
                    total += int(v[0])  # se.sum_exec_runtime, nanoseconds
            except (OSError, IndexError, ValueError):
                pass
    return total

import os
def os_listdir(d):
    return os.listdir(d)

start_t = time.time()
start_gate = cgroup_usage()
start_pers = persistent_runtime_usec()
prev_gate, prev_pers, prev_w = start_gate, start_pers, start_t
gate_samples = []
frac_samples = []
rows = 0
t0 = time.time()

def emit(gate_s, pers_s, frac):
    print(f"{time.strftime('%H:%M:%S')};{gate_s:.3f};{pers_s:.3f};{max(0.0, gate_s - pers_s):.3f};{frac:.4f}", flush=True)

while time.time() - t0 < WINDOW:
    time.sleep(10)
    now_gate = cgroup_usage()
    now_pers = persistent_runtime_usec()
    now_t = time.time()
    dt = now_t - prev_w
    if dt > 0 and prev_gate is not None and now_gate is not None:
        gate_s = max(0, now_gate - prev_gate) / 1e6       # usage_usec -> s
        pers_s = max(0, now_pers - prev_pers) / 1e9       # schedstat ns -> s
        frac = (gate_s - pers_s) / gate_s if gate_s > 1e-4 else 0.0
        emit(gate_s, pers_s, frac)
        gate_samples.append(gate_s)
        frac_samples.append(frac)
        rows += 1
    prev_gate, prev_pers, prev_w = now_gate, now_pers, now_t

s = sorted(gate_samples)
fs = sorted(frac_samples)
summary = {
    "label": LABEL,
    "window_s": WINDOW,
    "rows": rows,
    "gate_cpu_s_median": round(s[len(s)//2], 4) if s else None,
    "gate_cpu_s_p99": round(s[int(len(s)*0.99)-1], 4) if s else None,
    "gate_cpu_s_max": round(s[-1], 4) if s else None,
    "shortlive_frac_median": round(fs[len(fs)//2], 4) if fs else None,
    "shortlive_frac_max": round(fs[-1], 4) if fs else None,
    "shortlive_frac_p99": round(fs[int(len(fs)*0.99)-1], 4) if fs else None,
}
print(json.dumps(summary))
