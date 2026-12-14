#!/usr/bin/env python3
"""Phase D: вердикты по колонкам -> verdicts.json + showcase_pii_register.xlsx + preliminary_list.md

Правила вердикта (решение владельца из карточки):
- Основание: имя колонки + подтверждение содержимым (формат значений в выборке LIMIT 50).
- Подтверждено (доля >= 0.6 от непустых в выборке) -> "содержит персональные данные".
- ФИО-подтверждение требует кириллицы >= 0.5 (защита от латинских enum/тегов);
  инициалы (по одному символу) считаются валидной формой ФИО-компонента.
- Колонки name/full_name в неперсональных таблицах при высоком формате ФИО -> спорные
  (названия сущностей неотличимы от ФИО по формату — вердикт наугад запрещён).
- Пустая колонка/таблица, хеши, маски, смешанный контент -> "требует ручной проверки".
- Значения, уже замаскированные в источнике ('*' маски) — фиксируются как ПДн в маске.
"""
import json, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
CAND = json.load(open(os.path.join(HERE, "candidates.json")))["candidates"]
M = json.load(open(os.path.join(HERE, "measurements.json")))
P = json.load(open(os.path.join(HERE, "probes.json")))

PERSON_TABLES = {"onti.user", "talent.package_user", "talent.package_personinfo",
                 "talent.package_telegramauth", "talent.package_usergir",
                 "talent.package_kaggleprofile", "talent.package_persdatahash"}
PART_FIO = {"first_name", "last_name", "middle_name", "midname", "surname",
            "contact_first_name", "contact_last_name", "contact_middle_name",
            "signer_first_name", "signer_last_name", "signer_middle_name"}
FULLNAME = {"name", "full_name", "fio"}
CONTEXT = {"display_name", "director", "writer", "contact", "nick"}

TABLE_HINT = {
 "nto.activity_tag": "теги активностей", "nto.partner": "названия партнёров",
 "nto.profile_cluster": "названия кластеров профилей", "nto.profile_tag": "теги профилей",
 "nto.season": "названия сезонов", "nto.yacontest_problem": "названия задач Яндекс.Контеста",
 "onti.achievement": "названия достижений", "onti.role": "названия ролей",
 "onti.vktemplate": "названия шаблонов ВК", "talent.auth_group": "названия групп прав (Django)",
 "talent.auth_permission": "названия прав (Django, «Can ...»)",
 "talent.event_deferred_notifications_templates": "названия шаблонов отложенных уведомлений",
 "talent.file_meta": "технические имена файлов (hex-подобные)", "talent.lock_namespace": "пространства имён блокировок",
 "talent.package_achievementrole": "названия ролей достижений",
 "talent.package_education": "названия учебных заведений (аббревиатуры)",
 "talent.package_eventfield": "названия полей событий", "talent.package_eventfinancing": "статьи финансирования событий",
 "talent.package_fileupload": "имена загруженных файлов",
 "talent.package_githubrepo": "названия GitHub-репозиториев (owner/repo)",
 "talent.package_gitlabproject": "названия проектов GitLab",
 "talent.package_programminglanguage": "названия языков программирования",
 "talent.package_stackoverflowbadge": "названия бейджей StackOverflow",
 "talent.package_stackoverflowtag": "теги StackOverflow", "talent.package_talentsqlquery": "названия SQL-запросов",
 "talent.package_teamassignmentfield": "названия полей назначений команд",
 "talent.package_teamperson": "enum ролей участника команды (unknown/writer/...)",
 "venue.tag": "теги площадок", "venue.venue": "названия площадок",
 "onti.account": "учетные записи", "onti.user": "учетные записи пользователей платформы onti",
 "talent.package_user": "основная таблица пользователей",
 "talent.package_personinfo": "персональные данные участников",
 "talent.package_telegramauth": "профили Telegram-авторизации",
 "talent.package_usergir": "данные родителей несовершеннолетних (ГИР)",
 "talent.package_persdatahash": "хеши персональных данных для сопоставления",
 "talent.package_legalentity": "юридические лица (подписанты документов)",
 "talent.package_organization": "организации (контактные лица)",
 "talent.package_email": "журнал исходящих писем (адреса получателей)",
 "talent.package_kaggleprofile": "профили Kaggle",
}

