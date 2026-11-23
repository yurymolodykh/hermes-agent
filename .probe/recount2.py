import json, statistics as st
base = '/home/hermes/.hermes/hermes-agent/.worktrees/t_6c16a6cb/durable/t_a61becbc/'
d = json.load(open(base + 'ab-curve.json'))
bad = 0
for mode in ('inline', 'threaded'):
    for r, v in d['per_mode'][mode].items():
        p50 = round(st.median(v['n8_p50_ms']), 1); mx = round(st.median(v['n8_max_ms']), 1)
        ok = (p50 == v['n8_p50_median'] and mx == v['n8_max_median'])
        bad += 0 if ok else 1
        print('curve', mode, r, 'p50', p50, v['n8_p50_median'], 'maxmed', mx, v['n8_max_median'], 'OK' if ok else 'MISMATCH')
l = json.load(open(base + 'ab-loop.json'))
for mode in ('inline', 'threaded'):
    for r, v in l['per_mode'][mode].items():
        mm = round(st.median(v['loop_max_ms']), 2); pm = round(st.median(v['loop_p99_ms']), 2)
        ok = (abs(mm - v['loop_max_median']) < 0.006 and abs(pm - v['loop_p99_median']) < 0.006)
        bad += 0 if ok else 1
        print('loop', mode, r, 'maxmed', mm, v['loop_max_median'], 'p99med', pm, v['loop_p99_median'], 'OK' if ok else 'MISMATCH')
print('mismatches after rounding:', bad)
