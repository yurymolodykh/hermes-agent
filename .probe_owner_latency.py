"""Measure the owner's control-socket latency (the gate's own probe) under live load."""
import statistics
import sys
import time

sys.path.insert(0, ".")

from hermes_cli import kanban_db_load_gate as g

print("loadavg:", open("/proc/loadavg").read().strip(), "cores:", g.cpu_count())
print("ceiling:", g.configured_load_ceiling(), "probe_timeout:", g.configured_probe_timeout())
samples = []
for i in range(10):
    started = time.monotonic()
    try:
        elapsed = g.probe_owner(1.5)
    except Exception as exc:  # noqa: BLE001
        print(f"sample {i}: EXC {type(exc).__name__}: {exc}")
        continue
    wall = time.monotonic() - started
    samples.append(elapsed if elapsed is not None else wall)
    print(f"sample {i}: probe={elapsed if elapsed is None else round(elapsed, 4)} s"
          f"  wall={round(wall, 4)} s  load={open('/proc/loadavg').read().split()[0]}")
    time.sleep(0.5)
if samples:
    print(f"n={len(samples)} min={min(samples)*1000:.2f} ms median={statistics.median(samples)*1000:.2f} ms "
          f"max={max(samples)*1000:.2f} ms  timeout=1500 ms")
print("verdict:", g.spawn_gate())
