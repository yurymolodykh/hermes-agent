"""Probe 5b: fresh process — inline accounting + does reset() clear counters?"""
import asyncio
import os
import sys
import tempfile

os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="ho5b-")
os.environ["HERMES_HANDLER_OFFLOAD"] = "0"
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent")

from hermes_cli.web_routers import handler_offload as ho

ho.HANDLER_OFFLOAD.install(None)
asyncio.run(ho.off_loop(lambda: 1))
v = ho.offload_status()
print("fresh inline: inline=", v["inline"], "submitted=", v["submitted"],
      "enabled=", v["enabled"], "workers=", v["workers"])

# now flip to threaded and count again
os.environ["HERMES_HANDLER_OFFLOAD"] = "1"
ho.HANDLER_OFFLOAD.reset()
after = ho.offload_status()
print("after reset(): inline=", after["inline"], "submitted=", after["submitted"],
      "(counters are process-lifetime, reset() keeps them)")
ho.HANDLER_OFFLOAD.install(None, workers=2)
asyncio.run(ho.off_loop(lambda: 2))
print("threaded call -> submitted=", ho.offload_status()["submitted"],
      "inline=", ho.offload_status()["inline"])
ho.HANDLER_OFFLOAD.shutdown()
