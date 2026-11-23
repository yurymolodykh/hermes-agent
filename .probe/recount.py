import json, statistics as st
base = '/home/hermes/.hermes/hermes-agent/.worktrees/t_6c16a6cb/durable/t_a61becbc/'
d = json.load(open(base + 'ab-curve.json'))
for mode in ('inline', 'threaded'):
    for r, v in d['per_mode'][mode].items():
        p50 = st.median(v['n8_p50_ms']); mx = st.median(v['n8_max_ms'])
        ok = (p50 == v['n8_p50_median'] and mx == v['n8_max_median'])
        print('curve', mode, r, 'p50', p50, v['n8_p50_median'], 'maxmed', mx, v['n8_max_median'], 'OK' if ok else 'MISMATCH')
l = json.load(open(base + 'ab-loop.json'))
for mode in ('inline', 'threaded'):
    for r, v in l['per_mode'][mode].items():
        mm = st.median(v['loop_max_ms']); pm = st.median(v['loop_p99_ms'])
        ok = (mm == v['loop_max_median'] and pm == v['loop_p99_median'])
        print('loop', mode, r, 'maxmed', mm, v['loop_max_median'], 'p99med', pm, v['loop_p99_median'], 'OK' if ok else 'MISMATCH')
    print('  over50', {r: v['over_50ms'] for r, v in l['per_mode'][mode].items()})
