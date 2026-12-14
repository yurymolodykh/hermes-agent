#!/usr/bin/env python3
"""R2: воспроизводимый замер «доли заполнения» для каждой колонки-кандидата showcase.

Для каждой колонки-кандидата (talent/onti/nto/venue) одними воспроизводимыми запросами:
  Q_sample: непустых в выборке order by random() limit 50  + размер выборки
  Q_total : count(*) всей таблицы + непустых во всей таблице (count(*) filter)

Записывает в measurements_random50.json: для каждой колонки точный SQL, вывод и rc.
Никаких сырых значений наружу — выборка только агрегируется (count), без вывода значений.
"""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
DB_CLIENT = "/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/showcase-db/showcase_db.py"
CAND = json.load(open(os.path.join(HERE, "pii_audit/candidates.json")))["candidates"]

SAMPLE_N = 50
STMT_TIMEOUT = "120s"

def nn_expr(sch, name, col):
    # безопасная квалификация колонки: только идентификатор
    return f'btrim(coalesce("{col}"::text,\'\'))'

def build_queries(t):
    sch, _, name = t.partition(".")
    cols = [c["column"] for c in CAND[t]]
    ques = []
    for col in cols:
        key = f"{t}|{col}"
        q_sample = (f'-- R2 sample {key}\n'
                    f"select count(*) filter (where btrim(coalesce(\"{col}\"::text,''))<>'')::text as nn, "
                    f"count(*)::text as n "
                    f"from (select * from {sch}.\"{name}\" order by random() limit {SAMPLE_N}) s")
        q_total = (f'-- R2 total {key}\n'
                   f"select count(*)::text as total, "
                   f"count(*) filter (where btrim(coalesce(\"{col}\"::text,''))<>'')::text as total_nn "
                   f"from {sch}.\"{name}\"")
        ques.append((key, q_sample, q_total))
    return ques

def run_sql(sql):
    path = os.path.join(HERE, "pii_audit", "batches", "r2_batch.sql")
    with open(path, "w", encoding="utf-8") as f:
        f.write(sql)
    p = subprocess.run([sys.executable, DB_CLIENT, "--file", path],
                       capture_output=True, text=True, timeout=1800, check=False)
    return p.stdout, p.stderr, p.returncode

def parse(out):
    # parse SQL:/COLS:/ROW:/ERR: blocks keyed by the leading comment marker
    res = {}
    cur = None; curkey = None
    for line in out.splitlines():
        if line.startswith("SQL: "):
            head = line[5:]
            toks = head.split()
            curkey = None
            if len(toks) >= 4 and toks[0] == "--" and toks[1] == "R2" and toks[2] in ("sample", "total"):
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
    tables = sorted(CAND)
    results = {}
    all_sql = [f"SET statement_timeout='{STMT_TIMEOUT}'"]
    # collect all queries
    plan = []
    for t in tables:
        for key, q_sample, q_total in build_queries(t):
            plan.append((key, "sample", q_sample))
            plan.append((key, "total", q_total))
            all_sql.append(q_sample)
            all_sql.append(q_total)
    print(f"columns: {len(set(k for k,_,_ in plan))}, queries: {len(plan)}", flush=True)
    # run in one batch to keep it reproducible (single invocation, rc per batch)
    out, err, rc = run_sql(";;;\n".join(all_sql))
    blocks = parse(out)
    open(os.path.join(HERE, "r2_raw_out.txt"), "w", encoding="utf-8").write(out)
    print(f"parsed blocks: {len(blocks)}", flush=True)
    idx = 0
    for key, kind, q in plan:
        blk = blocks.get(f"{kind}|{key}")
        results.setdefault(key, {})[kind] = {
            "sql": q, "cols": blk["cols"] if blk else [],
            "rows": blk["rows"] if blk else [], "err": blk["err"] if blk else "NO MATCH",
            "rc": 0 if blk and blk["err"] is None else (1 if blk else rc),
        }
        idx += 1
    results["_meta"] = {"total_rc": rc, "stderr_tail": (err or "")[-300:]}
    with open(os.path.join(HERE, "measurements_random50.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    # print summary
    for key in sorted(results):
        if key == "_meta":
            continue
        s, tot = results[key]["sample"], results[key]["total"]
        nn = s["rows"][0][0] if s["rows"] else "?"
        n_ = s["rows"][0][1] if s["rows"] else "?"
        t_ = tot["rows"][0][0] if tot["rows"] else "?"
        tn = tot["rows"][0][1] if tot["rows"] else "?"
        s_rc = s["rc"]; t_rc = tot["rc"]
        print(f"{key}: nn={nn}/{n_} total={t_} total_nn={tn} rc={s_rc},{t_rc}")
    print("batch rc:", rc)

if __name__ == "__main__":
    main()
