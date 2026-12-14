#!/usr/bin/env python3
"""Phase C: замеры по таблицам-кандидатам.

Для каждой таблицы с колонками-кандидатами:
  Q_total:  count(*) + count(non-empty) по каждой колонке (полный скан)
  Q_sample: выборка LIMIT 50: непустые, доли форматов (email/phone/snils/fio/multi), маски
  Q_probe:  если в выборке колонка пуста, но в таблице непустые есть — целевая выборка непустых
Результат: measurements.json (чекпоинт после каждого батча).
"""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
DB_CLIENT = "/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/showcase-db/showcase_db.py"
CAND = json.load(open(os.path.join(HERE, "candidates.json")))["candidates"]
OUT = os.path.join(HERE, "measurements.json")
BATCH_DIR = os.path.join(HERE, "batches")
os.makedirs(BATCH_DIR, exist_ok=True)

SAMPLE_N = 50
STMT_TIMEOUT = "90s"

RE_EMAIL = r"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'"
def phone_expr(c): return f"regexp_replace({c}::text,'[^0-9]','','g')"
RE_PHONE = "~ '^(7|8)?[4-9][0-9]{9}$'"
RE_SNILS = "^[0-9]{11}$"
RE_FIO = "'^[а-яёa-z][а-яёa-z'' -]{1,80}$'"
RE_MULTI = "'^[^ ]+( +[^ ]+)+$'"

def nn(c): return f"nullif(trim({c}::text),'')"

def mask_expr(c, cat):
    clean = f"translate({c}::text, E'\\n\\r\\t|', '    ')"
    d = phone_expr(c)
    if cat == "ФИО":
        return f"left({clean},3)||'***'"
    if cat == "email":
        return (f"case when position('@' in {c}::text)>0 then "
                f"left(translate(split_part({c}::text,'@',1),'|/','//'),1)||'***@domain.ru' "
                f"else left({clean},3)||'***' end")
    if cat == "телефон":
        return f"left({d},1)||'***'||right({d},4)"
    if cat == "СНИЛС":
        return f"left({d},3)||'-***-*** ##'"
    raise ValueError(cat)

def sample_select(cols):
    """cols: list of (alias, quoted_ident). returns select-list for sample query"""
    parts = ["count(*) AS sample_n"]
    for i, (a, q) in enumerate(cols):
        parts.append(f"count({nn(q)}) AS {a}_nn")
        parts.append(f"count(*) filter (where {q}{RE_EMAIL}) AS {a}_email")
        parts.append(f"count(*) filter (where {phone_expr(q)} {RE_PHONE}) AS {a}_phone")
        parts.append(f"count(*) filter (where {phone_expr(q)} ~ '{RE_SNILS}') AS {a}_snils")
        parts.append(f"count(*) filter (where {q}::text ~* {RE_FIO}) AS {a}_fio")
        parts.append(f"count(*) filter (where {q}::text ~* {RE_FIO} and {q}::text ~ {RE_MULTI}) AS {a}_fio_multi")
        parts.append(f"count(*) filter (where trim({q}::text) ~* '^[а-яёa-z][. ]?$') AS {a}_init")
        parts.append(f"count(*) filter (where {q}::text ~ '[А-Яа-яЁё]') AS {a}_cyr")
        parts.append(f"count(*) filter (where trim({q}::text) ~* '^[0-9a-f]{{16,64}}$') AS {a}_hex")
        parts.append(f"count(*) filter (where {q}::text like '%*%') AS {a}_star")
        parts.append(f"count(*) filter (where {q}::text like '%*%' and "
                     f"translate({q}::text, '0123456789+()-* .#@', '') = '') AS {a}_masklike")
        cats = COLCATS[q]
        mexprs = "||' ~ '||".join(mask_expr(q, cat) for cat in cats)
        parts.append(f"min({mexprs}) filter (where {nn(q)} is not null) AS {a}_mask")
    return ",\n  ".join(parts)

COLCATS = {}

def build_queries(tbl, cands):
    sch, _, name = tbl.partition(".")
    cols = [(f"c{i}", f'"{c["column"]}"') for i, c in enumerate(cands)]
    for (a, q), c in zip(cols, cands):
        COLCATS[q] = c["cats"]
    qs = []
    # total
    tot = ["count(*) AS total"] + [f"count({nn(q)}) AS {a}_nn" for a, q in cols]
    qs.append((f"/*T={tbl}|K=total*/", f"SELECT {', '.join(tot)} FROM {sch}.\"{name}\""))
    # sample
    qs.append((f"/*T={tbl}|K=sample*/",
               f"SELECT\n  {sample_select(cols)}\nFROM (SELECT * FROM {sch}.\"{name}\" ORDER BY random() LIMIT {SAMPLE_N}) s"))
    return qs

def run_batch(tables):
    """write sql file, run client, parse -> {tbl: {kind: {col: val}}}"""
    global COLCATS
    COLCATS = {}
    sqls = [f"SET statement_timeout='{STMT_TIMEOUT}'"]
    for t in tables:
        for marker, q in build_queries(t, CAND[t]):
            sqls.append(marker + " " + q)
    path = os.path.join(BATCH_DIR, "b_" + "_".join(t.split(".")[0] for t in tables)[:40] + f"_{int(time.time())}.sql")
    with open(path, "w", encoding="utf-8") as f:
        f.write(";;;\n".join(sqls))
    p = subprocess.run([sys.executable, DB_CLIENT, "--file", path],
                       capture_output=True, text=True, timeout=1500, check=False)
    out = p.stdout
    res, cur = {}, {}
    kind = tbl = None
    for line in out.splitlines():
        if line.startswith("SQL: "):
            head = line[5:]
            if "/*T=" in head:
                marker = head[head.index("/*T=")+4:head.index("*/")]
                tbl, kind = marker.split("|K=")
                cur = {}
                res.setdefault(tbl, {})[kind] = cur
                cur["__sql_head__"] = head
            else:
                tbl = kind = None
        elif line.startswith("COLS:") and tbl:
            cur["cols"] = line[6:].strip().split("|")
        elif line.startswith("ROW:") and tbl:
            vals = line[4:].split("|")
            cur["row"] = vals
        elif line.startswith("ERR:") and tbl:
            cur["err"] = line[5:].strip()
    if p.returncode != 0:
        for t in tables:
            res.setdefault(t, {"__fatal__": {"err": (p.stderr or out)[-300:]}})
    return res

def main():
    tables = sorted(CAND)
    done = {}
    if os.path.exists(OUT):
        done = json.load(open(OUT))
    todo = [t for t in tables if t not in done]
    print(f"tables: {len(tables)}, todo: {len(todo)}", flush=True)
    BSIZE = 5
    for i in range(0, len(todo), BSIZE):
        batch = todo[i:i+BSIZE]
        t0 = time.time()
        try:
            res = run_batch(batch)
        except subprocess.TimeoutExpired:
            print(f"batch TIMEOUT: {batch}", flush=True)
            res = {t: {"__fatal__": {"err": "batch timeout >1500s"}} for t in batch}
        done.update(res)
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(done, f, ensure_ascii=False)
        errs = [f"{t}:{k}" for t in batch for k, v in res.get(t, {}).items() if isinstance(v, dict) and v.get("err")]
        print(f"batch {i//BSIZE+1}: {batch} done in {time.time()-t0:.0f}s errs={errs}", flush=True)
    print("ALL DONE", flush=True)

if __name__ == "__main__":
    main()
