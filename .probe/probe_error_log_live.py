"""Reviewer probe D: does a worker exception leave a trace in the SERVER log?

Runs a real uvicorn on a free port (the same server class the gateway uses) and a
route whose body raises inside the offload pool. Then greps the captured log.
"""
import os, socket, sys, tempfile, threading, time
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_04ebb77d")
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"

import uvicorn
from fastapi import FastAPI, HTTPException
from hermes_cli.web_routers import handler_offload as ho

ho.HANDLER_OFFLOAD.reset()
ho.HANDLER_OFFLOAD.install(None, workers=4)

app = FastAPI()


@app.get("/boom-raw")
async def boom_raw():
    def _b():
        raise RuntimeError("UNIQUE-WORKER-FAILURE-MARKER")
    return await ho.off_loop(_b)


@app.get("/boom-http")
async def boom_http():
    def _b():
        raise HTTPException(status_code=409, detail="conflict from worker")
    return await ho.off_loop(_b)


@app.get("/ok")
async def ok():
    return {"ok": await ho.off_loop(lambda: True)}


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


logfile = tempfile.NamedTemporaryFile("w+", suffix=".log", delete=False)
port = free_port()
config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, log_level="debug")
server = uvicorn.Server(config)
th = threading.Thread(target=server.run, daemon=True)
th.start()
for _ in range(100):
    if server.started:
        break
    time.sleep(0.05)

import urllib.request, urllib.error
for path in ("/ok", "/boom-http", "/boom-raw"):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
            print(path, r.status, r.read()[:60])
    except urllib.error.HTTPError as e:
        print(path, e.code, e.read()[:80])
    except Exception as e:
        print(path, "TRANSPORT-ERROR", type(e).__name__, e)

server.should_exit = True
th.join(timeout=10)
print("counters:", {k: ho.offload_status()[k] for k in ("submitted", "queue_depth", "in_flight")})
