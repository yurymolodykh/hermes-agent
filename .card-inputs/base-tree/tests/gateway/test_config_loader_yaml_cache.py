"""Gateway ``read_yaml_layers`` parse caching (gateway cleanup/drain tick).

The drain/cleanup tick reads the SAME primary home's config once per served profile. Before the
cache every profile's read re-parsed the config YAML in full (~139 ms on the reference 41 KB file).
The parsed user layer is now cached keyed by (normalized path + file signature: mtime/size/inode/
ctime), so N profiles sharing one primary home cost exactly one full parse per tick, and a config
edit is picked up on the next tick.

Acceptance contract covered here:
  1. warm path: after warmup, repeated reads produce zero additional full parses (the counter);
  2. invalidation: changing a value re-parses on the next read and the new value is visible;
  3. working set: the cache holds a per-layer (parsed home) entry, not a per-profile entry.
"""

import time

import pytest

from gateway.config_loader import (
    invalidate_yaml_layers_cache,
    read_yaml_layer_parse_count,
    read_yaml_layers,
    reset_yaml_layer_parse_count,
)
from hermes_cli.config_backend import write_config_document


@pytest.fixture(autouse=True)
def _clean_cache_and_counter():
    invalidate_yaml_layers_cache()
    reset_yaml_layer_parse_count()
    yield
    invalidate_yaml_layers_cache()
    reset_yaml_layer_parse_count()


def _write(home, doc):
    write_config_document(home / "config.yaml", doc)


def test_warm_path_zero_full_parses_across_many_reads(tmp_path):
    """One primary home parsed once; the next N reads (a drain tick's worth) add no parses."""
    _write(tmp_path, {"gateway": {"multiplex_profiles": True, "profile_routes": []}})
    read_yaml_layers(tmp_path)  # warm: one full parse, populates the cache
    reset_yaml_layer_parse_count()

    for _ in range(20):  # 20 ticks / profiles sharing one primary home
        read_yaml_layers(tmp_path)

    assert read_yaml_layer_parse_count() == 0


def test_edit_invalidates_and_next_read_sees_new_value(tmp_path, monkeypatch):
    """A changed value is re-read on the next call and the actual value updates (acceptance 2)."""
    _write(tmp_path, {"agent": {"route_choice": "v1"}})
    assert read_yaml_layers(tmp_path).get("agent", {}).get("route_choice") == "v1"
    reset_yaml_layer_parse_count()

    _write(tmp_path, {"agent": {"route_choice": "v2"}})
    # fresh stat must be visible; a same-path re-read reflects the new value and re-parsed
    layered = read_yaml_layers(tmp_path)
    assert layered.get("agent", {}).get("route_choice") == "v2"
    assert read_yaml_layer_parse_count() >= 1


def test_working_set_is_layers_not_profiles(tmp_path):
    """Many profiles sharing ONE primary home keep ONE cached layer, not one per profile."""
    _write(tmp_path, {"agent": {"name": "primary"}})
    for _ in range(10):  # a profile park draining through the same primary home
        read_yaml_layers(tmp_path)
    assert read_yaml_layer_parse_count() == 1  # exactly one full parse, then hits


def test_distinct_homes_are_distinct_layers_and_independent(tmp_path, tmp_path_factory):
    """Two primary homes = two distinct cache entries, each parsed once, not merged."""
    home_a = tmp_path
    home_b = tmp_path_factory.mktemp("other")
    _write(home_a, {"agent": {"name": "a"}})
    _write(home_b, {"agent": {"name": "b"}})
    assert read_yaml_layers(home_a).get("agent", {}).get("name") == "a"
    assert read_yaml_layers(home_b).get("agent", {}).get("name") == "b"
    # both cached now; more reads add no parses
    reset_yaml_layer_parse_count()
    for _ in range(6):
        read_yaml_layers(home_a)
        read_yaml_layers(home_b)
    assert read_yaml_layer_parse_count() == 0


def test_returned_dict_is_private_not_shared_mutable(tmp_path):
    """The cached raw doc must never be handed out: callers each get a private dict."""
    _write(tmp_path, {"gateway": {"multiplex_profiles": True}})
    first = read_yaml_layers(tmp_path)
    first["gateway"]["multiplex_profiles"] = "MUTATED"
    # a later read must not see the caller's mutation (cache not poisoned by the overlay path)
    second = read_yaml_layers(tmp_path)
    assert second["gateway"]["multiplex_profiles"] is True
