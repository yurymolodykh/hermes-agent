"""Reviewer counter-pass 3 (regression hunt on the new branch): draining must NOT be consumed.

``drain_gateway_runtime`` withdraws every adapter's message handler (``set_message_handler(None)``)
at shutdown, so for a window an adapter is BOTH draining and handler-less — exactly the shape the new
``no_message_handler`` field marks permanent. If that field won on that window, a restart would
silently eat a wake that a second later would be servable. ``admit_internal_event`` therefore had to
check the drain FIRST. This probe pins that ordering on the real function, both ways.
"""
import asyncio
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("HERMES_HOME", os.path.join(os.environ.get("TMPDIR", "/tmp"), "probe-drain-home"))

from gateway.platforms.event import MessageEvent, MessageType  # noqa: E402
from gateway.session import SessionSource  # noqa: E402
from gateway.config import Platform  # noqa: E402
from gateway.wake import PERMANENT_REFUSAL_FIELDS, WakeNotAccepted, admit_internal_event  # noqa: E402


class _Adapter:
    """Shutdown shape: handler withdrawn, inbound not accepted (``_gateway_accepted`` stays False)."""

    def __init__(self, *, draining):
        self._message_handler = None
        self.name = "Local"
        self.gateway_runner = SimpleNamespace(_draining=draining)

    async def handle_message(self, event):
        return None


def refusal_for(draining: bool):
    adapter = _Adapter(draining=draining)
    event = MessageEvent(text="card done", message_type=MessageType.TEXT,
                         source=SessionSource(platform=Platform.LOCAL, chat_id="local-x", chat_type="dm"),
                         internal=True)
    try:
        asyncio.run(admit_internal_event(adapter, event))
    except WakeNotAccepted as exc:
        return exc
    return None


draining = refusal_for(True)
idle = refusal_for(False)

for name, exc in (("draining+no handler", draining), ("idle+no handler", idle)):
    field = getattr(exc, "field", None)
    print(f"{name:22s}: reason={getattr(exc, 'reason', None)!r} field={field!r} "
          f"permanent={field in PERMANENT_REFUSAL_FIELDS}")

ok = (draining is not None and draining.reason == "runtime_draining"
      and draining.field not in PERMANENT_REFUSAL_FIELDS
      and idle is not None and idle.field == "no_message_handler"
      and idle.field in PERMANENT_REFUSAL_FIELDS)
print("RESULT:", "PASS — drain wins (rewind); only an idle handler-less adapter is bounded"
      if ok else "FAIL — the permanent field shadows the drain and would eat a restartable wake")
sys.exit(0 if ok else 1)
