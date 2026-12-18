#!/usr/bin/env python3
"""
loadprobe_collect.py — непрерывный замер нагрузки платформы Hermes.

Каждые 30 секунд дописывает одну строку CSV:
    time; cpu_gate_s; cpu_workers_s; procs_per_s; load1; load5; load15;
    mem_free_kb; swap_used_kb; live_runs; gate_rss_kb

    time          — ISO-8601 + local TZ (Europe/Moscow)
    cpu_gate_s    — CPU за интервал в секундах, из delta cpu.stat.usage_usec
                    cgroup шлюза hermes-gateway.service
    cpu_workers_s — суммарный CPU за интервал (с) по всем hermes-worker-*.scope
    procs_per_s   — число новых процессов в секунду = delta /proc/stat processes / dt
    load1/5/15    — из /proc/loadavg
    mem_free_kb   — MemFree из /proc/meminfo
    swap_used_kb  — SwapTotal - SwapFree
    live_runs     — число живых прогонов = кол-во строк tasks со статусом running
                    по всем базам доски (корневой + базы профилей)
    gate_rss_kb   — VmRSS главного процесса шлюза (systemd MainPID)

Источники — только файлы cgroup и /proc/*, обхода процессов нет.
Расход замера — единицы секунд CPU в час.

Кумулятивные счётчики (usage_usec, processes) считаются дельтами от
state/state.json. Первый прогон, не имеющий предыдущей точки, пишет 0 в delta-поля,
чтобы не выдумывать интервал.
"""

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

CGROUP_ROOT = "/sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service/app.slice"
GATE_CG = f"{CGROUP_ROOT}/hermes-gateway.service"
DATA_DIR = Path(os.environ.get("LOADPROBE_DIR", "/home/hermes/.hermes/profiles/02-hermes-platform/durable/loadprobe"))
STATE = DATA_DIR / "state" / "state.json"

# Корень доски: ``<root>/kanban.db`` и ``<root>/profiles/*/kanban.db``. Явная константа,
# чтобы тесты могли подменить её на фикстуру; в проде это реальный домашний каталог.
BOARD_ROOT = Path("/home/hermes/.hermes")


def read_lines(path):
    with open(path) as fh:
        return fh.read().splitlines()


def cpu_usec(cgdir):
    """usage_usec из cpu.stat. Возвращает int или None."""
    try:
        for line in read_lines(f"{cgdir}/cpu.stat"):
            if line.startswith("usage_usec "):
                return int(line.split()[1])
    except OSError:
        pass
    return None


def worker_dirs():
    """Все worker-scope каталоги hermes-worker-*.scope под app.slice."""
    try:
        names = sorted(os.listdir(CGROUP_ROOT))
    except OSError:
        return []
    return [os.path.join(CGROUP_ROOT, n)
            for n in names if n.startswith("hermes-worker-") and n.endswith(".scope")]


def proc_stat_processes():
    for line in read_lines("/proc/stat"):
        if line.startswith("processes "):
            return int(line.split()[1])
    return None


def loadavg():
    parts = read_lines("/proc/loadavg")[0].split()
    return parts[0], parts[1], parts[2]


def meminfo():
    mem = {}
    for line in read_lines("/proc/meminfo"):
        k, _, rest = line.partition(":")
        mem[k] = int(rest.strip().split()[0])
    return mem


def gate_mainpid():
    # systemd-х магистраль: MainPID главного процесса шлюза
    try:
        out = os.popen("systemctl --user show hermes-gateway -p MainPID --value").read().strip()
        if out and out != "0":
            return int(out)
    except Exception:
        pass
    return None


