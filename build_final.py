"""R4: финальная пересборка showcase_pii_register.xlsx и preliminary_list.md.
Состав/охват/маски/флаги/вердикт/обоснование — из R3_rows.json (113 строк, источник wt/t_181adec8).
Замеры G/H/I/J/K — из measurements_final.json (живой random-50 правилом R2 для КАЖДОЙ строки).
"""
import json, os
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from openpyxl.utils import get_column_letter

HERE = os.path.dirname(os.path.abspath(__file__))
ROWS = json.load(open(os.path.join(HERE, "r3_rows.json")))
M = json.load(open(os.path.join(HERE, "measurements_final.json")))

def meas(x):
    key = "{}.{}.{}".format(x["schema"], x["table"], x["column"])
    return M.get(key)

N_BASE = 255
K = len({v["table"] for v in ROWS})
# реальное покрытие: 255 базовых + представление team_public
M2 = N_BASE - len({v["table"] for v in ROWS if v["table"] != "team_public"})
SUMMARY = (f"проверено таблиц: {N_BASE} базовых (nto, onti, talent, venue) + представление talent.team_public; "
           f"кандидатов не найдено: {M2}, таблиц с кандидатами: {K} (содержательных строк в реестре: {len(ROWS)})")

# ---------- XLSX ----------
wb = Workbook()
ws = wb.active
ws.title = "register"
HEAD = ["схема", "таблица", "колонка", "тип колонки", "категория данных",
        "прямой указатель на ФИО",
        "непустых в случайной выборке (order by random() limit 50)", "размер выборки",
        "доля заполнения выборки", "всего строк в таблице (count(*))",
        "непустых во всей таблице",
        "примечание о выборке",
        "маскированный пример формата", "вердикт", "обоснование"]
ws.append(HEAD)
hf = Font(bold=True)
for c in ws[1]:
    c.font = hf
    c.fill = PatternFill("solid", fgColor="DDDDDD")

pii_cnt = man_cnt = 0
small_rows = []
for x in sorted(ROWS, key=lambda v: (v["schema"], v["table"], v["column"])):
    fill = ""
    if x["verdict"] == "содержит персональные данные":
        fill = "C6EFCE"
        pii_cnt += 1
    elif x["cat"] == "требует ручной проверки":
        fill = "FFF2CC"
        man_cnt += 1
    m = meas(x)
    nn = int(m["sample"]["rows"][0][0])
    n = int(m["sample"]["rows"][0][1])
    total = int(m["total"]["rows"][0][0])
    tn = int(m["total"]["rows"][0][1])
    frac = round(nn / n, 2) if n else 0
    note = ""
    if total < 50:
        note = f"размер выборки = размер таблицы ({total} строк, < 50); случайная выборка 50 неприменима"
        small_rows.append(f"{x['schema']}.{x['table']}.{x['column']} (H={n}=J={total})")
    row = [x["schema"], x["table"], x["column"], x["typ"], x["cat"], x["flag"],
           nn, n, frac, total, tn, note, x["mask"], x["verdict"], x["obos"]]
    ws.append(row)
    if fill:
        for c in ws[ws.max_row]:
            c.fill = PatternFill("solid", fgColor=fill)
ws.append([])
ws.append([SUMMARY])
ws[ws.max_row][0].font = Font(bold=True)
widths = [8, 28, 24, 22, 28, 12, 24, 10, 12, 16, 14, 34, 26, 28, 80]
for i, w in enumerate(widths, 1):
    ws.column_dimensions[get_column_letter(i)].width = w
for row in ws.iter_rows(min_row=2):
    for c in row:
        c.alignment = Alignment(wrap_text=True, vertical="top")
ws.freeze_panes = "A2"
xlsx_path = os.path.join(HERE, "showcase_pii_register.xlsx")
wb.save(xlsx_path)

# ---------- preliminary_list.md ----------
def group(xs):
    g = {}
    for v in xs:
        g.setdefault(v["table"], []).append(v)
    return g

