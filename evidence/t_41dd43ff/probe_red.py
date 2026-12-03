"""RED probe on pristine HEAD sources (no pytest, no home_io_guard).

Checks the three behaviours the card's contract rests on, against the SOURCES OF HEAD
(93ce64132d724) extracted to a scratch dir:

1. PERMANENT_REFUSAL_FIELDS contents (does 'no_message_handler' exist?).
2. admit_internal_event on a handler-less adapter: is the refusal named or bare?
3. restore_completion_route: refusal returned or suppressed?
4. notifier one-line/no-repeat contract — subprocess-free: the branch that would consume the
   event is grepped only if the field is named (defect by construction on HEAD).
"""
import sys, os, asyncio, types

ROOT = sys.argv[1]
sys.path.insert(0, ROOT)
os.environ.setdefault("HERMES_HOME", sys.argv[2])

import gateway.wake as wake            # noqa: E402
import gateway.session_local_recovery as slr  # noqa: E402
from hermes_state_runtime import RuntimeStoreError  # noqa: E402

print("== 1. PERMANENT_REFUSAL_FIELDS ==")
print("   ", sorted(wake.PERMANENT_REFUSAL_FIELDS))
print("    has no_message_handler:", "no_message_handler" in wake.PERMANENT_REFUSAL_FIELDS)


class Handlerless:
    _message_handler = None
    name = "Local"
    _gateway_accepted_seen = False

    async def handle_message(self, event):
        event._gateway_accepted = False  # exactly what BasePlatformAdapter does without a handler


async def probe2():
    ev = types.SimpleNamespace()
    try:
        await wake.admit_internal_event(Handlerless(), ev)
    except wake.WakeNotAccepted as exc:
        return exc.reason, exc.field
    return None, None


print("== 2. admit_internal_event on a handler-less adapter ==")
reason, field = asyncio.run(probe2())
print(f"    reason={reason!r} field={field!r}  -> named={field is not None}")


def probe3():
    """restore_completion_route must RETURN the store refusal instead of swallowing it."""
    from gateway.config import Platform
    from gateway import session_authorities

    class Runner:
        pass

    refusal = RuntimeStoreError("storage_unavailable", field="receipt_missing", detail="no receipt")
    orig_parse = sys.modules["gateway.run"]._parse_session_key if "gateway.run" in sys.modules else None

    # Avoid importing gateway.run (heavy): patch the two seams the function reads.
    import gateway.run as _run  # noqa: F401  (imported for _parse_session_key)
    _run._parse_session_key = lambda key: {"platform": Platform.LOCAL.value, "chat_id": "local-1"}
    session_authorities.active_authority = lambda runner: types.SimpleNamespace(sessions={})
    real = slr.restore_local_session
    slr.restore_local_session = lambda authority, chat_id: (_ for _ in ()).throw(refusal)
    try:
        return slr.restore_completion_route(Runner(), "agent:main:local:dm:local-1")
    finally:
        slr.restore_local_session = real
        if orig_parse is not None:
            _run._parse_session_key = orig_parse


print("== 3. restore_completion_route returns the store refusal ==")
ret = probe3()
print(f"    returned: {ret!r}  -> carried_to_caller={isinstance(ret, RuntimeStoreError)}")

print("== 4. notifier branch reachable? ==")
src = open(os.path.join(ROOT, "gateway", "kanban_watchers_notifier.py"), encoding="utf-8").read()
named = "no_message_handler" in src
print("    notifier source mentions no_message_handler:", named)
print("    _wake_refused present:", "_wake_refused" in src)
