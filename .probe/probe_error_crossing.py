"""Reviewer probe C: errors crossing the seam must reach the client AND leave a log trace."""
import asyncio, logging, os, sys, io
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_04ebb77d")
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from hermes_cli.web_routers import handler_offload as ho

ho.HANDLER_OFFLOAD.reset()
ho.HANDLER_OFFLOAD.install(None, workers=4)

app = FastAPI()


@app.get("/boom-http")
async def boom_http():
    def _b():
        raise HTTPException(status_code=409, detail="conflict from worker")
    return await ho.off_loop(_b)


@app.get("/boom-raw")
async def boom_raw():
    def _b():
        raise RuntimeError("unexpected failure in worker")
    return await ho.off_loop(_b)


capture = io.StringIO()
h = logging.StreamHandler(capture)
h.setLevel(logging.DEBUG)
root = logging.getLogger()
root.addHandler(h)
root.setLevel(logging.DEBUG)

client = TestClient(app, raise_server_exceptions=False)
r1 = client.get("/boom-http")
print("HTTPException through seam ->", r1.status_code, r1.json())
r2 = client.get("/boom-raw")
print("RuntimeError through seam ->", r2.status_code, r2.text[:60])
log_text = capture.getvalue()
print("log mentions handler_offload logger?", "web_server" in log_text)
print("log has the traceback text?", "unexpected failure in worker" in log_text)
print("--- log excerpt ---")
for line in log_text.strip().splitlines()[:6]:
    print("   ", line[:160])
print("queue_depth after errors:", ho.offload_status()["queue_depth"])
