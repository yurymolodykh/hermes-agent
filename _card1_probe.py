"""Card t_ba9f4ba6 acceptance probe: parse-count + working-set + timing (sandbox, small config)."""
import os, tempfile, time
from gateway.config_loader import (
    _YAML_LAYERS_CACHE, invalidate_yaml_layers_cache,
    read_yaml_layer_parse_count, read_yaml_layers, reset_yaml_layer_parse_count,
)
from hermes_cli.config_backend import write_config_document

home = tempfile.mkdtemp()
write_config_document(os.path.join(home, "config.yaml"),
    {"gateway": {"multiplex_profiles": True, "profile_routes": []},
     "agent": {"name": "primary"}})

N_PROFILES = 43
N_TICKS = 20

invalidate_yaml_layers_cache()
reset_yaml_layer_parse_count()
start = time.perf_counter()
read_yaml_layers(home)  # cold single read
cold_ms = (time.perf_counter() - start) * 1000

invalidate_yaml_layers_cache()
reset_yaml_layer_parse_count()
start = time.perf_counter()
for _ in range(N_TICKS):
    for _ in range(N_PROFILES):
        read_yaml_layers(home)
after_total_ms = (time.perf_counter() - start) * 1000
count_after = read_yaml_layer_parse_count()

invalidate_yaml_layers_cache()
reset_yaml_layer_parse_count()
for _ in range(N_PROFILES):
    read_yaml_layers(home)
working_set = len(_YAML_LAYERS_CACHE)

print(f"cold single read: {cold_ms:.4f} ms")
print(f"AFTER: {N_TICKS} ticks x {N_PROFILES} profiles = {after_total_ms:.2f} ms total; full-parses={count_after}")
print(f"working set after warming {N_PROFILES} profile-reads of ONE home: {working_set} cache entries")

# invalidation: change a value -> next read re-parses and sees it
write_config_document(os.path.join(home, "config.yaml"),
    {"gateway": {"multiplex_profiles": True, "profile_routes": []},
     "agent": {"name": "CHANGED"}})
reset_yaml_layer_parse_count()
val = read_yaml_layers(home).get("agent", {}).get("name")
print(f"after edit value seen: {val!r}; parses this call: {read_yaml_layer_parse_count()}")
