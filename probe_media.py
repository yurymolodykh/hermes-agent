import sqlite3, datetime, re, sys

p = '/home/hermes/.hermes/profiles/01-orchestrator/state.db'
c = sqlite3.connect('file:%s?mode=ro' % p, uri=True)
rows = c.execute("select id,session_id,role,timestamp,content,display_kind from messages "
                 "where content like '%MEDIA:%' order by id desc limit 8").fetchall()
for mid, sid, role, ts, content, dk in rows:
    print('=====', mid, role, dk, datetime.datetime.fromtimestamp(ts).strftime('%m-%d %H:%M:%S'), sid[:12])
    for m in re.finditer(r'MEDIA:[^\n]{0,120}', content or ''):
        print('   TAG:', m.group(0))
    print('   tail:', repr((content or '')[-260:]))
