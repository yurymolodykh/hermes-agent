"""Live probe of the kanban host-load gate against the real host (read-only)."""
import sys

sys.path.insert(0, ".")

from hermes_cli import kanban_db_load_gate as g

print("describe:", g.describe_gate())
print("sample:", g.sample_load())
print("loadavg:", open("/proc/loadavg").read().strip())
import os

print("cores:", g.cpu_count(), "os.cpu_count:", os.cpu_count())
print("verdict (live):", g.spawn_gate())

print("--- simulated overload (load 14.37 on 8 cores) ---")
print(g.spawn_gate(sample=g.LoadSample(load1=14.37, cores=8), probe_timeout=None))

print("--- simulated probe timeout ---")


def _boom(_t):
    raise TimeoutError("probe wedged")


print(g.spawn_gate(sample=g.LoadSample(load1=3.1, cores=8), probe=_boom))

print("--- load under ceiling on 8 cores (load 1.0) ---")
print(g.spawn_gate(sample=g.LoadSample(load1=1.0, cores=8), probe_timeout=None))
