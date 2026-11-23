"""Reviewer probe B2 (corrected): all measurements against the GLOBAL seam that off_loop uses."""
import asyncio, os, sys, threading, time
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_04ebb77d")
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"
from hermes_cli.web_routers import handler_offload as ho


def boom():
    raise ValueError("worker blew up")


def pool_threads():
    return sorted(t.name for t in threading.enumerate() if t.name.startswith("web-offload"))


async def main():
    ho.HANDLER_OFFLOAD.reset()
    ho.HANDLER_OFFLOAD.install(None, workers=2)
    print("settled:", ho.offload_status()["mode"], "workers:", ho.offload_status()["workers"])

    # 1. exceptions must not leak workers / slots
    for _ in range(12):
        try:
            await ho.off_loop(boom)
        except ValueError:
            pass
    v = ho.offload_status()
    print(f"1) after 12 raises: queue={v['queue_depth']} in_flight={v['in_flight']} submitted={v['submitted']} "
          f"alive={await ho.off_loop(lambda: 'alive')!r} threads={pool_threads()}")

    # 2. saturation with 2 workers: loop must keep ticking while 4 wait
    gate = threading.Event(); started = threading.Semaphore(0)

    def hold(i):
        started.release(); gate.wait(timeout=20); return i

    tasks = [asyncio.create_task(ho.off_loop(hold, i)) for i in range(6)]
    for _ in range(2):
        await asyncio.to_thread(started.acquire, True, 10)
    peak = 0
    t0 = time.monotonic(); ticks = 0
    while time.monotonic() - t0 < 0.5:
        await asyncio.sleep(0.01); ticks += 1
        peak = max(peak, ho.offload_status()["queue_depth"])
    print(f"2) ticks while saturated: {ticks} (~50 expected), peak queue_depth seen={peak}")
    gate.set()
    res = await asyncio.gather(*tasks)
    print("   all queued calls done:", sorted(res) == list(range(6)))

    # 3. shutdown while work is in flight: is anything lost / does a caller hang?
    gate2 = threading.Event(); started2 = threading.Semaphore(0)

    def hold2(i):
        started2.release(); gate2.wait(timeout=20); return i

    tasks2 = [asyncio.create_task(ho.off_loop(hold2, i)) for i in range(4)]
    for _ in range(2):
        await asyncio.to_thread(started2.acquire, True, 10)
    ho.HANDLER_OFFLOAD.shutdown()
    gate2.set()
    out = []
    for t in tasks2:
        try:
            out.append(await asyncio.wait_for(t, timeout=10))
        except Exception as exc:
            out.append(type(exc).__name__ + ":" + str(exc)[:60])
    print("3) shutdown with 4 in flight ->", out)
    print("   threads right after shutdown:", pool_threads())
    await asyncio.sleep(2.0)
    print("   threads 2s later:", pool_threads())
    print("4) re-use after shutdown:", await ho.off_loop(lambda: "re-armed"), "threads:", pool_threads())
    ho.HANDLER_OFFLOAD.shutdown()


asyncio.run(main())
