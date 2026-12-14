#!/usr/bin/env python3
"""R2: пересборка showcase_pii_register.xlsx и preliminary_list.md из regenerated verdicts.json
(случайная выборка order by random() limit 50).

Дефект D5 (t_97be420d): «доля заполнения выборки» считалась по целевой выборке непустых -> не
воспроизводилась. Теперь verdicts.json несёт nn_sample/sample_n из случайной выборки (50), а
probe-доля (целевая выборка непустых) вынесена в отдельный помеченный столбец.
"""
import json, os
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from openpyxl.utils import get_column_letter

HERE = os.path.dirname(os.path.abspath(__file__))
V = json.load(open(os.path.join(HERE, "pii_audit", "verdicts.json")))
# Канонический per-column случайный замер (одна воспроизводимая команда на колонку, rc=0):
# используется для G/H/I/J/K реестра, чтобы реестр точно совпал с R2_reproducibility_report.md.
R = json.load(open(os.path.join(HERE, "measurements_random50_run1.json")))
CANON = {}
for k, v in R.items():
    if k == "_meta":
        continue
    CANON[k] = {
        "nn": int(v["sample"]["rows"][0][0]),
        "n": int(v["sample"]["rows"][0][1]),
        "total": int(v["total"]["rows"][0][0]),
        "total_nn": int(v["total"]["rows"][0][1]),
        "sql": v["sample"]["sql"], "rc": v["sample"]["rc"],
    }

N_BASE = 255
K = len({v["table_full"] for v in V})
M2 = N_BASE - K
SUMMARY = (f"проверено таблиц: {N_BASE} (сверено с select count(*) from information_schema.tables "
           f"where table_schema in ('nto','onti','talent','venue') and table_type='BASE TABLE'), "
           f"кандидатов не найдено: {M2}, таблиц с кандидатами: {K}; "
           f"представление talent.team_public проверено по каталогу колонок — кандидатов нет")

# ---------------- XLSX ----------------
wb = Workbook()
ws = wb.active
ws.title = "register"
HEAD = ["схема", "таблица", "колонка", "тип колонки", "категория данных",
        "прямой указатель на ФИО",
        "непустых в случайной выборке (order by random() limit 50)", "размер выборки",
        "доля заполнения выборки", "всего строк в таблице (count(*))",
        "непустых во всей таблице",
        "доля в целевой выборке непустых (пометка)",
        "маскированный пример формата", "вердикт", "обоснование"]
ws.append(HEAD)
hf = Font(bold=True)
for c in ws[1]:
    c.font = hf
    c.fill = PatternFill("solid", fgColor="DDDDDD")
for v in sorted(V, key=lambda x: (x["schema"], x["table"], x["column"])):
    fill = ""
    if v["verdict"] == "содержит персональные данные":
        fill = "C6EFCE"
    elif v["category"] == "требует ручной проверки":
        fill = "FFF2CC"
    can = CANON.get(f"{v['table_full']}|{v['column']}")
    nn = can["nn"] if can else v["nn_sample"]
    n = can["n"] if can else v["sample_n"]
    total = can["total"] if can else v["total_rows"]
    total_nn = can["total_nn"] if can else v["total_nn"]
    frac = round(nn / n, 2) if n else 0
    probe_label = ""
    if v.get("probe_note") and v.get("probe_nn"):
        probe_label = f"{v['probe_nn']} (доля в целевой выборке непустых)"
    ws.append([v["schema"], v["table"], v["column"], v["type"], v["category"], v["direct_fio"],
               nn, n, frac, total, total_nn, probe_label,
               v["mask"], v["verdict"], v["reason"]])
    if fill:
        for c in ws[ws.max_row]:
            c.fill = PatternFill("solid", fgColor=fill)
ws.append([])
ws.append([SUMMARY])
ws[ws.max_row][0].font = Font(bold=True)
widths = [8, 32, 20, 20, 22, 12, 22, 8, 12, 14, 12, 22, 22, 28, 70]
for i, w in enumerate(widths, 1):
    ws.column_dimensions[get_column_letter(i)].width = w
