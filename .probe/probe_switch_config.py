"""Reviewer probe A: the REAL config path of the switch (no monkeypatched _config_section).

Creates throwaway HERMES_HOMEs and asks HandlerOffload.resolve() what mode it lands on.
"""
import os, sys, tempfile, textwrap
from pathlib import Path

sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_04ebb77d")

def probe(label, config_text, env=None):
    home = Path(tempfile.mkdtemp(prefix="rev04-"))
    if config_text is not None:
        (home / "config.yaml").write_text(textwrap.dedent(config_text), encoding="utf-8")
    old_home, old_env = os.environ.get("HERMES_HOME"), os.environ.get("HERMES_HANDLER_OFFLOAD")
    os.environ["HERMES_HOME"] = str(home)
    os.environ.pop("HERMES_HANDLER_OFFLOAD", None)
    if env is not None:
        os.environ["HERMES_HANDLER_OFFLOAD"] = env
    try:
        from hermes_cli.web_routers import handler_offload as ho
        ho.HANDLER_OFFLOAD.reset()
        ho.HANDLER_OFFLOAD.resolve()
        v = ho.offload_status()
        print(f"{label}: enabled={v['enabled']} mode={v['mode']} workers={v['workers']}")
    finally:
        if old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = old_home
        if old_env is not None:
            os.environ["HERMES_HANDLER_OFFLOAD"] = old_env

probe("no config at all          ", None)
probe("dashboard.handler_offload: false", "dashboard:\n  handler_offload: false\n")
probe("dashboard.handler_offload: true ", "dashboard:\n  handler_offload: true\n")
probe("config without the key    ", "dashboard:\n  turn_isolation: false\n")
probe("broken YAML (torn write)  ", "dashboard: [unclosed\n  handler_offload: false\n")
probe("key false + env=0         ", "dashboard:\n  handler_offload: false\n", env="0")
probe("key true  + env=0         ", "dashboard:\n  handler_offload: true\n", env="0")
probe("key false + env=garbage   ", "dashboard:\n  handler_offload: false\n", env="maybe")
probe("key 'off' as string       ", "dashboard:\n  handler_offload: 'off'\n")
probe("workers=2 in config       ", "dashboard:\n  handler_offload: true\n  handler_offload_workers: 2\n")
probe("workers=0 in config       ", "dashboard:\n  handler_offload: true\n  handler_offload_workers: 0\n")
