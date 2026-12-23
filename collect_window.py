#!/usr/bin/env python3
import json, sys, os
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta

MSK = timezone(timedelta(hours=3))
START = datetime.fromisoformat('2026-12-22T05:33:00+03:00')
END = datetime.fromisoformat('2026-12-23T05:33:00+03:00')

def in_win(s):
    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MSK)
    return START <= dt <= END

def parse_ts_maybe(s):
    for f in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M:%S,%f'):
        try:
            return datetime.strptime(s, f).replace(tzinfo=MSK)
        except Exception:
            pass
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None

# 1. gw restart ledger
p = '/home/hermes/workspaces/01-orchestrator/ops/state/gw-restart-ledger.jsonl'
rows = [json.loads(l) for l in open(p) if l.strip()]
win_rows = [r for r in rows if in_win(r['ts'])]
print('=== GW RESTART LEDGER total=%d in_window=%d' % (len(rows), len(win_rows)))
for r in win_rows:
    print(' ', r['ts'], r.get('event'), r.get('initiator'), '|', (r.get('evidence') or '')[:160])

# 2. journal
