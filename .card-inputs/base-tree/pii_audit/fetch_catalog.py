#!/usr/bin/env python3
"""Phase A: pull column catalog from showcase DB -> catalog.json"""
import json, subprocess, sys, os

DB_CLIENT = "/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/showcase-db/showcase_db.py"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog.json")

SQL = ("SELECT table_schema, table_name, column_name, data_type "
       "FROM information_schema.columns "
       "WHERE table_schema IN ('nto','onti','talent','venue') "
       "ORDER BY table_schema, table_name, ordinal_position")

def run(sql):
    p = subprocess.run([sys.executable, DB_CLIENT, "--query", sql],
                       capture_output=True, text=True, timeout=300, check=False)
    if p.returncode != 0:
        raise RuntimeError(p.stderr[:500])
    rows = []
    for line in p.stdout.splitlines():
        if line.startswith("ROW: "):
            rows.append(line[5:].split("|"))
        elif line.startswith("ERR:"):
            raise RuntimeError(line)
    return rows

def main():
    rows = run(SQL)
    cols = [{"schema": r[0], "table": r[1], "column": r[2], "type": r[3]} for r in rows]
    tables = sorted({(c["schema"], c["table"]) for c in cols})
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(cols, f, ensure_ascii=False)
    print("columns:", len(cols), "tables+views:", len(tables))
    base = [t for t in tables if t != ("talent", "team_public")]
    print("base tables in catalog:", len(base), "(expect 255)")

if __name__ == "__main__":
    main()
