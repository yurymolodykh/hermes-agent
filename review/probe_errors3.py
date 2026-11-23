"""Probe 4c: real uvicorn server — does the client get the response AND the log keep a trail?

Starts uvicorn on a loopback port in a subprocess with a tiny app that offloads a raising
callable, then makes real HTTP requests and inspects the server's stderr/stdout.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import pathlib

MAIN = "/home/hermes/.hermes/hermes-agent"
home = tempfile.mkdtemp(prefix="ho4c-")
appfile = pathlib.Path(home) / "app_probe.py"
appfile.write_text('''
import os, sys
sys.path.insert(0, "%s")
from fastapi import FastAPI, HTTPException
from hermes_cli.web_routers.handler_offload import HANDLER_OFFLOAD, off_loop

app = FastAPI()

@app.on_event("startup")
async def _start():
    HANDLER_OFFLOAD.install(app)

@app.get("/http-exc")
async def _h():
    def _b():
        raise HTTPException(status_code=404, detail="model not found")
    return await off_loop(_b)

@app.get("/generic")
async def _g():
    def _b():
        raise RuntimeError("disk on fire XK9")
    return await off_loop(_b)

@app.get("/ok")
async def _o():
    return {"v": await off_loop(lambda: 42)}
''' % MAIN, encoding="utf-8")

port = 18731
env = {**os.environ, "HERMES_HOME": home, "HERMES_HANDLER_OFFLOAD": "1", "PATH": os.environ["PATH"]}
proc = subprocess.Popen(
    [f"{MAIN}/.venv/bin/python", "-m", "uvicorn", "app_probe:app",
     "--host", "127.0.0.1", "--port", str(port), "--log-level", "info"],
    cwd=home, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
try:
    deadline = time.time() + 40
    up = False
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/ok", timeout=1).read()
            up = True
            break
        except urllib.error.HTTPError:
            up = True
            break
        except Exception:
            time.sleep(0.3)
    print("server up:", up)
    out = {}
    for path in ("/http-exc", "/generic", "/ok"):
        try:
            r = urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10)
            out[path] = (r.status, r.read().decode()[:80])
        except urllib.error.HTTPError as e:
            out[path] = (e.code, e.read().decode()[:80])
        except Exception as e:
            out[path] = ("ERR", f"{type(e).__name__}: {e}")
    print("responses:")
    for k, v in out.items():
        print("  ", k, "->", v[0], "|", v[1].replace("\n", " ")[:70])
    time.sleep(1.0)
finally:
    proc.terminate()
    try:
        so, se = proc.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        so, se = proc.communicate()

print("\n--- server stderr ---")
print(se)
print("\n--- server stdout ---")
print(so)
blob = (se or "") + (so or "")
print("\n=== ASSERTIONS ===")
print("client 404 on HTTPException:", out.get("/http-exc", ("",))[0] == 404)
print("client 500 on RuntimeError:", out.get("/generic", ("",))[0] == 500)
print("traceback in server log:", "Traceback (most recent call last)" in blob)
print("exception text in server log:", "disk on fire XK9" in blob)
print("ERROR-level line in server log:", "ERROR" in blob)
