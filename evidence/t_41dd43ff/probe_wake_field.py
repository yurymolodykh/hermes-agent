import asyncio, sys
sys.path.insert(0,'.')
async def main():
    from gateway.session_local import LocalSessionAdapter
    from gateway.wake import deliver_wake, WakeNotAccepted
    from gateway.platforms.event import MessageEvent
    from gateway.session import SessionSource
    from types import SimpleNamespace
    adapter = LocalSessionAdapter(SimpleNamespace(runner=None, sessions={}))
    src = SessionSource(platform='local', chat_id='local-absent', chat_type='dm')
    try:
        await deliver_wake(adapter, text='wake', source=src)
    except WakeNotAccepted as exc:
        print('WakeNotAccepted reason=%r field=%r detail=%r' % (exc.reason, exc.field, exc.detail))
asyncio.run(main())
