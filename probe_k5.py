import sqlite3, datetime, sys

p = '/home/hermes/.hermes/profiles/01-orchestrator/state.db'
c = sqlite3.connect('file:%s?mode=ro' % p, uri=True)
lo = datetime.datetime(2026, 11, 30, 3, 44).timestamp()
hi = datetime.datetime(2026, 11, 30, 4, 0).timestamp()
rows = c.execute("select id,session_id,role,timestamp,length(content),content,display_kind from messages "
                 "where timestamp between ? and ? and role in ('assistant','user') order by id",
                 (lo, hi)).fetchall()
print('rows', len(rows))
for mid, sid, role, ts, ln, content, dk in rows:
    print('=====', mid, role, dk, datetime.datetime.fromtimestamp(ts).strftime('%H:%M:%S'), ln, sid[:20])
    txt = content or ''
    print('  head:', repr(txt[:160]))
    print('  tail:', repr(txt[-260:]))
    print('  has MEDIA:', 'MEDIA:' in txt)
