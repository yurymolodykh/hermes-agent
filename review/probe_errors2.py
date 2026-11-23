"""Probe 4b: attribute WHERE the error trail goes (which logger, which level, traceback?)."""
import logging
import os
import sys
import tempfile

home = tempfile.mkdtemp(prefix="ho4b-")
os.environ["HERMES_HOME"] = home
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from hermes_cli.web_routers.handler_offload import HANDLER_OFFLOAD, off_loop


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, r):
        self.records.append((r.name, r.levelname, r.getMessage(),
                             r.exc_info is not None))


cap = Capture()
root = logging.getLogger()
root.addHandler(cap)
root.setLevel(logging.DEBUG)

app = FastAPI()


@app.get("/http-exc")
async def _http_exc():
    def _b():
        raise HTTPException(status_code=404, detail="model not found")
    return await off_loop(_b)


@app.get("/generic")
async def _generic():
    def _b():
        raise RuntimeError("disk on fire")
    return await off_loop(_b)


HANDLER_OFFLOAD.install(None)
c = TestClient(app, raise_server_exceptions=False)
print("http:", c.get("/http-exc").status_code)
print("generic:", c.get("/generic").status_code)
print("\n--- all log records (name, level, traceback?, msg) ---")
for name, level, msg, tb in cap.records:
    print(f"  [{level:8s}] {name:32s} tb={tb} | {msg.splitlines()[0][:80]}")
errs = [r for r in cap.records if r[1] in ("ERROR", "CRITICAL")]
print(f"\nERROR/CRITICAL: {len(errs)}; with traceback: {sum(1 for r in errs if r[3])}")
print("RuntimeError visible in trail:", any("disk on fire" in r[2] or (r[3] and "disk on fire" in str(r[3][1])) for r in cap.records))
HANDLER_OFFLOAD.shutdown()
