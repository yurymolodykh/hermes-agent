"""Probe 3: does last-good recovery preserve the rollback switch across a torn config?"""
import os, sys, tempfile, pathlib, json, subprocess

MAIN = "/home/hermes/.hermes/hermes-agent"
CHILD = r'''
import os, sys, json, pathlib
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
from hermes_cli import config_effective as ce
from hermes_cli.web_routers import handler_offload as ho
home = pathlib.Path(os.environ["HERMES_HOME"])
cfg = home/"config.yaml"
step = sys.argv[1]
if step == "load_good":
    print(json.dumps({"section": ce.load_user_config_effective(cfg)}))
else:
    ho.HANDLER_OFFLOAD.install(None)
    v = ho.offload_status()
    print(json.dumps({"enabled": v["enabled"], "mode": v["mode"], "err": None}))
'''
home = tempfile.mkdtemp(prefix="ho3-")
p = pathlib.Path(home)
env = {**os.environ, "HERMES_HOME": home, "PATH": os.environ["PATH"]}
env.pop("HERMES_HANDLER_OFFLOAD", None)
run = lambda step: subprocess.run([f"{MAIN}/.venv/bin/python","-c",CHILD,step],
    capture_output=True, text=True, env=env, timeout=90)

(p/"config.yaml").write_text("dashboard:\n  handler_offload: false\n", encoding="utf-8")
print("step1 good config loaded:", [l for l in run("load_good").stdout.splitlines() if l.startswith("{")])
print("backups dir after load:", list((p/"backups"/"config").glob("*")) if (p/"backups").exists() else "none")

# simulate a torn mid-edit write (new process, no in-process cache)
(p/"config.yaml").write_text("dashboard:\n  handler_offload: false\n   bad: [\n", encoding="utf-8")
r = run("resolve")
print("step2 torn config ->", [l for l in r.stdout.splitlines() if l.startswith("{")])
print("stderr has warning:", "formatting error" in (r.stdout+r.stderr).lower() or "last good" in (r.stdout+r.stderr).lower())
print("backup files now:", sorted(x.name for x in (p/"backups"/"config").glob("*")) if (p/"backups").exists() else "none")
