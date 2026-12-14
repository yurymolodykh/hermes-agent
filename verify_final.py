"""Проверка приёмки реестра: читает сгенерированные файлы и проверяет 3 программных критерия."""
import json
from openpyxl import load_workbook

# ---------- Criterion 1: no row with sample-size == table-size unless table <= 50 ----------
wb = load_workbook("showcase_pii_register.xlsx")
ws = wb["register"]
# header row 1, data rows 2..114, SUMMARY row 115, blank,bold 116
viol = []
declared = []
for r in range(2, 2 + 113):
    sch = ws.cell(r, 1).value
    tab = ws.cell(r, 2).value
    col = ws.cell(r, 3).value
    H = ws.cell(r, 8).value   # размер выборки
    J = ws.cell(r, 10).value  # всего строк
    note = ws.cell(r, 12).value or ""
    if H == J and J > 50:
        viol.append(f"{sch}.{tab}.{col}: H={H}=J={J}")
    if J < 50 and H == J:
        declared.append(f"{sch}.{tab}.{col}: H={H}=J={J}")
    if J < 50 and H != J:
        viol.append(f"LEAK {sch}.{tab}.{col}: H={H} J={J} (<50)")
# also check no H == J where J > 50 silently
print("C1: data rows checked:", 113)
print("C1: VIOLATIONS (H==J and J>50):", len(viol))
for v in viol:
    print("   VIOL:", v)
print("C1: declared small tables (H==J<50):", len(declared))

# ---------- Criterion 3: md parses ----------
with open("preliminary_list.md", encoding="utf-8") as f:
    md = f.read()
lines = md.splitlines()
h1 = [i for i, l in enumerate(lines) if l.startswith("# ")]
print("\nC3: H1 count:", len(h1))
# empty table-name in tables: in a table row '| name | ... |', empty first cell
empty_tname = []
in_tbl = False
empty_tbl_lines = 0
for i, l in enumerate(lines):
    if l.strip().startswith("|"):
        # inside a table context
        pass
    # a data row whose first cell between pipes is empty and the row isn't the header/separator
    if l.strip().startswith("|") and "---" not in l and l.strip() != "|---|":
        cells = l.strip().strip("|").split("|")
        first = cells[0].strip()
        if first == "":
            empty_tname.append((i, l.strip()))
    if l.strip() == "" and i > 0 and i + 1 < len(lines) and lines[i-1].strip().startswith("|") and lines[i+1].strip().startswith("|"):
        empty_tbl_lines += 1
print("C3: rows with empty table name:", len(empty_tname))
print("C3: empty lines inside tables:", empty_tbl_lines)
print("C3: total non-empty lines:", sum(1 for l in lines if l.strip()))
