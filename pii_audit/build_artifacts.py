#!/usr/bin/env python3
"""Phase D2: деливераблы — showcase_pii_register.xlsx + preliminary_list.md"""
import json, os
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from openpyxl.utils import get_column_letter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
V = json.load(open(os.path.join(HERE, "verdicts.json")))
import sys
sys.path.insert(0, HERE)
from verdict import TABLE_HINT

N_BASE = 255
CAND_TABLES = sorted({v["table_full"] for v in V})
K = len(CAND_TABLES)
M = N_BASE - K
pii = [v for v in V if v["verdict"] == "содержит персональные данные"]
man = [v for v in V if v["verdict"] != "содержит персональные данные"]
SUMMARY = (f"проверено таблиц: {N_BASE} (сверено с select count(*) from information_schema.tables "
           f"where table_schema in ('nto','onti','talent','venue') and table_type='BASE TABLE'), "
           f"кандидатов не найдено: {M}, таблиц с кандидатами: {K}; "
           f"представление talent.team_public проверено по каталогу колонок — кандидатов нет")

# ---------------- XLSX ----------------
wb = Workbook()
ws = wb.active
ws.title = "register"
HEAD = ["схема", "таблица", "колонка", "тип колонки", "категория данных",
        "прямой указатель на ФИО", "непустых значений в выборке", "размер выборки",
        "доля заполнения выборки", "всего строк в таблице (count(*))",
        "непустых значений во всей таблице", "маскированный пример формата",
        "вердикт", "обоснование"]
ws.append(HEAD)
hf = Font(bold=True)
for c in ws[1]:
    c.font = hf
    c.fill = PatternFill("solid", fgColor="DDDDDD")
for v in V:
    fill = ""
    if v["verdict"] == "содержит персональные данные":
        fill = "C6EFCE"
    elif v["category"] == "требует ручной проверки":
        fill = "FFF2CC"
    row = [v["schema"], v["table"], v["column"], v["type"], v["category"], v["direct_fio"],
           v["nn_sample"], v["sample_n"],
           round(v["nn_sample"] / v["sample_n"], 2) if v["sample_n"] else 0,
           v["total_rows"], v["total_nn"], v["mask"], v["verdict"], v["reason"]]
    ws.append(row)
    if fill:
        for c in ws[ws.max_row]:
            c.fill = PatternFill("solid", fgColor=fill)
ws.append([])
ws.append([SUMMARY])
ws[ws.max_row][0].font = Font(bold=True)
widths = [10, 34, 22, 22, 24, 12, 12, 10, 12, 14, 14, 26, 30, 70]
for i, w in enumerate(widths, 1):
    ws.column_dimensions[get_column_letter(i)].width = w
for row in ws.iter_rows(min_row=2):
    for c in row:
        c.alignment = Alignment(wrap_text=True, vertical="top")
ws.freeze_panes = "A2"
xlsx_path = os.path.join(ROOT, "showcase_pii_register.xlsx")
wb.save(xlsx_path)

# ---------------- preliminary_list.md ----------------
def group(rows):
    g = {}
    for v in rows:
        g.setdefault(v["table_full"], []).append(v)
    return g

lines = []
lines.append("# Предварительный список полей с персональными данными — база `showcase`")
lines.append("")
lines.append("Аудит: PostgreSQL 18.6 (за пулером PgBouncer), схемы `nto`, `onti`, `talent`, `venue`.")
lines.append("Основание классификации: имя колонки + подтверждение содержимым (формат значений в выборке до 50 строк;")
lines.append("для колонок, пустых в случайной выборке, — целевая выборка непустых). Полного прохода по строкам не требовалось.")
lines.append("Порог подтверждения категории — совпадение формата не менее 60% непустых значений выборки.")
lines.append("")
lines.append(f"**Покрытие.** {SUMMARY}.")
lines.append("")
lines.append("**Важно об источнике.** Значительная часть данных в базе уже анонимизирована на стороне источника:")
lines.append("email/телефон/СНИЛС во многих таблицах хранятся звёздочными масками (`***@domain.ru`, `********`),")
lines.append("фамилии/отчества в `talent.package_user` и `talent.package_personinfo` — одиночными буквами (инициалами).")
lines.append("Такие колонки подтверждены как поля персональных данных (имя + структура значений), сырых значений в них не обнаружено.")
lines.append("")
lines.append("## 1. Поля с персональными данными (подтверждены)")
lines.append("")
lines.append("| Таблица | Поле(я) | Категория | Прямой указатель на ФИО | Замер (непустых/выборка, всего строк) | Комментарий по таблице |")
lines.append("|---|---|---|---|---|---|")
for t, rows in group(pii).items():
    for i, v in enumerate(rows):
        zm = f"{v['nn_sample']}/{v['sample_n']}, всего {v['total_rows']}"
        lines.append(f"| {t if i == 0 else ''} | `{v['column']}` | {v['category']} | {v['direct_fio']} | {zm} | {TABLE_HINT.get(t, '') if i == 0 else ''} |")
lines.append("")
lines.append("## 2. Спорные случаи / требуют ручной проверки")
lines.append("")
lines.append("Колонки с подходящим именем, но пустые, с несоответствующим содержимым, хеш-значениями или значениями,")
lines.append("замаскированными в источнике так, что категорию подтвердить нельзя. Вердикт «наугад» не выносился.")
lines.append("")
lines.append("| Таблица | Колонка | Обоснование |")
lines.append("|---|---|---|")
for t, rows in group(man).items():
    for i, v in enumerate(rows):
        lines.append(f"| {t if i == 0 else ''} | `{v['column']}` | {v['reason']} |")
lines.append("")
lines.append("## 3. Итог")
lines.append("")
lines.append(f"- Кандидатов по имени: {len(V)} колонок в {K} таблицах.")
lines.append(f"- Подтверждено как персональные данные: {len(pii)} колонок (ФИО / СНИЛС / телефон / email).")
lines.append(f"- Требуют ручной проверки: {len(man)} колонок (см. раздел 2).")
lines.append(f"- {SUMMARY}.")
lines.append("")
md_path = os.path.join(ROOT, "preliminary_list.md")
with open(md_path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
print("written:", xlsx_path, md_path)
print(SUMMARY)
