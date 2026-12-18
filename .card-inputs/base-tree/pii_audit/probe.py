#!/usr/bin/env python3
"""Целевые пробы: колонки пустые в случайной выборке + shape-маски для замаскированных."""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DB_CLIENT = "/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/showcase-db/showcase_db.py"

# 1) целевые пробы непустых значений (та же статистика, но WHERE non-empty)
PROBES = [
    ("onti.user", "contact"),
    ("talent.file_meta", "name"),
]
# 2) shape-маски (только значения со звёздочками — безопасно)
SHAPES = [
    ("onti.user", "phone"), ("onti.user", "nick"), ("onti.user", "email"),
    ("talent.package_user", "phone"), ("talent.package_user", "snils"), ("talent.package_user", "email"),
    ("talent.package_personinfo", "phone"), ("talent.package_personinfo", "email"),
    ("talent.package_usergir", "parent_phone"), ("talent.package_usergir", "parent_email"),
    ("onti.account", "email"), ("talent.package_email", "email"),
]

def run(sqls):
    path = os.path.join(HERE, "batches", "probe.sql")
    with open(path, "w", encoding="utf-8") as f:
        f.write(";;;\n".join(["SET statement_timeout='90s'"] + sqls))
    p = subprocess.run([sys.executable, DB_CLIENT, "--file", path], capture_output=True, text=True, timeout=600, check=False)
    res, cur = [], None
    for line in p.stdout.splitlines():
        if line.startswith("SQL: "):
            head = line[5:]
            if "/*P=" in head or "/*S=" in head:
                cur = {"head": head}
                res.append(cur)
            else:
                cur = None
        elif line.startswith("COLS:") and cur is not None:
            cur["cols"] = line[6:].strip().split("|")
        elif line.startswith("ROW:") and cur is not None:
            cur.setdefault("rows", []).append(line[4:].split("|"))
        elif line.startswith("ERR:") and cur is not None:
            cur["err"] = line[5:]
    if p.returncode != 0:
        print("FATAL:", (p.stderr or p.stdout)[-400:])
    return res

def probe_stats(tbl, col):
    sch, _, name = tbl.partition(".")
    q = f'nullif(trim("{col}"::text),\'\')'
    sel = ["count(*) AS nn",
           f"count(*) filter (where \"{col}\"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\\.[^@[:space:]]+$') AS email",
           f"count(*) filter (where regexp_replace(\"{col}\"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{{9}}$') AS phone",
           f"count(*) filter (where regexp_replace(\"{col}\"::text,'[^0-9]','','g') ~ '^[0-9]{{11}}$') AS snils",
           f"count(*) filter (where \"{col}\"::text ~* '^[а-яёa-z][а-яёa-z'' -]{{1,80}}$') AS fio",
           f"count(*) filter (where \"{col}\"::text ~* '^[а-яёa-z][а-яёa-z'' -]{{1,80}}$' and \"{col}\"::text ~ '^[^ ]+( +[^ ]+)+$') AS fio_multi",
           f"count(*) filter (where trim(\"{col}\"::text) ~* '^[а-яёa-z][. ]?$') AS init",
           f"count(*) filter (where \"{col}\"::text ~ '[А-Яа-яЁё]') AS cyr",
           f"count(*) filter (where trim(\"{col}\"::text) ~* '^[0-9a-f]{{16,64}}$') AS hex",
           f"count(*) filter (where \"{col}\"::text like '%*%') AS star",
           f"min(left(translate(\"{col}\"::text, E'\\n\\r\\t|', '    '),10)||'***') AS mask"]
    return f'/*P={tbl}|{col}*/ SELECT {", ".join(sel)} FROM (SELECT * FROM {sch}."{name}" WHERE {q} IS NOT NULL LIMIT 50) s'

def shape_sql(tbl, col):
    sch, _, name = tbl.partition(".")
    return (f'/*S={tbl}|{col}*/ SELECT left(translate("{col}"::text, E\'\\n\\r\\t|\', \'    \'),14)||\'…\' '
            f'FROM {sch}."{name}" WHERE nullif(trim("{col}"::text),\'\') IS NOT NULL AND "{col}" LIKE \'%*%\' LIMIT 3')

def main():
    res = {"probes": {}, "shapes": {}}
    r = run([probe_stats(t, c) for t, c in PROBES])
    for item in r:
        key = item["head"][item["head"].index("/*P=")+4:item["head"].index("*/")]
        res["probes"][key] = {"cols": item.get("cols"), "rows": item.get("rows"), "err": item.get("err")}
    r = run([shape_sql(t, c) for t, c in SHAPES])
    for item in r:
        key = item["head"][item["head"].index("/*S=")+4:item["head"].index("*/")]
        res["shapes"][key] = {"rows": item.get("rows"), "err": item.get("err")}
    with open(os.path.join(HERE, "probes.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    for k, v in res["probes"].items():
        print("PROBE", k, dict(zip(v.get("cols") or [], v["rows"][0])) if v.get("rows") else v.get("err"))
    for k, v in res["shapes"].items():
        print("SHAPE", k, [r[0] for r in v.get("rows", [])], v.get("err", ""))

if __name__ == "__main__":
    main()
