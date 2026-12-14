#!/usr/bin/env python3
"""Phase E: проверка деливераблов на сырые ПДн и целостность (критерии приёмки)."""
import json, os, re, sys
from openpyxl import load_workbook

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
XLSX = os.path.join(ROOT, "showcase_pii_register.xlsx")
MD = os.path.join(ROOT, "preliminary_list.md")

text = open(MD, encoding="utf-8").read()
wb = load_workbook(XLSX)
ws = wb["register"]
cells = []
for row in ws.iter_rows(values_only=True):
    for c in row:
        if c is not None:
            cells.append(str(c))
xlsx_text = "\n".join(cells)
all_text = text + "\n" + xlsx_text

fails = []
# 1) 11-значные последовательности цифр (СНИЛС/телефон)
hits = re.findall(r"(?<!\d)\d{11}(?!\d)", all_text)
if hits: fails.append(f"11-значные цифры: {hits[:5]}")
# 2) 10-значные (телефон без кода страны) — маски вида 7***0130 не попадают
hits = re.findall(r"(?<!\d)[+]?[78]\d{10}(?!\d)", all_text)
if hits: fails.append(f"телефонные последовательности: {hits[:5]}")
# 3) email с реальным локалом (>=4 алфавитно-цифровых символов до @), кроме домена-примера
hits = [h for h in re.findall(r"[A-Za-z0-9._%+-]{4,}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", all_text)
        if "domain.ru" not in h]
if hits: fails.append(f"email с реальным адресом: {hits[:5]}")
# 4) домены примеров: все @ в артефактах — только domain.ru
bad_at = [ln for ln in all_text.splitlines() if "@" in ln and "domain.ru" not in ln]
if bad_at: fails.append(f"строки с @ вне домена-примера: {bad_at[:3]}")
# 5) ФИО-подобные последовательности: 2+ слова с заглавной кириллицы, 4+ буквы, без маски
hits = re.findall(r"(?<![А-Яа-яЁё])(?:[А-Я][а-яё]{3,}\s){2}[А-Я][а-яё]{3,}(?![А-Яа-яЁё])", all_text)
if hits: fails.append(f"ФИО-подобные последовательности: {hits[:5]}")
# 6) целостность реестра
rows = list(ws.iter_rows(values_only=True))
header, data = rows[0], [r for r in rows[1:] if r[0] and r[0] != "ИТОГ:" and "проверено таблиц" not in str(r[0])]
data = [r for r in data if r[1]]  # строки-кандидаты
summary_rows = [r for r in rows if r[0] and "проверено таблиц" in str(r[0])]
n_pii = sum(1 for r in data if r[12] == "содержит персональные данные")
no_measure = [r[2] for r in data if r[12] == "содержит персональные данные" and (r[6] is None or r[9] is None)]
if no_measure: fails.append(f"ПДн без замера: {no_measure}")
if not summary_rows: fails.append("нет строки-итога покрытия")
V = json.load(open(os.path.join(HERE, "verdicts.json")))
if len(data) != len(V): fails.append(f"строк реестра {len(data)} != кандидатов {len(V)}")
if n_pii != sum(1 for v in V if v["verdict"] == "содержит персональные данные"):
    fails.append("расхождение числа ПДн")
# 7) md: покрытие и разделы
for needle in ["проверено таблиц: 255", "кандидатов не найдено: 215", "таблиц с кандидатами: 40",
               "Спорные случаи", "team_public"]:
    if needle not in text: fails.append(f"в md нет: {needle}")
# 8) прямой указатель на ФИО проставлен
direct = [r[2] for r in data if r[5] == "да"]
if not direct: fails.append("нет ни одного флага «прямой указатель на ФИО»")

print(f"строк-кандидатов в XLSX: {len(data)}, из них ПДн: {n_pii}, спорных: {len(data)-n_pii}")
print(f"флаг «прямой указатель на ФИО» = да: {len(direct)} колонок")
print(f"проверок: 8 групп; FAILS: {len(fails)}")
for f in fails:
    print("FAIL:", f)
print("VERIFY:", "OK" if not fails else "FAILED")
sys.exit(1 if fails else 0)
