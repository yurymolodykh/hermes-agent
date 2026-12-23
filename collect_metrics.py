#!/usr/bin/env python3
"""Collect live stability-window metrics (read-only) for card t_048ff847."""
import json, sqlite3, datetime
from collections import Counter

MSK = datetime.timezone(datetime.timedelta(hours=3))
W0 = '2026-12-22T05:33:59+03:00'
W1 = '2026-12-23T05:30:01+03:00'
w0 = int(datetime.datetime.fromisoformat(W0).timestamp())
w1 = int(datetime.datetime.fromisoformat(W1).timestamp())


def main():
    out = {'window': {'start': W0, 'end': W1, 'hours': round((w1 - w0) / 3600, 2)}}
    con = sqlite3.connect('file:/home/hermes/.hermes/kanban.db?mode=ro', uri=True)

    def cnt(k):
        return con.execute("select count(*) from task_events where kind=? and created_at between ? and ?", (k, w0, w1)).fetchone()[0]

    out['kanban'] = {k: cnt(k) for k in (
        'spawned', 'claimed', 'completed', 'crashed', 'timed_out', 'gave_up', 'reclaimed',
        'key_slot_wait', 'claim_rejected', 'capacity_wait', 'protocol_violation', 'rate_limited',
        'interrupted', 'worker_lost', 'worker_result', 'blocked', 'dispatch_refused_same_cause')}
    out['kanban']['runs_started'] = con.execute("select count(*) from task_runs where started_at between ? and ?", (w0, w1)).fetchone()[0]
    out['kanban']['tasks_created'] = con.execute("select count(*) from tasks where created_at between ? and ?", (w0, w1)).fetchone()[0]
    out['kanban']['tasks_done'] = con.execute("select count(*) from tasks where completed_at between ? and ?", (w0, w1)).fetchone()[0]
    rows = con.execute("select payload from task_events where kind='worker_lost' and created_at between ? and ?", (w0, w1)).fetchall()
    out['kanban']['worker_lost_reasons'] = Counter((json.loads(p or '{}').get('reason') or '')[:60] for p, in rows).most_common()
    out['kanban']['crashed_tasks'] = [
        (datetime.datetime.fromtimestamp(ts).strftime('%m-%d %H:%M:%S'), t)
        for t, ts in con.execute("select task_id,created_at from task_events where kind='crashed' and created_at between ? and ? order by created_at", (w0, w1))]
    out['kanban']['timed_out_kinds'] = [
        (datetime.datetime.fromtimestamp(ts).strftime('%m-%d %H:%M:%S'), t,
         (json.loads(p or '{}').get('stop_reason') or (json.loads(p or '{}').get('error') or '')[:70]))
        for t, p, ts in con.execute("select task_id,payload,created_at from task_events where kind='timed_out' and created_at between ? and ? order by created_at", (w0, w1))]
    out['now'] = {'tasks': con.execute(
        "select id,status,assignee from tasks where status in ('ready','running','todo','scheduled') order by status").fetchall()}

    nd = [json.loads(l) for l in open('/home/hermes/.hermes/profiles/01-orchestrator/logs/notify-delivery.jsonl') if l.strip()]
    ndt = lambda r: datetime.datetime.fromisoformat(r['ts'].replace('Z', '+00:00')).timestamp()
    ndw = [r for r in nd if w0 <= ndt(r) <= w1]
    out['delivery'] = {'notify_total': len(ndw),
                       'by': Counter((r['platform'], r['verdict'], r['reason']) for r in ndw).most_common()}
    sup = [json.loads(l) for l in open('/home/hermes/.hermes/logs/delivery-policy-suppressed.log') if l.strip()]
    st = lambda r: datetime.datetime.fromisoformat(r['ts'].replace('Z', '+00:00')).timestamp()
    spw = [r for r in sup if w0 <= st(r) <= w1]
    out['delivery']['suppressed'] = len(spw)
    out['delivery']['suppressed_reasons'] = Counter(r['reason'] for r in spw).most_common(10)

    gw = [json.loads(l) for l in open('/home/hermes/workspaces/01-orchestrator/ops/logs/gateway-watch.jsonl') if l.strip()]
    tick_ts = lambda r: datetime.datetime.fromisoformat(r['ts']).timestamp()
    ticks = [r for r in gw if r.get('event') == 'tick' and w0 <= tick_ts(r) <= w1]
    out['gateway_watch'] = {
        'ticks': len(ticks),
        'alive_false': [r['ts'] for r in ticks if not r.get('alive')],
        'degraded': [r['ts'] for r in ticks if r.get('degraded')],
        'pulse_nonok': sum(1 for r in gw if r.get('event') == 'pulse' and r.get('result') != 'ok' and w0 <= tick_ts(r) <= w1),
    }

    al = [json.loads(l) for l in open('/home/hermes/workspaces/01-orchestrator/ops/logs/alerts.log') if l.strip()]
    alw = [r for r in al if w0 <= tick_ts(r) <= w1]
    out['alerts'] = {'total': len(alw),
                     'by_sev': Counter(r.get('severity') for r in alw).most_common(),
                     'by_source': Counter(r.get('source') for r in alw).most_common(12)}

    kw = [json.loads(l) for l in open('/home/hermes/workspaces/01-orchestrator/ops/logs/kanban-watch.jsonl') if l.strip()]
    kwt = [r for r in kw if r.get('event') == 'tick' and w0 <= tick_ts(r) <= w1]
    out['kanban_watch'] = {
        'ticks': len(kwt),
        'new_events': sum(r.get('new_events', 0) or 0 for r in kwt),
        'failures': sum(len(r.get('failures') or []) for r in kwt),
        'undelivered_distinct': len({(u.get('task_id'), u.get('event')) for r in kwt for u in (r.get('undelivered') or [])}),
        'sent': sum(r.get('sent', 0) or 0 for r in kwt),
        'suppressed': sum(r.get('suppressed', 0) or 0 for r in kwt),
    }
    print(json.dumps(out, ensure_ascii=False, default=str, indent=1))


if __name__ == '__main__':
    main()