def gate_rss_kb(pid):
    try:
        with open(f"/proc/{pid}/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        return None
    return None


def _board_dbs():
    """Все файлы досок: ``<root>/kanban.db`` и ``<root>/profiles/*/kanban.db``.

    Пустые и отсутствующие файлы включаются — они просто дают 0 строк.
    """
    dbs = [BOARD_ROOT / "kanban.db"]
    profiles = BOARD_ROOT / "profiles"
    try:
        for child in sorted(profiles.iterdir()):
            if child.is_dir():
                dbs.append(child / "kanban.db")
    except OSError:
        pass
    return dbs


def live_runs():
    """Число живых прогонов = кол-во строк ``tasks`` со ``status='running'`` по всем базам доски.

    Источник — сама доска, а не cgroup: исполнители запускаются дочерними процессами
    шлюза, а не отдельными systemd-скоупами, поэтому worker-cgroup-счётчик всегда 0.
    Чтение только read-only, с коротким таймаутом; любой сбой — fail-open (вернуть 0),
    чтобы замер никогда не падал и не блокировал запуск карточек.
    """
    total = 0
    for db in _board_dbs():
        total += _count_running(db)
    return total


def _count_running(db):
    try:
        if not db.is_file() or db.stat().st_size == 0:
            return 0
        cur = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0.5)
        try:
            row = cur.execute(
                "SELECT COUNT(*) FROM tasks WHERE status = 'running'"
            ).fetchone()
            return int(row[0]) if row else 0
        finally:
            cur.close()
    except Exception:
        # fail-open: недоступная/незнакомая база не должна ронять замер
        return 0


