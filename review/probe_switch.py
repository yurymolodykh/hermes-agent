"""Independent probe of the handler_offload switch (review t_04ebb77d).

No installs/builds. Run with the main tree's .venv/bin/python.
"""
import os
import sys
import tempfile
import pathlib

tmp = pathlib.Path(tempfile.mkdtemp(prefix="ho-probe-"))
os.environ["HERMES_HOME"] = str(tmp)
for k in ("HERMES_HANDLER_OFFLOAD",):
    os.environ.pop(k, None)

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
from hermes_cli.web_routers import handler_offload as ho

results = []


def case(name, config_text, env=None, expect_enabled=None):
    cfg = tmp / "config.yaml"
    if config_text is None:
        cfg.unlink(missing_ok=True)
    else:
        cfg.write_text(config_text, encoding="utf-8")
    # wipe last-good caches so "no good copy" is the real state
    try:
        from hermes_cli import config as _cfg
        _cfg._RAW_CONFIG_CACHE.clear() if hasattr(_cfg, "_RAW_CONFIG_CACHE") else None
    except Exception:
        pass
    ho._EFFECTIVE_CACHE_LIKE = None
    os.environ.pop("HERMES_HANDLER_OFFLOAD", None)
    if env is not None:
        os.environ["HERMES_HANDLER_OFFLOAD"] = env
    ho.HANDLER_OFFLOAD.reset()
    try:
        from hermes_cli import config_effective as ce
        ce._EFFECTIVE_CACHE.clear()
        ce._LAST_GOOD_USER_RAW.clear()
    except Exception:
        pass
    err = None
    try:
        ho.HANDLER_OFFLOAD.install(None)
    except Exception as e:  # noqa
        err = f"{type(e).__name__}: {e}"
    view = ho.offload_status()
    ok = (expect_enabled is None) or (view["enabled"] is expect_enabled)
    results.append((name, view["enabled"], view["mode"], view["workers"], err, ok, expect_enabled))
    print(f"{'OK ' if ok else 'XX '} {name:38s} enabled={view['enabled']!s:5s} mode={view['mode']:8s} workers={view['workers']:3d} err={err}")


case("no config -> default", None, expect_enabled=True)
case("config: handler_offload false", "dashboard:\n  handler_offload: false\n", expect_enabled=False)
case("config: handler_offload true", "dashboard:\n  handler_offload: true\n", expect_enabled=True)
case("env 0 beats config true", "dashboard:\n  handler_offload: true\n", env="0", expect_enabled=False)
case("env 1 beats config false", "dashboard:\n  handler_offload: false\n", env="1", expect_enabled=True)
case("env false string", None, env="false", expect_enabled=False)
case("env garbage 'banana'", None, env="banana", expect_enabled=True)
case("config 'no' string", "dashboard:\n  handler_offload: 'no'\n", expect_enabled=False)
case("config 'yes' string", "dashboard:\n  handler_offload: 'yes'\n", expect_enabled=True)
case("config 0 int", "dashboard:\n  handler_offload: 0\n", expect_enabled=False)
case("config null -> default", "dashboard:\n  handler_offload:\n", expect_enabled=True)
case("dashboard not a dict", "dashboard: hello\n", expect_enabled=True)
# unreadable / broken YAML, no last-good copy
case("BROKEN YAML, had false", "dashboard:\n  handler_offload: false\n   bad indent: [\n", expect_enabled=False)
case("BROKEN YAML, empty last-good", "dashboard: [unclosed\n", expect_enabled=None)
# workers
case("workers 4", "dashboard:\n  handler_offload: true\n  handler_offload_workers: 4\n", expect_enabled=True)

print("\nworkers check for last case:", results[-1][3])
bad = [r for r in results if not r[5]]
print(f"\n{len(results)-len(bad)}/{len(results)} cases matched expectation")
for b in bad:
    print("  MISMATCH:", b[0], "-> got enabled=", b[1], "expected", b[6])