for row in ws.iter_rows(min_row=2):
    for c in row:
        c.alignment = Alignment(wrap_text=True, vertical="top")
ws.freeze_panes = "A2"
xlsx_path = os.path.join(HERE, "showcase_pii_register.xlsx")
wb.save(xlsx_path)

# ---------------- preliminary_list.md ----------------
def group(xs):
    g = {}
    for v in xs:
        g.setdefault(v["table_full"], []).append(v)
    return g

pii = [v for v in V if v["verdict"] == "содержит персональные данные"]
man = [v for v in V if v["verdict"] != "содержит персональные данные"]
lines = []
lines.append("# Предварительный список полей с персональными данными — база `showcase` (R2)")
lines.append("")
lines.append("Аудит: PostgreSQL 18.6 (за пулером PgBouncer), схемы `nto`, `onti`, `talent`, `venue`.")
lines.append("Замер «доля заполнения выборки» воспроизводим: для каждой колонки один запрос")
lines.append("`select count(*) filter (where btrim(coalesce(<col>,''))<>'') from (select * from <таблица> order by random() limit 50) s`;")
lines.append("доля = непустых/50. Команда и вывод каждого замера — в `R2_reproducibility_report.md`.")
lines.append("Порог подтверждения категории — совпадение формата не менее 60% непустых значений выборки.")
lines.append("")
lines.append(f"**Покрытие.** {SUMMARY}.")
lines.append("")
lines.append("**Важно об источнике.** Значительная часть данных в базе уже анонимизирована на стороне источника:")
lines.append("email/телефон/СНИЛС во многих таблицах хранятся звёздочными масками (`***@domain.ru`, `********`),")
lines.append("фамилии/отчества в `talent.package_user` и `talent.package_personinfo` — одиночными буквами (инициалами).")
lines.append("")
lines.append("## 1. Поля с персональными данными (подтверждены)")
lines.append("")
lines.append("| Таблица | Поле(я) | Категория | Прямой указатель на ФИО | Доля заполнения (непустых/50) | Всего строк | Непустых во всей таблице |")
lines.append("|---|---|---|---|---|---|---|")
for t, gr in group(pii).items():
    for i, v in enumerate(gr):
        can = CANON.get(f"{v['table_full']}|{v['column']}")
        nn = can["nn"] if can else v["nn_sample"]
        n = can["n"] if can else v["sample_n"]
        total = can["total"] if can else v["total_rows"]
        total_nn = can["total_nn"] if can else v["total_nn"]
        frac = f"{nn}/{n} ({nn/n:.2f})" if n else "—"
        lines.append(f"| {t if i == 0 else ''} | `{v['column']}` | {v['category']} | {v['direct_fio']} | {frac} | {total} | {total_nn} |")
lines.append("")
lines.append("## 2. Спорные случаи / требуют ручной проверки")
lines.append("")
lines.append("| Таблица | Колонка | Обоснование |")
lines.append("|---|---|---|")
for t, gr in group(man).items():
    for i, v in enumerate(gr):
        lines.append(f"| {t if i == 0 else ''} | `{v['column']}` | {v['reason']} |")
lines.append("")
lines.append("## 3. Итог")
lines.append("")
lines.append(f"- Кандидатов по имени: {len(V)} колонок в {K} таблицах.")
lines.append(f"- Подтверждено как персональные данные: {len(pii)} колонок (ФИО / СНИЛС / телефон / email).")
lines.append(f"- Требуют ручной проверки: {len(man)} колонок (см. раздел 2).")
lines.append(f"- {SUMMARY}.")
lines.append("")
md_path = os.path.join(HERE, "preliminary_list.md")
with open(md_path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
print("written:", xlsx_path, md_path)
print(SUMMARY)
print("PII:", len(pii), "MAN:", len(man))
probe_cols = [f"{v['table_full']}.{v['column']}" for v in V if v.get("probe_note")]
print("probe-label columns (доля в целевой выборке непустых):", probe_cols)