def sanitize(mask):
    """гарантия: в артефакт не уходит длинная цифровая/почтовая последовательность;
    реальные домены в email-масках заменяются на domain.ru (домен-пример)"""
    if not mask:
        return ""
    mask = mask.strip()
    if re.search(r"\d{7,}", mask):
        return mask[0] + "***"
    if "@" in mask:
        local, _, _dom = mask.partition("@")
        local = local.rstrip("…").strip()
        if not re.fullmatch(r"[*]|[a-zA-Zа-яА-Я]\*+|\*+\*", local or "*"):
            local = (local[:1] or "*") + "***"
        mask = (local or "*") + "@domain.ru"
    return mask

def rowmap(d):
    if not d or "cols" not in d or "row" not in d:
        return {}
    return {k: v for k, v in zip(d["cols"], d["row"])}

def ival(d, k):
    v = d.get(k)
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0

def shape_for(tbl, col, fallback):
    key = f"{tbl}|{col}"
    sh = P.get("shapes", {}).get(key)
    if sh and sh.get("rows"):
        return sanitize(sh["rows"][0][0])
    return sanitize(fallback)

def probe_for(tbl, col):
    key = f"{tbl}|{col}"
    pr = P.get("probes", {}).get(key)
    if pr and pr.get("rows"):
        return dict(zip(pr["cols"], pr["rows"][0]))
    return None

