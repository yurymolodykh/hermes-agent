"""Sample the state.db write lock: who holds it, and for how long (criterion 1 evidence)."""
import os, sys, time, sqlite3, collections

DBS = sys.argv[1:] or ["/home/hermes/.hermes/profiles/03-software-engineer/state.db",
                       "/home/hermes/.hermes/profiles/02-hermes-platform/state.db",
                       "/home/hermes/.hermes/state.db"]
SECONDS = float(os.environ.get("PROBE_SECONDS", "45"))

sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_93130d4b")
from hermes_state_lockowners import state_db_write_lock_holders

report = {}
for db in DBS:
    if not os.path.exists(db):
        report[db] = "absent"
        continue
    # BEGIN IMMEDIATE with a short patience: measures real wait, does not disturb the store.
    waits, failures = [], 0
    seen = collections.Counter()
    deadline = time.time() + SECONDS
    while time.time() < deadline:
        held = state_db_write_lock_holders(db)
        if held:
            seen.update(held)
        t0 = time.monotonic()
        try:
            conn = sqlite3.connect(db, timeout=0.0, isolation_level=None)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")
            conn.close()
            waits.append(time.monotonic() - t0)
        except sqlite3.OperationalError as exc:
            failures += 1
            seen[f"REFUSED: {exc}"] += 1
        time.sleep(0.25)
    waits.sort()
    report[db] = {
        "size_mb": round(os.path.getsize(db) / 1e6, 1),
        "samples": len(waits) + failures,
        "refusals": failures,
        "max_wait_s": round(waits[-1], 3) if waits else 0.0,
        "p99_wait_s": round(waits[int(len(waits) * .99)], 3) if waits else 0.0,
        "holders_seen": dict(seen.most_common(6)),
        "sidecars_present": [s for s in ("-wal", "-shm") if os.path.exists(db + s)],
    }
for db, r in report.items():
    print(db)
    if isinstance(r, str):
        print("   ", r)
        continue
    for k, v in r.items():
        print(f"    {k}: {v}")
