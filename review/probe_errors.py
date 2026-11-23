"""Probe 4: do exceptions raised inside an offloaded callable reach the client AND the log?

Builds a real FastAPI app with routes that offload a callable which raises, drives it with
TestClient (real ASGI, real exception middleware), and captures logging.
"""
import logging
import os
import sys
import tempfile
import pathlib

home = tempfile.mkdtemp(prefix="ho4-")
os.environ["HERMES_HOME"] = home
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from hermes_cli.web_routers.handler_offload import HANDLER_OFFLOAD, off_loop

app = FastAPI()


@app.get("/http-exc")
async def _http_exc():
    def _b():
        raise HTTPException(status_code=404, detail="model not found")
    return await off_loop(_b)


@app.get("/generic")
async def _generic():
    def _b():
        raise ValueError("disk on fire")
    return await off_loop(_b)


@app.get("/ok")
async def _ok():
    return {"v": await off_loop(lambda: 42)}


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, r):
        self.records.append((r.name, r.levelname, r.getMessage(),
                             bool(r.exc_info)))


cap = Capture()
for name in ("uvicorn.error", "uvicorn", "starlette", "hermes_cli.web_server", "asyncio"):
    lg = logging.getLogger(name)
    lg.addHandler(cap)
    lg.setLevel(logging.DEBUG)

HANDLER_OFFLOAD.install(None)
c = TestClient(app, raise_server_exceptions=False)
r1 = c.get("/http-exc")
r2 = c.get("/generic")
r3 = c.get("/ok")
HANDLER_OFFLOAD.shutdown()

print("HTTPException  ->", r1.status_code, r1.json())
print("Generic        ->", r2.status_code, r2.text[:60])
print("OK             ->", r3.status_code, r3.json())
print("\nlog records captured:", len(cap.records))
for rec in cap.records:
    print("   ", rec[0], rec[1], "exc_info=" + str(rec[3]), "|", rec[2][:90])
trail = [r for r in cap.records if r[1] in ("ERROR", "CRITICAL")]
print("\nERROR/CRITICAL records:", len(trail))
print("traceback attached:", any(r[3] for r in trail))
print("mentions ValueError:", any("ValueError" in r[2] or "disk on fire" in r[2] for r in cap.records))
print("\nVERDICT: client-response-ok =", r1.status_code == 404 and r2.status_code == 500)
