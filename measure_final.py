#!/usr/bin/env python3
"""R4: финальный замер реестра ПДн — для КАЖДОЙ строки R3_rows (113) правилом R2:
   G = непустых в случайной выборке (order by random() limit 50), H = 50 (или фактический размер,
   если таблица < 50 строк), I = G/H, J = count(*), K = непустых во всей таблице.
Пишет measurements_final.json (SQL + вывод + rc на каждую строку)."""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DB_CLIENT = "/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/showcase-db/showcase_db.py"
ROWS = json.load(open(os.path.join(HERE, "r3_rows.json")))
SAMPLE_N = 50

def pred(r):
    """Вернуть SQL-выражение 'непусто' для строки (колонка может быть jsonb-ключом)."""
    _sch, _tab, col = r["schema"], r["table"], r["column"]
    if "→" in col:
        # jsonb-ключ: extra_data -> email / first_name / last_name
        key = col.split("→")[1].strip()
        return f'btrim(coalesce(extra_data->>\'{key}\',\'\'))'
    # обычная колонка (включая текстовые и jsonb-значение)
    return f'btrim(coalesce("{col}"::text,\'\'))'

def build_queries(r):
    sch, tab = r["schema"], r["table"]
    key = f"{sch}.{tab}.{r['column']}"
    expr = pred(r)
    q_sample = (f'-- R4 sample {key}\n'
                f"select count(*) filter (where {expr}<>'')::text as nn, count(*)::text as n "
                f"from (select * from {sch}.\"{tab}\" order by random() limit {SAMPLE_N}) s")
    q_total = (f'-- R4 total {key}\n'
               f"select count(*)::text as total, count(*) filter (where {expr}<>'')::text as total_nn "
               f"from {sch}.\"{tab}\"")
    return key, q_sample, q_total

def run_batch(sql_lines):
    path = os.path.join(HERE, "final_batch.sql")
    with open(path, "w", encoding="utf-8") as f:
        f.write(";;;\n".join(["SET statement_timeout='240s'"] + sql_lines))
    p = subprocess.run([sys.executable, DB_CLIENT, "--file", path],
                       capture_output=True, text=True, timeout=1800, check=False)
    return p.stdout, p.stderr, p.returncode

def parse(out):
    res = {}
    cur = None; curkey = None
    for line in out.splitlines():
        if line.startswith("SQL: "):
            toks = line[5:].split()
            curkey = None
            if len(toks) >= 4 and toks[0] == "--" and toks[1] == "R4" and toks[2] in ("sample", "total"):
                curkey = f"{toks[2]}|{toks[3]}"
            cur = {"key": curkey, "cols": [], "rows": [], "err": None}
            if curkey:
                res[curkey] = cur
        elif line.startswith("COLS:") and cur is not None:
            cur["cols"] = line[6:].strip().split("|")
        elif line.startswith("ROW:") and cur is not None:
            cur["rows"].append(line[4:].split("|"))
        elif line.startswith("ERR:") and cur is not None:
            cur["err"] = line[5:]
    return res

def main():
    plan = []
    all_sql = []
    for r in ROWS:
        key, q_sample, q_total = build_queries(r)
        plan.append((key, "sample", q_sample))
        plan.append((key, "total", q_total))
        all_sql.append(q_sample)
        all_sql.append(q_total)
    print(f"rows: {len(ROWS)}, queries: {len(plan)}", flush=True)
    out, err, rc = run_batch(all_sql)
    open(os.path.join(HERE, "final_raw_out.txt"), "w", encoding="utf-8").write(out)
    blocks = parse(out)
    print(f"parsed blocks: {len(blocks)}, batch rc: {rc}", flush=True)
    results = {}
    for key, kind, q in plan:
        blk = blocks.get(f"{kind}|{key}")
        results.setdefault(key, {})[kind] = {
            "sql": q, "cols": blk["cols"] if blk else [],
            "rows": blk["rows"] if blk else [], "err": blk["err"] if blk else "NO MATCH",
            "rc": 0 if blk and blk["err"] is None else (1 if blk else rc),
        }
    results["_meta"] = {"total_rc": rc, "stderr_tail": (err or "")[-400:]}
    with open(os.path.join(HERE, "measurements_final.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    # summary
    bad = []
    for r in ROWS:
        key = f"{r['schema']}.{r['table']}.{r['column']}"
        s = results[key]["sample"]; t = results[key]["total"]
        if s["err"] is None and s["rows"]:
            nn, n = int(s["rows"][0][0]), int(s["rows"][0][1])
        else:
            nn, n = "ERR", "ERR"
        total = t["rows"][0][0] if t["rows"] else "?"; tn = t["rows"][0][1] if t["rows"] else "?"
        if isinstance(n, int) and isinstance(total, int) and n == total and total > 50:
            bad.append((key, n, total))
        print(f"{key}: G={nn}/{n} J={total} K={tn} rc={s['rc']},{t['rc']}")
    print("ROWS WITH H==J AND J>50 (must be 0):", len(bad))
    for b in bad:
        print("  BAD:", b)

if __name__ == "__main__":
    main()
