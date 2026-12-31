#!/usr/bin/env python3
"""Замер «после»: промпты сессий, начатых после правки библиотеки навыков (11:40 MSK 31.12.2026).
Метод как в q5: profiles/<p>/state.db, sessions.system_prompt / system_prompts.prompt.
"""
import sqlite3, statistics, json, re, datetime, zoneinfo, sys

MSK = zoneinfo.ZoneInfo("Europe/Moscow")
EDIT_DONE = datetime.datetime(2026, 12, 31, 11, 40, tzinfo=MSK).timestamp()
# окно «до» как в q5: 16.12–30.12.2026
W0 = datetime.datetime(2026, 12, 16, 0, 0, tzinfo=MSK).timestamp()
W1 = datetime.datetime(2026, 12, 31, 0, 0, tzinfo=MSK).timestamp()

PROFILES = ["01-orchestrator", "02-hermes-platform", "06-contest-methodologist", "07-document-producer"]

def block_stats(prompt):
    """len всего промпта и блока <available_skills> (с тегами), число записей."""
    if not prompt:
        return None
    m = re.search(r"<available_skills>.*?</available_skills>", prompt, re.S)
    if not m:
        return {"total": len(prompt), "block": None, "entries": None}
    blk = m.group(0)
    # записи: строки вида "- name: desc" внутри блока
    entries = len(re.findall(r"^\s+- ", blk, re.M))
    return {"total": len(prompt), "block": len(blk), "entries": entries}

out = {}
for p in PROFILES:
    db = sqlite3.connect(f"file:/home/hermes/.hermes/profiles/{p}/state.db?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    res = {"after": [], "before": []}
    rows = db.execute("""
        SELECT s.id, s.started_at, s.model, s.source,
               COALESCE(NULLIF(s.system_prompt,''), sp.prompt) AS prompt
        FROM sessions s LEFT JOIN system_prompts sp ON sp.hash = s.system_prompt_hash
        WHERE s.started_at >= ?
        ORDER BY s.started_at""", (EDIT_DONE,)).fetchall()
    for r in rows:
        st = block_stats(r["prompt"])
        if st is None:
            continue
        st.update({"session": r["id"][:24], "started": datetime.datetime.fromtimestamp(r["started_at"], MSK).strftime("%H:%M:%S"),
                   "model": r["model"], "source": r["source"]})
        res["after"].append(st)
    # «до»: медиана по окну q5 (для сверки с цифрой карточки)
    before = []
    for r in db.execute("""
        SELECT COALESCE(NULLIF(s.system_prompt,''), sp.prompt) AS prompt
        FROM sessions s LEFT JOIN system_prompts sp ON sp.hash = s.system_prompt_hash
        WHERE s.started_at >= ? AND s.started_at < ?""", (W0, W1)):
        st = block_stats(r["prompt"])
        if st:
            before.append(st)
    res["before_n"] = len(before)
    if before:
        res["before_median_total"] = statistics.median(x["total"] for x in before)
        blks = [x["block"] for x in before if x["block"]]
        res["before_median_block"] = statistics.median(blks) if blks else None
        res["before_median_share_pct"] = round(100 * res["before_median_block"] / res["before_median_total"], 1) if res["before_median_block"] else None
    out[p] = res
    print(f"== {p}: сессий после 11:40 = {len(res['after'])}, с промптом до = {res['before_n']}")
    for st in res["after"]:
        print(f"   {st['started']} src={st['source']:<8} model={st['model']} total={st['total']} block={st['block']} entries={st['entries']}")
    if before:
        print(f"   ДО (медиана 16–30.12): total={res['before_median_total']:.0f} block={res['before_median_block']} share={res['before_median_share_pct']}%")

with open("/home/hermes/.hermes/hermes-agent/.worktrees/t_b8dd0977/measure_after.json", "w") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
print("saved measure_after.json")