pii = [v for v in ROWS if v["verdict"] == "содержит персональные данные"]
man = [v for v in ROWS if v["verdict"] != "содержит персональные данные"]
lines = []
lines.append("# Предварительный список полей с персональными данными — база `showcase` (R4, финальная пересборка поверх main)")
lines.append("")
lines.append("Аудит: PostgreSQL 18.6 (за пулером PgBouncer), схемы `nto`, `onti`, `talent`, `venue`;")
lines.append("представление `talent.team_public` проверено фактически (не по каталогу).")
lines.append("Замер «непустых в случайной выборке» воспроизводим: для каждой колонки один запрос")
lines.append("`select count(*) filter (where btrim(coalesce(<кол>,''))<>'') from (select * from <таблица> order by random() limit 50) s`;")
lines.append("для таблиц < 50 строк размер выборки = фактический размер таблицы (указан отдельным столбцом).")
lines.append("Маски-примеры — шаблоны формата; для каждой маски 0 точных совпадений в базе (SQL-проверка rc=0).")
lines.append("")
lines.append(f"**Покрытие.** {SUMMARY}.")
lines.append("")
lines.append("**Важно об источнике.** Значительная часть данных в базе уже анонимизирована на стороне источника:")
lines.append("email/телефон/СНИЛС во многих таблицах хранятся звёздочными масками (`***@domain.ru`, `********`),")
lines.append("фамилии/отчества в `talent.package_user` и `talent.package_personinfo` — одиночными буквами (инициалами);")
lines.append("`talent.package_telegramauth.last_name` хранит только первую букву фамилии (обрезка ФИО, категория сохраняется).")
lines.append("")
lines.append("## 1. Поля с персональными данными (подтверждены)")
lines.append("")
lines.append("| Таблица | Поле(я) | Категория | Прямой указатель на ФИО | Доля заполнения (непустых/размер выборки) | Всего строк | Непустых во всей таблице |")
lines.append("|---|---|---|---|---|---|---|")
for t, gr in group(pii).items():
    for v in gr:
        m = meas(v)
        nn = int(m["sample"]["rows"][0][0]); n = int(m["sample"]["rows"][0][1])
        total = int(m["total"]["rows"][0][0]); tn = int(m["total"]["rows"][0][1])
        frac = f"{nn}/{n} ({nn / n:.2f})" if n else "—"
        lines.append("| {} | `{}` | {} | {} | {} | {} | {} |".format(t, v["column"], v["cat"], v["flag"], frac, total, tn))
lines.append("")
lines.append("## 2. Спорные случаи / требуют ручной проверки")
lines.append("")
lines.append("| Таблица | Колонка | Обоснование |")
lines.append("|---|---|---|")
for t, gr in group(man).items():
    for v in gr:
        lines.append("| {} | `{}` | {} |".format(t, v["column"], v["obos"]))
lines.append("")
lines.append("## 3. Итог")
lines.append("")
lines.append(f"- Содержательных строк в реестре: {len(ROWS)} колонок.")
lines.append(f"- Подтверждено как персональные данные: {len(pii)} колонок (ФИО / СНИЛС / телефон / email / комбинированные).")
lines.append(f"- Требуют ручной проверки: {len(man)} колонок (см. раздел 2).")
lines.append(f"- {SUMMARY}.")
lines.append("")
lines.append(f"- Все строки замерены случайной выборкой 50 (правило воспроизводимости); таблиц < 50 строк: {len(small_rows)}.")
lines.append("")
md_path = os.path.join(HERE, "preliminary_list.md")
with open(md_path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")

print("written:", xlsx_path)
print(md_path)
print("SUMMARY:", SUMMARY)
print("PII:", pii_cnt, "MAN:", man_cnt)
print("small tables (<50, H=J явно):", len(small_rows))
for s in small_rows:
    print("   ", s)
