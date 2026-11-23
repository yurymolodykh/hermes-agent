"""Probe 5: pool robustness — leak, saturation, shutdown behaviour, counter accounting."""
import asyncio
import os
import sys
import tempfile
import threading
import time

os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="ho5-")
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

from hermes_cli.web_routers import handler_offload as ho

report = {}


def pool_threads():
    return [t for t in threading.enumerate() if t.name.startswith("web-offload")]


# ---- 1. no thread leak after many calls --------------------------------------
ho.HANDLER_OFFLOAD.reset()
ho.HANDLER_OFFLOAD.install(None, workers=4)


async def _many():
    return await asyncio.gather(*[ho.off_loop(lambda i=i: i * 2) for i in range(200)])


r = asyncio.run(_many())
report["200 calls all correct"] = sorted(r) == [i * 2 for i in range(200)]
report["pool threads after 200 calls (<=4)"] = len(pool_threads())

# counters after the burst must settle to zero
v = ho.offload_status()
report["queue_depth settles to 0"] = v["queue_depth"] == 0
report["in_flight settles to 0"] = v["in_flight"] == 0
report["submitted == 200"] = v["submitted"] == 200
report["avg_wait_ms numeric"] = isinstance(v["avg_wait_ms"], float)

# ---- 2. saturation: more callers than workers must queue, not fail -----------
ho.HANDLER_OFFLOAD.reset()
ho.HANDLER_OFFLOAD.install(None, workers=2)
gate = threading.Event()
started = threading.Semaphore(0)


def _slow(i):
    started.release()
    gate.wait(timeout=10)
    return i


async def _burst():
    tasks = [asyncio.create_task(ho.off_loop(_slow, i)) for i in range(20)]
    for _ in range(2):
        await asyncio.to_thread(started.acquire, True, 10)
    peak = ho.offload_status()
    gate.set()
    return await asyncio.gather(*tasks), peak


res, peak = asyncio.run(_burst())
report["20 callers on 2 workers all returned"] = sorted(res) == list(range(20))
report["peak queue_depth during saturation"] = peak["queue_depth"]
report["peak > workers (queued, not rejected)"] = peak["queue_depth"] > 2
report["max_queue_depth high-water"] = peak["max_queue_depth"]

# ---- 3. shutdown: queued work is not eaten ----------------------------------
ho.HANDLER_OFFLOAD.reset()
ho.HANDLER_OFFLOAD.install(None, workers=2)
done = []
lock = threading.Lock()
rel = threading.Event()


def _traced(i):
    rel.wait(timeout=10)
    with lock:
        done.append(i)
    return i


async def _shutdown_mid():
    tasks = [asyncio.create_task(ho.off_loop(_traced, i)) for i in range(6)]
    await asyncio.sleep(0.15)          # let 2 start, 4 queue
    ho.HANDLER_OFFLOAD.shutdown()      # with the work still pending
    rel.set()                          # release the blockers
    return await asyncio.gather(*tasks)


try:
    out = asyncio.run(_shutdown_mid())
    report["shutdown mid-flight: all 6 completed"] = sorted(out) == list(range(6))
    report["shutdown mid-flight: side effects ran"] = sorted(done) == list(range(6))
except Exception as e:
    report["shutdown mid-flight: EXC"] = f"{type(e).__name__}: {e}"

# ---- 4. re-arm after shutdown works ----------------------------------------
try:
    report["call after shutdown still works"] = asyncio.run(ho.off_loop(lambda: "alive")) == "alive"
except Exception as e:
    report["call after shutdown EXC"] = f"{type(e).__name__}: {e}"

# ---- 5. cancellation: counters must not go negative or stick ----------------
ho.HANDLER_OFFLOAD.reset()
ho.HANDLER_OFFLOAD.install(None, workers=1)
block = threading.Event()


async def _cancelled():
    async def inner():
        return await ho.off_loop(block.wait, 5)
    t = asyncio.create_task(inner())
    await asyncio.sleep(0.05)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass
    block.set()
    await asyncio.sleep(0.2)


asyncio.run(_cancelled())
v = ho.offload_status()
report["after cancellation queue_depth == 0"] = v["queue_depth"] == 0
report["after cancellation queue_depth >= 0"] = v["queue_depth"] >= 0

# ---- 6. INLINE accounting ---------------------------------------------------
ho.HANDLER_OFFLOAD.reset()
os.environ["HERMES_HANDLER_OFFLOAD"] = "0"
ho.HANDLER_OFFLOAD.install(None)
asyncio.run(ho.off_loop(lambda: 1))
v = ho.offload_status()
report["inline: inline counter == 1"] = v["inline"] == 1
report["inline: submitted == 0 (never queued)"] = v["submitted"] == 0
report["inline: no pool threads"] = len(pool_threads()) == 0

ho.HANDLER_OFFLOAD.shutdown()
print("\n=== RESULTS ===")
for k, val in report.items():
    print(f"  {k}: {val}")
