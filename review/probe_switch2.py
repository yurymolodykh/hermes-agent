"""Probe 2: fresh HERMES_HOME per case + thread-identity check for inline mode."""
import os, sys, tempfile, pathlib, asyncio, threading, subprocess, json

MAIN = "/home/hermes/.hermes/hermes-agent"

CHILD = r'''
import os, sys, json, asyncio, threading
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")
from hermes_cli.web_routers import handler_offload as ho
env = json.loads(sys.argv[1])
for k,v in env.items():
    if v is None: os.environ.pop(k, None)
    else: os.environ[k]=v
out={}
try:
    ho.HANDLER_OFFLOAD.install(None)
    v=ho.offload_status()
    out.update(enabled=v["enabled"], mode=v["mode"], workers=v["workers"], err=None)
    seen={}
    def _b():
        seen["t"]=threading.get_ident()
        return "x"
    async def main():
        seen["loop"]=threading.get_ident()
        return await ho.off_loop(_b)
    out["res"]=asyncio.run(main())
    out["same_thread"]= (seen["t"]==seen["loop"])
    out["worker_threads"]=[seen["t"], seen["loop"]]
except Exception as e:
    out.update(err=f"{type(e).__name__}: {e}")
print(json.dumps(out))
'''

cases = {
 "no config":                 (None, None),
 "offload false":             ("dashboard:\n  handler_offload: false\n", None),
 "offload true":              ("dashboard:\n  handler_offload: true\n", None),
 "broken yaml, no last-good": ("dashboard: [unclosed\n", None),
 "broken yaml garbage":       ("\x00\x01 not yaml at all {{{{\n", None),
 "yaml is a list":            ("- a\n- b\n", None),
 "empty file":                ("", None),
 "env=0":                     (None, "0"),
 "env=1":                     (None, "1"),
}
for name,(cfg,env) in cases.items():
    home = tempfile.mkdtemp(prefix="ho2-")
    if cfg is not None:
        (pathlib.Path(home)/"config.yaml").write_text(cfg, encoding="utf-8")
    envs={"HERMES_HOME":home}
    if env is not None: envs["HERMES_HANDLER_OFFLOAD"]=env
    r = subprocess.run([f"{MAIN}/.venv/bin/python","-c",CHILD,json.dumps(envs)],
                       capture_output=True, text=True, timeout=90, env={**os.environ,"HERMES_HOME":home,
                       "PATH":os.environ["PATH"]})
    line=[l for l in r.stdout.splitlines() if l.startswith("{")]
    try: d=json.loads(line[-1])
    except Exception: d={"raw":r.stdout[-400:],"stderr":r.stderr[-400:]}
    print(f"{name:28s} enabled={d.get('enabled')} mode={d.get('mode')} workers={d.get('workers')} "
          f"same_thread={d.get('same_thread')} err={d.get('err')}")
