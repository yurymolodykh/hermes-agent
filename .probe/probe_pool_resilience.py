"""Reviewer probe B: pool resilience under exceptions, saturation and shutdown."""
import asyncio, threading, time
import sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_04ebb77d")
import os
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"
from hermes_cli.web_routers import handler_offload as ho


def boom():
    raise ValueError("worker blew up")


async def main():
    seam = ho.HandlerOffload().install(None, workers=2)
    base_threads = {t.ident for t in threading.enumerate()}

    # 1. exception in a task must not leak a worker or a queue slot
    for i in range(12):
        try:
            await ho.off_loop(boom)
        except ValueError as exc:
            pass
    else_ok = await ho.off_loop(lambda: "alive")
    v = seam.snapshot()
    print(f"1) after 12 raised tasks: queue_depth={v['queue_depth']} in_flight={v['in_flight']} "
          f"submitted={v['submitted']} still works={else_ok!r}")

    # 2. exception must not kill the pool: 2 concurrent raises + 4 successes
    async def mixed(i):
        try:
            return await ho.off_loop(boom if i % 2 else (lambda i=i: i * 10))
        except ValueError:
            return "raised"
    print("2) mixed:", await asyncio.gather(*[mixed(i) for i in range(8)]))
    print("   counters:", {k: seam.snapshot()[k] for k in ("submitted", "in_flight", "queue_depth", "max_queue_depth")})

    # 3. saturation does not block the loop while workers are BUSY
    gate = threading.Event()
    holding = threading.Semaphore(0)

    def hold(i):
        holding.release()
        gate.wait(timeout=10)
        return i

    tasks = [asyncio.create_task(ho.off_loop(hold, i)) for i in range(6)]
    for _ in range(2):
        await asyncio.to_thread(holding.acquire, True, 5)
    # loop must still tick while 4 callers are queued
    t0 = time.monotonic()
    ticks = 0
    while time.monotonic() - t0 < 0.3:
        await asyncio.sleep(0.01)
        ticks += 1
    print(f"3) ticks while queue saturated: {ticks} (expect ~30), queue_depth={seam.snapshot()['queue_depth']}")
    gate.set()
    assert sorted(await asyncio.gather(*tasks)) == list(range(6)), "queued work lost"
    print("   all 6 queued calls completed")

    # 4. shutdown with queued work: does pending work get dropped or crash?
    gate2 = threading.Event()
    started = threading.Semaphore(0)

    def hold2(i):
        started.release()
        gate2.wait(timeout=10)
        return i

    tasks2 = [asyncio.create_task(ho.off_loop(hold2, i)) for i in range(4)]
    await asyncio.to_thread(started.acquire, True, 5)
    seam.shutdown()
    gate2.set()
    outcomes = []
    for t in tasks2:
        try:
            outcomes.append(await asyncio.wait_for(t, timeout=5))
        except Exception as exc:
            outcomes.append(type(exc).__name__)
    print("4) shutdown with 4 in flight:", outcomes)

    # 5. after shutdown the seam re-arms on the next call (no 'executor is None' crash)
    print("5) after shutdown re-use:", await ho.off_loop(lambda: "re-armed"))
    seam.shutdown()

    leaked = {t.name for t in threading.enumerate() if t.name.startswith("web-offload")} 
    print("6) web-offload threads still alive after shutdown:", sorted(leaked))


asyncio.run(main())
