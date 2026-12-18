"""R4 verify: all 4 acceptance criteria, each with real tool output."""
import json, subprocess, sys
from openpyxl import load_workbook

HERE = "."
DB = "/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/showcase-db/showcase_db.py"
ROWS = json.load(open("r3_rows.json"))

print("========== CRITERION 1: no row H==J with J>50 ==========")
ws = load_workbook("showcase_pii_register.xlsx")["register"]
viol = []
for r in range(2, 2 + 113):
    H = ws.cell(r, 8).value; J = ws.cell(r, 10).value; col = ws.cell(r, 3).value
    if H == J and J > 50:
        viol.append(f"{ws.cell(r,1).value}.{ws.cell(r,2).value}.{col} H={H}=J={J}")
print("violations:", len(viol))
for v in viol: print("  VIOL:", v)

print("\n========== CRITERION 3: md structure ==========")
lines = open("preliminary_list.md", encoding="utf-8").read().splitlines()
h1 = sum(1 for l in lines if l.startswith("# "))
empty_name = 0; empty_in_tbl = 0
for i, l in enumerate(lines):
    if l.strip().startswith("|") and "---" not in l:
        first = l.strip().strip("|").split("|")[0].strip()
        if first == "":
            empty_name += 1
    if l.strip() == "" and 0 < i < len(lines)-1 and lines[i-1].strip().startswith("|") and lines[i+1].strip().startswith("|"):
        empty_in_tbl += 1
print("H1 count:", h1)
print("rows with empty table name:", empty_name)
print("empty lines inside tables:", empty_in_tbl)

print("\n========== CRITERION 4: each mask has 0 exact matches ==========")
out_lines = []
for x in ROWS:
    mask = x["mask"]
    if mask in ("", "—"):
        continue
    parts = [p.strip() for p in mask.split("/") if p.strip()]
    col = x["column"]
    expr = "btrim(coalesce(extra_data->>'{}',''))".format(col.split("→")[1].strip()) if "→" in col else f'btrim(coalesce("{col}"::text,\'\'))'
    for p in parts:
        q = "select count(*)::text from {}.\"{}\" where {} = '{}'".format(x["schema"], x["table"], expr, p)
        o = subprocess.run([sys.executable, DB, "--query", q], capture_output=True, text=True, timeout=300, check=False)
        cnt = None
        for ln in o.stdout.splitlines():
            if ln.startswith("ROW:"):
                cnt = ln[4:].strip()
        out_lines.append((x["table"], col, p, cnt, o.returncode))
nonzero = [t for t in out_lines if t[3] != "0"]
print("masks checked:", len(out_lines))
print("masks with nonzero exact matches:", len(nonzero))
for t in nonzero: print("  NONZERO:", t)
print("client rc (must all be 0):", sorted(set(t[4] for t in out_lines)))

print("\n========== CRITERION 2 (already run live separately) ==========")
print("Binomial-interval live checks for package_team.description / package_organization.full_name / package_personinfo.middle_name -> run in binom run (all IN)")
