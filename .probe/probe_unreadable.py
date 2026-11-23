import os, sys, tempfile, logging, io
from pathlib import Path
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_04ebb77d")


def probe(label, mutate):
    home = Path(tempfile.mkdtemp(prefix="rev04b-"))
    cfg = home / "config.yaml"
    cfg.write_text("dashboard:\n  handler_offload: false\n", encoding="utf-8")
    mutate(cfg, home)
    old = {k: os.environ.get(k) for k in ("HERMES_HOME", "HERMES_HANDLER_OFFLOAD")}
    os.environ["HERMES_HOME"] = str(home)
    os.environ.pop("HERMES_HANDLER_OFFLOAD", None)
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.DEBUG)
    from hermes_cli.web_routers import handler_offload as ho
    ho.HANDLER_OFFLOAD.reset()
    ho.HANDLER_OFFLOAD.resolve()
    v = ho.offload_status()
    warn = [ln for ln in buf.getvalue().splitlines() if "offload" in ln.lower()]
    logging.getLogger().removeHandler(h)
    print(f"{label}: enabled={v['enabled']} mode={v['mode']} | offload log lines={warn}")
    for k, val in old.items():
        if val is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = val


probe("good config (false)       ", lambda c, h: None)
probe("broken YAML (false inside)", lambda c, h: c.write_text("dashboard: [oops\n  handler_offload: false\n", encoding="utf-8"))
probe("chmod 000 config          ", lambda c, h: os.chmod(c, 0))
probe("config is a directory     ", lambda c, h: (c.unlink(), c.mkdir()))
