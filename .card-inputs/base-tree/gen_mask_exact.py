import json
r = json.load(open('r3_rows.json'))
out = []
n = 0
for x in r:
    mask = x['mask']
    if mask in ('', '—'):
        continue
    parts = [p.strip() for p in mask.split('/') if p.strip()]
    col = x['column']
    if '→' in col:
        key = col.split('→')[1].strip()
        expr = f"btrim(coalesce(extra_data->>'{key}',''))"
    else:
        expr = f'btrim(coalesce("{col}"::text,\'\'))'
    for p in parts:
        n += 1
        out.append("-- maskcheck {}.{}.{} == {}".format(x['schema'], x['table'], col, p))
        out.append("select count(*)::text from {}.\"{}\" where {} = '{}'".format(x['schema'], x['table'], expr, p))
open('mask_exact.sql', 'w').write(';;;\n'.join(out))
print('checks:', n)
