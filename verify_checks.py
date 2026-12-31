#!/usr/bin/env python3
"""Проверки: (1) топ-20 запрашиваемых на месте; (2) архив выбыл из индекса; (3) sha256 копий."""
import json, re, os, glob, hashlib, sqlite3, datetime, zoneinfo, subprocess

WS = "/home/hermes/.hermes/hermes-agent/.worktrees/t_b8dd0977"
SHARED = "/home/hermes/.hermes/shared-skills"
MSK = zoneinfo.ZoneInfo("Europe/Moscow")
EDIT_DONE = datetime.datetime(2026, 12, 31, 11, 40, tzinfo=MSK).timestamp()

# --- 1. топ-20 по usage14d (b1) ---
u = json.load(open("/home/hermes/.hermes/kanban/workspaces/t_fe846d51/usage14d.json"))["usage"]
top20 = sorted(u.items(), key=lambda kv: -kv[1])[:20]

# активная библиотека: имя навыка -> путь (имя = name из frontmatter; для скорости — по имени каталога)
active_names = set()
for p in glob.glob(f"{SHARED}/**/SKILL.md", recursive=True):
    if "/.archive/" in p:
        continue
    active_names.add(os.path.basename(os.path.dirname(p)))

# живые промпты «после» (4 профиля)
blocks = {}
for prof in ["01-orchestrator", "02-hermes-platform", "03-software-engineer", "09-independent-reviewer"]:
    db = sqlite3.connect(f"file:/home/hermes/.hermes/profiles/{prof}/state.db?mode=ro", uri=True)
    for (pr,) in db.execute("""SELECT COALESCE(NULLIF(s.system_prompt,''), sp.prompt)
        FROM sessions s LEFT JOIN system_prompts sp ON sp.hash=s.system_prompt_hash
        WHERE s.started_at >= ?""", (EDIT_DONE,)):
        m = re.search(r"<available_skills>.*?</available_skills>", pr or "", re.S)
        if m:
            blocks[prof] = m.group(0)

print("=== 1. Топ-20 запрашиваемых (usage14d b1) ===")
missing20 = []
for name, cnt in top20:
    in_lib = name in active_names
    in_idx = {p: (name + ":" in b or f"- {name}" in b) for p, b in blocks.items()}
    ok = in_lib and any(in_idx.values())
    if not ok:
        missing20.append(name)
    print(f"{cnt:4d}  {name:38s} библиотека={'да' if in_lib else 'НЕТ'}  в_индексе={sum(in_idx.values())}/4 профилей")
print("выбывших из топ-20:", missing20 if missing20 else "нет")

# --- 2. архивированные 48: нет в активной библиотеке и в индексе ---
arch = json.load(open("/home/hermes/.hermes/kanban/workspaces/t_c249da2f/final_archive.json"))
print("\n=== 2. Архив final_archive.json ===")
print("тип:", type(arch), "len:", len(arch) if hasattr(arch, "__len__") else "?")
arch_names = arch if isinstance(arch, list) else arch.get("final_archive") or arch.get("archive") or arch.get("names") or list(arch)
if isinstance(arch_names, list) and arch_names and isinstance(arch_names[0], dict):
    arch_names = [x.get("name") or x.get("skill") for x in arch_names]
still_lib = [n for n in arch_names if n in active_names]
still_idx = [n for n in arch_names if any(f"- {n}" in b or (n + ":") in b for b in blocks.values())]
print(f"архивировано: {len(arch_names)}; осталось в активной библиотеке: {still_lib or 'нет'}; осталось в живом индексе: {still_idx or 'нет'}")

# --- 3. sha256: изменённые 366 файлов против всех копий ---
print("\n=== 3. Сверка sha256 копий ===")
man = "/home/hermes/.hermes/shared-skills/.archive/skills-backup-2026-12-31-tranche1/MANIFEST-pre.sha256"
changed = []
for line in open(man):
    h, path = line.split()
    changed.append(path.split("/", 1)[1])  # убрать префикс shared-skills/
print(f"изменённых файлов (манифест бэкапа): {len(changed)}")

def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()

# все копии: ~/.hermes/skills и profiles/*/skills
copy_roots = ["/home/hermes/.hermes/skills"] + sorted(glob.glob("/home/hermes/.hermes/profiles/*/skills"))
mismatch, checked_copies, absent_everywhere = [], 0, 0
touched_profiles = set()
for rel in changed:
    src = f"{SHARED}/{rel}"
    if not os.path.exists(src):
        mismatch.append(("NO-SOURCE", rel)); continue
    h = sha(src)
    found = False
    for root in copy_roots:
        cp = os.path.join(root, rel)
        if os.path.exists(cp):
            found = True
            touched_profiles.add(os.path.dirname(root).split("/")[-1] if "profiles" in root else "~skills")
            checked_copies += 1
            if sha(cp) != h:
                mismatch.append(("DIFF", cp))
    if not found:
        absent_everywhere += 1
print(f"копий изменённых файлов найдено: {checked_copies}; профилей с копиями: {sorted(touched_profiles)}")
print(f"несовпадений sha256: {len(mismatch)} {mismatch[:5]}")
print(f"изменённых файлов без локальных копий (читают через external_dirs): {absent_everywhere}")

# 16-personal: 18 копий из sync_report
sr = json.load(open("/home/hermes/.hermes/kanban/workspaces/t_c249da2f/sync_report.json"))
print("\n=== sync_report.json ===")
print(json.dumps(sr, ensure_ascii=False)[:600])

json.dump({"top20": [{"name": n, "calls": c, "in_lib": n in active_names,
                      "in_idx_profiles": sum(1 for b in blocks.values() if n + ":" in b or f"- {n}" in b)}
                     for n, c in top20],
           "missing_top20": missing20,
           "archived_still_in_lib": still_lib, "archived_still_in_index": still_idx,
           "sha_mismatch": mismatch, "copies_checked": checked_copies,
           "copies_absent_external_dirs": absent_everywhere},
          open(f"{WS}/verify_checks.json", "w"), ensure_ascii=False, indent=1)
print("\nsaved verify_checks.json")
