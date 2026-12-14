#!/usr/bin/env python3
"""Phase B: classify candidate columns by name -> candidates.json"""
import json, os, collections

HERE = os.path.dirname(os.path.abspath(__file__))
cols = json.load(open(os.path.join(HERE, "catalog.json")))

# --- candidate name sets (derived from full unique-name scan of 1667 columns) ---
FIO_DIRECT = {  # прямой указатель на ФИО (список владельца + прямые варианты)
    "name", "first_name", "last_name", "middle_name", "midname", "full_name",
    "surname", "contact_first_name", "contact_last_name", "contact_middle_name",
    "signer_first_name", "signer_last_name", "signer_middle_name",
}
FIO_CONTEXT = {  # кандидат на ФИО, но не прямой указатель
    "display_name", "director", "writer", "contact", "nick",
}
PHONE = {"phone", "contact_phone", "parent_phone", "signer_phone"}
EMAIL = {"email", "contact_email", "parent_email", "signer_email"}
SNILS = {"snils", "sniils", "insurance_number"}

# явно исключены (имена встречались в скане, ПДн по решению владельца не являются):
EXCLUDED_NOTES = {
    "collect_phones": "флаг-настройка (собирать ли телефоны), не значение телефона",
    "collect_snils": "флаг-настройка, не значение СНИЛС",
    "phone_confirmed": "флаг подтверждения",
    "no_middle_name": "булев флаг",
    "notification_email_message": "текст уведомления, не адрес",
    "emailcode_id": "id",
    "kaggle_username": "логин сторонней платформы (по решению владельца id сторонних платформ не ПДн)",
    "username": "логин сторонней платформы (kaggle/telegram)",
    "telegram_id": "id сторонней платформы",
    "short_name": "краткое название организации/сущности",
    "name_with_type": "название гео-объекта с типом",
    "codename": "машинное имя права",
    "namespace": "служебное",
    "signer_post": "должность, не ФИО",
    "contact_link": "ссылка",
    "is_personal": "булев флаг",
    "person_id": "id", "persons_count": "счётчик",
    "cancellation_reason": "текст причины", "requires_telegram": "флаг",
}

def classify(colname):
    n = colname.lower()
    cats, direct = [], False
    if n in FIO_DIRECT:
        cats.append("ФИО"); direct = True
    elif n in FIO_CONTEXT:
        cats.append("ФИО"); direct = False
    if n in PHONE:
        cats.append("телефон")
    if n in EMAIL:
        cats.append("email")
    if n in SNILS:
        cats.append("СНИЛС")
    return cats, direct

cands = collections.defaultdict(list)  # "schema.table" -> [ {column,type,cats,direct} ]
for c in cols:
    cats, direct = classify(c["column"])
    if cats:
        cands[f'{c["schema"]}.{c["table"]}'].append(
            {"column": c["column"], "type": c["type"], "cats": cats, "direct_fio": direct})

out = {"candidates": dict(cands), "excluded_notes": EXCLUDED_NOTES}
with open(os.path.join(HERE, "candidates.json"), "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)

n_tables = len(cands)
n_cols = sum(len(v) for v in cands.values())
print(f"tables with candidates: {n_tables}, candidate columns: {n_cols}")
for t, cs in sorted(cands.items()):
    print(t, "->", ", ".join(f'{x["column"]}[{"/".join(x["cats"])}]' for x in cs))
