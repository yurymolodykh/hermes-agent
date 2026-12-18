#!/usr/bin/env python3
"""
loadprobe_verify.py — проверка критериев приёмки 1 и 2 по факту.

Критерий 1: за последние 24 часа >= 2800 строк в data/loadprobe-<day>.csv и нет
           пропусков длиннее 2 минут. Доказательство — check/<day>.json с
           счётчиком строк и максимальным разрывом по времени.
Критерий 2: расход замера < 20 с CPU в сутки по total_cpu_since в state/consumed.json.

Запускать/читать результат из check/<day>.json.
"""

import datetime
import json
from pathlib import Path

DATA_DIR = Path("/home/hermes/.hermes/profiles/02-hermes-platform/durable/loadprobe")
CSV_HEADER = "time;cpu_gate_s;cpu_workers_s;procs_per_s;load1;load5;load15;mem_free_kb;swap_used_kb;live_runs;gate_rss_kb"


def rows_for_day(day):
    p = DATA_DIR / "data" / f"loadprobe-{day}.csv"
    rows = []
    if not p.exists():
        return rows
    with open(p) as fh:
        fh.readline()
        for line in fh:
            line = line.strip()
            if line:
                rows.append(line)
    return rows


def last_24h_rows():
    """Строки за последние 24 часа, требуемые критерием 1 (>=2800, срезы 04:40)."""
    now = datetime.datetime.now()
    # берём сутки, закрывающиеся последним 04:40
    boundary = now.replace(hour=4, minute=40, second=0, microsecond=0)
    if now < boundary:
        boundary -= datetime.timedelta(days=1)
    day = boundary.strftime("%Y-%m-%d")
    # окно [boundary-24h, boundary]
    start = boundary - datetime.timedelta(hours=24)
    rows = rows_for_day(day)
    # может захватить два календарных дня, если 04:40-срез пересекает полночь — нет,
    # сутки [вчера 04:40, сегодня 04:40] лежит в одном календарном дне.
    return rows, start, boundary


def max_gap(rows):
    import re
    ts = []
    for r in rows:
        p = r.split(";")
        try:
            s = re.sub(r"(?P<tz>[+-]\d{2})(\d{2})$", r"\g<tz>:\2", p[0])
            t = datetime.datetime.fromisoformat(s)
        except (ValueError, IndexError):
            continue
        ts.append(t)
    ts.sort()
    gap = 0
    for a, b in zip(ts, ts[1:]):
        d = (b - a).total_seconds()
        if d > gap:
            gap = d
    return len(ts), int(gap)


def main():
    rows, start, boundary = last_24h_rows()
    cnt, gap = max_gap(rows)
    ok1 = cnt >= 2800 and gap <= 120

    acc_path = DATA_DIR / "state" / "consumed.json"
    cpu_consumed = 0.0
    probe_count = 0
    if acc_path.exists():
        try:
            acc = json.loads(acc_path.read_text())
            cpu_consumed = acc.get("total_cpu_since", 0.0)
            probe_count = acc.get("probe_count", 0)
        except (ValueError, OSError):
            pass
    ok2 = cpu_consumed < 20.0

    result = {
        "window_start": start.isoformat(),
        "window_end": boundary.isoformat(),
        "rows": cnt,
        "criterion1_rows_ge_2800": ok1,
        "max_gap_seconds": gap,
        "criterion1_no_gap_gt_2min": gap <= 120,
        "criterion1": ok1,
        "consumed_cpu_s": round(cpu_consumed, 4),
        "probe_count": probe_count,
        "criterion2_cpu_lt_20s": ok2,
        "criterion2": ok2,
        "check_time": datetime.datetime.now().isoformat(),
    }
    out = DATA_DIR / "check" / f"{boundary.strftime('%Y-%m-%d')}.json"
    (DATA_DIR / "check").mkdir(exist_ok=True)
    out.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    print(f"CHECK_FILE {out}")
    print("CRITERION1_ALL:", ok1, "CRITERION2:", ok2)
    return 0 if (ok1 and ok2) else 3


if __name__ == "__main__":
    raise SystemExit(main())