def collect_once():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "data").mkdir(exist_ok=True)
    (DATA_DIR / "state").mkdir(exist_ok=True)
    (DATA_DIR / "events").mkdir(exist_ok=True)
    (DATA_DIR / "summary").mkdir(exist_ok=True)
    (DATA_DIR / "check").mkdir(exist_ok=True)

    now = time.time()
    ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z")

    # --- состояния
    prev = {}
    if STATE.exists():
        try:
            prev = json.loads(STATE.read_text())
        except (ValueError, OSError):
            prev = {}
    prev_sources = prev.get("sources") or {}

    # --- CPU шлюза (delta)
    gate_cpu_now = cpu_usec(GATE_CG)
    gate_cpu_s = 0.0
    prev_gate = prev.get("gate_usec")
    if gate_cpu_now is not None and isinstance(prev_gate, int):
        gate_cpu_s = max(0, gate_cpu_now - prev_gate) / 1e6
    prev_gate_save = gate_cpu_now

    # --- CPU воркеров (сумма delta) + по-источникам для дневной топ-3.
    wdirs = worker_dirs()
    workers_cpu_now = 0
    src_delta = {}   # scope-name -> delta_usec за интервал
    for d in wdirs:
        u = cpu_usec(d)
        if u is not None:
            workers_cpu_now += u
            name = os.path.basename(d)
            other = prev_sources.get(name)
            if isinstance(other, int):
                src_delta[name] = max(0, u - other)
    workers_cpu_s = 0.0
    prev_w = prev.get("workers_usec_total")
    if isinstance(prev_w, int):
        workers_cpu_s = max(0, workers_cpu_now - prev_w) / 1e6
    prev_w_save = workers_cpu_now

    # --- процессы в секунду (delta /proc/stat)
    procs_now = proc_stat_processes()
    procs_per_s = 0.0
    prev_p = prev.get("procs")
    prev_t = prev.get("t")
    if procs_now is not None and isinstance(prev_p, int) and isinstance(prev_t, (int, float)):
        dt = now - prev_t
        if dt > 0:
            procs_per_s = max(0, procs_now - prev_p) / dt

    # --- load
    l1, l5, l15 = loadavg()

    # --- память
    mem = meminfo()
    mem_free = mem.get("MemFree")
    swap_used = mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)

    # --- живые прогоны: строки tasks со статусом running по всем базам доски
    live = live_runs()

    # --- RSS шлюза
    pid = gate_mainpid()
    rss = gate_rss_kb(pid)

    line = ("%s;%.3f;%.3f;%.4f;%s;%s;%s;%d;%d;%s;%s"
           % (ts_iso, gate_cpu_s, workers_cpu_s, procs_per_s, l1, l5, l15,
              mem_free if mem_free is not None else -1,
              swap_used if swap_used is not None else -1,
              live, rss if rss is not None else -1))

    # --- append to per-day csv (30-day rotation by date)
    day = time.strftime("%Y-%m-%d")
    csv_path = DATA_DIR / "data" / f"loadprobe-{day}.csv"
    if not csv_path.exists():
        csv_path.write_text("time;cpu_gate_s;cpu_workers_s;procs_per_s;load1;load5;load15;mem_free_kb;swap_used_kb;live_runs;gate_rss_kb\n")
    with open(csv_path, "a") as fh:
        fh.write(line + "\n")

    # --- persist state
    # sources: актуальные кумулятивные usec по каждому scope (для следующего delta и дневной топ-3)
    new_sources = {}
    for d in wdirs:
        u = cpu_usec(d)
        if u is not None:
            new_sources[os.path.basename(d)] = u
    # Пережившие предыдущее состояние тоже сохраняем с их useс, чтобы исчезнувший
    # за интервал scope не дал всплеска на следующем прогоне.
    for k, v in prev_sources.items():
        new_sources.setdefault(k, v)
    new_state = {
        "t": now,
        "gate_usec": prev_gate_save,
        "workers_usec_total": prev_w_save,
        "procs": procs_now,
        "sources": new_sources,
    }
    STATE.write_text(json.dumps(new_state))

    # --- побочный лог по-источникам за сутки (для дневного топ-3, критерий 3)
    if src_delta:
        srcfile = DATA_DIR / "data" / f"sources-{day}.tsv"
        with open(srcfile, "a") as fh:
            for name, d in sorted(src_delta.items(), key=lambda kv: -kv[1]):
                fh.write("%s\t%s\t%d\n" % (ts_iso, name, d))

    # --- CPU затрату самого замера пишем в свой аккумулятор (для критерия 2).
    # Замер измеряет собственного потребления через getrusage(RUSAGE_SELF):
    # сумма приращений utime+stime между прогонами накапливается в consumed.json.
    import resource
    acc_path = DATA_DIR / "state" / "consumed.json"
    try:
        acc = json.loads(acc_path.read_text())
    except (ValueError, OSError):
        acc = {}
    ru = resource.getrusage(resource.RUSAGE_SELF)
    cpu_now_s = ru.ru_utime + ru.ru_stime
    prev_cpu = acc.get("prev_cpu_s")
    if isinstance(prev_cpu, (int, float)):
        acc["total_cpu_since"] = acc.get("total_cpu_since", 0.0) + max(0.0, cpu_now_s - prev_cpu)
    acc["prev_cpu_s"] = cpu_now_s
    acc["t"] = now
    acc["probe_count"] = acc.get("probe_count", 0) + 1
    acc_path.write_text(json.dumps(acc))

    print(f"OK {line}")
    return 0


def main():
    """Режимы: разово (default) или --daemon (резидентный цикл каждые 30 с).

    Резидентный режим нужен, чтобы держать расход замера <20 с CPU в сутки
    (критерий 2): запуск свежего интерпретатора каждые 30 с стоил бы ~0.02 с × 2880
    ≈ 58 с/сутки. Резидентная петля делает один цикл за ~2-4 мс × 2880 ≈ 6-12 с/сутки.
    """
    if len(sys.argv) > 1 and sys.argv[1] == "--daemon":
        collect_once()  # первый прогон сразу, дальше цикл
        while True:
            time.sleep(30)
            try:
                collect_once()
            except Exception:
                # одиночный сбой цикла не роняет демона; следующий тик попробует вновь
                try:
                    print("collect_once error, next tick", file=sys.stderr)
                except Exception:
                    pass
        return 0
    return collect_once()


if __name__ == "__main__":
    sys.exit(main())