verdicts = []
for t in sorted(CAND):
    sch, _, name = t.partition(".")
    tot = rowmap(M[t]["total"])
    smp = rowmap(M[t]["sample"])
    total = ival(tot, "total")
    sample_n = ival(smp, "sample_n")
    for i, c in enumerate(CAND[t]):
        a = f"c{i}"
        col = c["column"]
        # целевая проба, если в случайной выборке пусто, а в таблице непустые есть
        tn = ival(tot, f"{a}_nn")
        sn = ival(smp, f"{a}_nn")
        src = smp
        note_probe = ""
        if sn == 0 and tn > 0:
            pr = probe_for(t, col)
            if pr:
                src = {f"{a}_{k}": v for k, v in pr.items() if k not in ("nn", "mask")}
                src[f"{a}_nn"] = pr["nn"]
                src[f"{a}_mask"] = pr["mask"]
                src["sample_n"] = pr["nn"]
                note_probe = " значения взяты целевой выборкой непустых (в случайной выборке пусто); "
        den = max(ival(src, f"{a}_nn"), 1)
        g = lambda k: ival(src, f"{a}_{k}")
        r = {k: g(k) / den for k in ("email", "phone", "snils", "fio", "fio_multi", "init", "cyr", "hex", "star", "masklike")}
        fioeff = (g("fio") + g("init")) / den
        mask = shape_for(t, col, src.get(f"{a}_mask", ""))
        cats, direct = c["cats"], c["direct_fio"]
        confirmed, notes = [], []
        masked_src = r["star"] >= 0.5
        # --- email ---
        if "email" in cats and r["email"] >= 0.6:
            confirmed.append("email")
            if masked_src:
                notes.append(f"значения уже замаскированы в источнике (форма: {mask})")
        # --- телефон ---
        if "телефон" in cats and (r["phone"] >= 0.6 or r["masklike"] >= 0.6):
            confirmed.append("телефон")
            if r["masklike"] >= 0.6:
                notes.append(f"значения замаскированы в источнике звёздочками (форма: {mask})")
        # --- СНИЛС ---
        if "СНИЛС" in cats and (r["snils"] >= 0.6 or r["masklike"] >= 0.6):
            confirmed.append("СНИЛС")
            if r["masklike"] >= 0.6:
                notes.append(f"значения замаскированы в источнике звёздочками (форма: {mask})")
        # --- ФИО ---
        if "ФИО" in cats:
            strong = col in PART_FIO
            fulln = col in FULLNAME
            ctx = col in CONTEXT
            ok_fmt = fioeff >= 0.6 and r["cyr"] >= 0.5
            if strong and ok_fmt:
                confirmed.append("ФИО")
                if r["init"] >= 0.6:
                    notes.append("значения — одиночные буквы (инициалы)")
            elif ((fulln or ctx) and t in PERSON_TABLES and ok_fmt) or (col == "director" and ok_fmt and r["fio_multi"] >= 0.5):
                confirmed.append("ФИО")
        # --- вердикт ---
        RKEY = {"email": "email", "телефон": "phone", "СНИЛС": "snils"}
        if confirmed:
            verdict = "содержит персональные данные"
            if masked_src and "ФИО" in confirmed:
                notes.append("значения замаскированы в источнике")
            parts = [f"{k}={r[RKEY[k]]:.2f}" for k in confirmed if k in RKEY]
            if "ФИО" in confirmed:
                parts.append(f"ФИО-формат={fioeff:.2f}")
            reason = note_probe + ("; ".join(notes) if notes else
                     "формат значений подтверждает категорию (доли совпадений в выборке: " + ", ".join(parts) + ")")
        else:
            verdict = "требует ручной проверки"
            if total == 0:
                reason = "таблица пуста (0 строк)"
            elif tn == 0:
                reason = "колонка пуста во всей таблице (непустых значений нет)"
            elif r["hex"] >= 0.6:
                reason = f"значения — hex-хеши ({g('hex')}/{den} выборки), сырые персональные данные не хранятся; пример: {mask}"
            elif masked_src:
                reason = f"значения замаскированы звёздочками в источнике (форма: {mask}); категорию по содержимому подтвердить нельзя"
            elif "ФИО" in cats and fioeff >= 0.6 and t not in PERSON_TABLES and (col in FULLNAME or col in CONTEXT):
                reason = f"формат совпадает с ФИО ({fioeff:.2f}), но таблица не персональная — содержимое: {TABLE_HINT.get(t, 'названия сущностей')}; пример: {mask}"
            elif "ФИО" in cats and r["init"] >= 0.6 and r["cyr"] < 0.5:
                reason = f"значения — одиночные символы без кириллицы ({g('init')}/{den} выборки): инициалы или обрезки; пример: {mask}"
            else:
                reason = note_probe + f"содержимое не подтверждает ни одну категорию ПДн (ФИО-формат={fioeff:.2f}, email={r['email']:.2f}, тел={r['phone']:.2f}); содержимое: {TABLE_HINT.get(t, '—')}; пример: {mask}"
        verdicts.append({
            "schema": sch, "table": name, "table_full": t, "column": col, "type": c["type"],
            "name_cats": "+".join(cats), "direct_fio": "да" if direct else "нет",
            "sample_n": sample_n,
            "nn_sample": sn, "total_rows": total, "total_nn": tn,
            "probe_nn": (ival(src, f"{a}_nn") if src is not smp else None),
            "probe_note": note_probe.strip() or None,
            "ratios": {k: round(v, 2) for k, v in r.items()},
            "mask": mask, "verdict": verdict,
            "category": "+".join(confirmed) if confirmed else "требует ручной проверки",
            "reason": reason,
        })

with open(os.path.join(HERE, "verdicts.json"), "w", encoding="utf-8") as f:
    json.dump(verdicts, f, ensure_ascii=False, indent=1)

n_pii = sum(1 for v in verdicts if v["verdict"] == "содержит персональные данные")
n_man = len(verdicts) - n_pii
pii_tables = sorted({v["table_full"] for v in verdicts if v["verdict"] == "содержит персональные данные"})
print(f"кандидатов: {len(verdicts)}, подтверждено ПДн: {n_pii}, требует ручной проверки: {n_man}")
print(f"таблиц с подтверждёнными ПДн: {len(pii_tables)}")
for v in verdicts:
    mark = "PII " if v["verdict"] == "содержит персональные данные" else "MAN "
    print(f"{mark}{v['table_full']}.{v['column']:22s} -> {v['category']:18s} | {v['reason'][:90]}")
