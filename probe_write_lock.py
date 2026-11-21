"""Measure how long a writer actually waits for the state.db write lock, live.

BEGIN IMMEDIATE takes the WAL write lock up front; a rollback releases it. Nothing is written.
This is the observation the card asks for: "duration of write-lock holding", measured, not argued.
"""
import sqlite3, time, statistics, sys

DB = "/home/hermes/.hermes/state.db"
SAMPLES = int(sys.argv[1]) if len(sys.argv) > 1 else 300
BUDGET = float(sys.argv[2]) if len(sys.argv) > 2 else 65.0

waits, failures = [], 0
conn = sqlite3.connect(DB, timeout=BUDGET, isolation_level=None)
conn.execute("PRAGMA busy_timeout=%d" % int(BUDGET * 1000))
for i in range(SAMPLES):
    t0 = time.monotonic()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        waits.append(time.monotonic() - t0)
    except sqlite3.Error as exc:
        failures += 1
        waits.append(time.monotonic() - t0)
        print("  sample %d error: %s" % (i, exc))
    time.sleep(0.2)

waits.sort()
over = lambda th: sum(1 for w in waits if w >= th)
print("samples=%d failures=%d" % (len(waits), failures))
print("min %.3fs  median %.3fs  p90 %.3fs  p99 %.3fs  max %.3fs"
      % (waits[0], statistics.median(waits), waits[int(len(waits) * .9)],
         waits[int(len(waits) * .99)], waits[-1]))
for th in (0.1, 1.0, 5.0, 20.0, 60.0):
    print("  write-lock wait >= %5.1fs: %d" % (th, over(th)))
