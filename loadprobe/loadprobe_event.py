#!/usr/bin/env python3
"""
loadprobe_event.py — записать маркер события в events/events-<day>.tsv.

Использование:
    loadprobe_event.py <type> <note>
    type ∈ {loadtest_start, loadtest_end, maintenance, work_refusal, manual}
Формат строки: ISO_TIME;type;note
События читает loadprobe_daily.py, чтобы подписывать пики load>8 и считать окна.
"""

import sys
from pathlib import Path

DATA_DIR = Path("/home/hermes/.hermes/profiles/02-hermes-platform/durable/loadprobe")

VALID = {"loadtest_start", "loadtest_end", "maintenance", "work_refusal", "manual"}


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in VALID:
        print("usage: loadprobe_event.py <type> <note> | type in " + ",".join(sorted(VALID)))
        return 2
    etype = sys.argv[1]
    note = " ".join(sys.argv[2:])
    import time
    day = time.strftime("%Y-%m-%d")
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    (DATA_DIR / "events").mkdir(parents=True, exist_ok=True)
    with open(DATA_DIR / "events" / f"events-{day}.tsv", "a") as fh:
        fh.write("%s;%s;%s\n" % (ts, etype, note))
    print(f"EVENT_OK {ts};{etype};{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
