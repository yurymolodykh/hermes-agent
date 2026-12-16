#!/usr/bin/env python3
"""
mission_autopilot.py — самодвижение миссии: вердикт приёмки сам превращается в
карточку доработки, готовая работа сама уходит диспетчеру, принятый итог сам
ставится на сдачу владельцу.

ЗАЧЕМ. Разбор 2026-12-13: цепочка карточек доходила до вердикта «доработка» и
вставала. Диспетчер исполняет карточки, но не придумывает их; штатный сторож
(kanban_idle_mission_watchdog) замечает только ПОЛНЫЙ простой доски через 45 мин
и ставит одну карточку разбора. Вердикт приёмки при этом лежит мёртвым грузом:
работы по нему никто не нарезает, пока владелец не спросит «где результат».
Отсюда и наблюдаемое поведение — «молчит и продолжает только по пинку».

ЧТО ДЕЛАЕТ (каждый тик):
  1) РАЗГОН. Если на доске есть ready-карточки и нет running — один проход
     `hermes kanban dispatch` (диспетчер мог не подхватить после рестарта шлюза).
  2) ВЕРДИКТ → ДОРАБОТКА. Для каждой завершённой карточки-приёмки с вердиктом
     «доработка / revision_required / не принято» проверяет, есть ли открытая
     карточка, поставленная ПОСЛЕ этого вердикта и наследующая ему. Нет — ставит
     карточку «АВТОДОРАБОТКА: вердикт <id>» на 01-orchestrator с тремя критериями.
     Дедупликация — idempotency_key `autorework:<task_id>`, повтор невозможен.
  3) ВЕРДИКТ → ПРИНЯТО. Если вердикт «принято», а карточки сдачи итога владельцу
     после него нет — ставит «СДАТЬ ИТОГ ВЛАДЕЛЬЦУ» (артефакты, подпись, файлы в
     чат), тоже с ключом `deliver:<task_id>`.
  4) ЛИНТЕР ГРАФА. Один вызов `mission_graph_lint.py --db <доска>` за тик: если
     линтер вернул rc=1 (дефекты формы графа живой миссии), ставит карточку
     «Разбор графа миссии <id>: <дефекты>» на 01-orchestrator с ключом
     дедупликации `graphlint:<mission_id>` — не более одной открытой на миссию.
     Линтер только читает доску; правку графа делает оркестратор по карточке.
  5) ОТЧЁТ. Печатает строки только про совершённые действия; пусто — тишина,
     кроном ничего не доставляется.

ВЫЗОВ:
  python3 mission_autopilot.py             # рабочий прогон
  python3 mission_autopilot.py --dry-run   # только диагноз, без записи
  python3 mission_autopilot.py --window-hours 48
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys

OPEN = ("triage", "todo", "ready", "running", "blocked", "review", "scheduled")
VERDICT_TITLE = re.compile(r"(REVIEW|RECHECK|ПРИЁМК|QA\b)", re.IGNORECASE)
REWORK_RX = re.compile(r"(доработк|revision_required|rework|не\s+принят|отклон)", re.IGNORECASE)
ACCEPT_RX = re.compile(r"(вердикт[^.\n]{0,40}принят|принят[оа]\s+без\s+замеч|итоговый\s+вердикт[^.\n]{0,20}принят)", re.IGNORECASE)
SKIP_IF_OPEN = re.compile(r"(АВТОДОРАБОТКА|СДАТЬ ИТОГ)", re.IGNORECASE)

GRAPH_LINT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "mission_graph_lint.py")
GRAPH_LINT_RC_MISSING = 2


def _has_tasks(path: str) -> bool:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        ok = con.execute(
            "select count(*) from sqlite_master where type='table' and name='tasks'"
        ).fetchone()[0] > 0
        con.close()
        return ok
    except Exception:
        return False


def kanban_db() -> str:
    cands = []
    env = os.environ.get("HERMES_KANBAN_DB")
    if env:
        cands.append(env)
    home = os.path.expanduser("~/.hermes")
    cands.append(os.path.join(home, "profiles", "01-orchestrator", "kanban.db"))
    cands.append(os.path.join(home, "kanban.db"))
    cur = os.path.join(home, "kanban", "current")
    if os.path.exists(cur):
        t = os.path.realpath(cur)
        cands.append(os.path.join(t, "kanban.db"))
        cands.append(t)
    for c in cands:
        if c.endswith(".db") and os.path.exists(c) and _has_tasks(c):
            return c
    raise SystemExit("не найдена база доски с таблицей tasks")



def load(db: str):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("select * from tasks")]
    links = [dict(r) for r in con.execute("select * from task_links")]
    con.close()
    return rows, links


def ts(v) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def fmt(v) -> str:
    return dt.datetime.fromtimestamp(int(v)).strftime("%Y-%m-%d %H:%M") if v else "—"


def verdict_text(row: dict) -> str:
    return " ".join(
        str(row.get(k) or "") for k in ("result", "title")
    )


def classify(text: str) -> str:
    """Вердикт по явной формулировке, а не по любому упоминанию слова.

    Ловушка: в тексте «доработка не требуется» есть слово «доработка», поэтому
    грубый поиск подстроки переворачивал вердикт. Смотрим только фразу вердикта.
    """
    m_rw = re.search(r"вердикт[^.\n]{0,60}(доработк|revision_required|rework|не\s+принят|(?:отклонен[оа]?|отклонён[оа]?)(?![а-яё]))", text, re.IGNORECASE)
    m_acc = re.search(r"вердикт[^.\n]{0,60}(принят|accept|approved|одобрен)", text, re.IGNORECASE)
    if m_rw:
        return "rework"
    if m_acc:
        return "accept"
    # запасной путь — когда слова «вердикт» нет вовсе
    if re.search(r"revision_required|не\s+принят[оа]?\b", text, re.IGNORECASE):
        return "rework"
    return "none"


def has_successor(rows, links, verdict_id: str, verdict_ts: float, rx) -> bool:
    """Есть ли карточка-наследник вердикта — открытая или отработавшая.

    Две ловушки, обе наблюдались 13.12↔14.12:

    1. Вердикт «доработка» отработали карточкой правки, повторная приёмка работу
       приняла. Наследник завершён и слова «доработка» в своём результате не
       содержит — прежняя проверка его не признавала и ставила дубль поверх
       сделанного. Отсюда правило: завершённый наследник считается отработавшим,
       если он сам не является карточкой приёмки.
    2. Метка миссии в заголовках не совпадает даже внутри одной работы
       («V3-…» против «VLEO ECO V3-rework: …»), поэтому сравнение по префиксу
       заголовка давало ложные вердикты «не отработано». Надёжнее общий каталог
       работы (workspace_path) плюс ссылка родителем плюс упоминание id вердикта.
    """
    children = {l["child_id"] for l in links if l.get("parent_id") == verdict_id}
    verdict = next((r for r in rows if r["id"] == verdict_id), {})
    workspace = (verdict.get("workspace_path") or "").strip()
    for r in rows:
        if r["id"] == verdict_id:
            continue
        linked = r["id"] in children
        ts_after = ts(r.get("created_at")) >= verdict_ts - 60
        same_work = bool(workspace) and (r.get("workspace_path") or "").strip() == workspace
        mentions = verdict_id in verdict_text(r)
        if not (linked or mentions or (same_work and ts_after)):
            continue
        if r.get("status") in OPEN:
            return True
        if r.get("status") == "done":
            if not VERDICT_TITLE.search(r.get("title") or ""):
                return True
            if rx.search(verdict_text(r)):
                return True
    return False


def create_card(db: str, title: str, body: str, key: str, priority: int, dry: bool) -> dict:
    cmd = [
        "hermes", "kanban", "create", title,
        "--assignee", "01-orchestrator",
        "--priority", str(priority),
        "--body", body,
        "--created-by", "mission-autopilot",
        "--idempotency-key", key,
        "--max-runtime", "5400",
        "--no-notify",
        "--json",
    ]
    if dry:
        return {"dry_run": True, "title": title, "key": key}
    env = dict(os.environ)
    env["HERMES_KANBAN_DB"] = db
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180,
                       check=False)
    out = (p.stdout or "").strip()
    try:
        return json.loads(out)
    except Exception:
        return {"error": (p.stderr or out)[:400]}


def rework_body(v: dict) -> str:
    return "\n".join([
        f"# АВТОДОРАБОТКА: вердикт приёмки `{v['id']}`",
        "",
        f"Карточка-приёмка: «{v.get('title')}», завершена {fmt(v.get('completed_at'))}.",
        "",
        "## Вердикт (из результата карточки)",
        "",
        "> " + (str(v.get("result") or "")[:1500]).replace("\n", "\n> "),
        "",
        "## Задача",
        "Нарезать конкретные карточки правки по дефектам вердикта — каждой свой исполнитель",
        "(текст и сборка — 07-document-producer, фактура — 04-web-researcher, рисунки и оформление —",
        "08-visual-media-designer, проверки — 15-sre-qa), связать их родителем с этой карточкой",
        "и поставить финальную повторную приёмку на 09-independent-reviewer.",
        "Правки не выполнять самому: оркестратор ставит, а не производит.",
        "",
        "## Критерии приёмки (действие → наблюдаемое)",
        "1. Каждый дефект вердикта имеет адрес карточки правки; список «дефект → карточка → исполнитель»",
        "   записан в комментарий к этой карточке.",
        "2. Поставлена карточка повторной приёмки с родителем на последнюю правку; цепочка",
        "   видна командой `hermes kanban list`.",
        f"3. Ни одна карточка не пересоздана впустую: ключ дедупликации `autorework:{v['id']}` не породил дубля.",
    ]) + "\n"


def deliver_body(v: dict) -> str:
    return "\n".join([
        f"# СДАТЬ ИТОГ ВЛАДЕЛЬЦУ: приёмка `{v['id']}` — принято",
        "",
        f"Карточка-приёмка: «{v.get('title')}», завершена {fmt(v.get('completed_at'))}.",
        "",
        "## Вердикт",
        "",
        "> " + (str(v.get("result") or "")[:1200]).replace("\n", "\n> "),
        "",
        "## Задача",
        "Собрать итоговую поставку и отдать владельцу в первом же ответе: файлы — `MEDIA:<абсолютный путь>`,",
        "короткое деловое резюме без служебной лексики, что именно принято и какие проверки это подтвердили.",
        "",
        "## Критерии приёмки (действие → наблюдаемое)",
        "1. Итоговые файлы существуют по абсолютным путям и названы в ответе.",
        "2. Ответ владельцу содержит `MEDIA:` для каждого файла поставки.",
        "3. Вердикт приёмки и выполненные проверки процитированы коротко, без пересказа процесса.",
    ]) + "\n"


def run_graph_lint(db: str, dry: bool) -> list:
    """Четвёртая проверка тика: линтер формы графа живой миссии.

    Линтер (`mission_graph_lint.py`, рядом) только читает доску. rc=0 — тишина,
    rc=1 — на каждую миссию с дефектами ставится одна карточка разбора с ключом
    `graphlint:<mission_id>` (повторный тик дублей не создаёт), rc=2 — база
    недоступна и об этом сообщается строкой отчёта.
    """
    script = GRAPH_LINT_SCRIPT
    if not os.path.exists(script):
        return [f"ЛИНТЕР ГРАФА: скрипт не найден — {script}"]
    try:
        p = subprocess.run([sys.executable, script, "--db", db, "--json"],
                           capture_output=True, text=True, timeout=180, check=False)
    except Exception as exc:
        return [f"ЛИНТЕР ГРАФА: не запустился — {type(exc).__name__}: {exc}"]
    if p.returncode == 0:
        return []
    if p.returncode == GRAPH_LINT_RC_MISSING:
        return [f"ЛИНТЕР ГРАФА: база недоступна {(p.stderr or '').strip()[:200]}"]
    # rc=1 (и любой неожиданный) — разбираем отчёт: нужен список миссий с дефектами
    try:
        report = json.loads(p.stdout or "{}")
    except Exception:
        return [f"ЛИНТЕР ГРАФА: rc={p.returncode}, не разобрал отчёт "
                f"{(p.stderr or p.stdout or '').strip()[:200]}"]
    said = []
    for board in report.get("boards", []):
        for m in board.get("missions", []):
            defects = m.get("defects") or []
            if not defects:
                continue
            res = create_card(db, f"Разбор графа миссии {m['mission']}",
                              lint_body(m, board.get("db") or db),
                              f"graphlint:{m['mission']}", 9, dry)
            said.append(f"ГРАФ: миссия {m['mission']} — дефектов {len(defects)} → "
                        f"{res.get('id') or res.get('title') or res.get('error')}")
    return said


def lint_body(m: dict, db: str) -> str:
    lines = "\n".join(f"- [{d['class']}] cards: {', '.join(d['cards'])} — {d['text']}"
                      for d in m.get("defects", []))
    return "\n".join([
        f"# Разбор графа миссии `{m['mission']}`",
        "",
        f"Миссия: «{(m.get('title') or '')[:160]}», статус {m.get('status')}, база {db}.",
        "Дефекты формы графа найдены машинным линтером `mission_graph_lint.py`:",
        "",
        lines,
        "",
        "## Задача",
        "Починить ФОРМУ графа, а не текст карточек: правильная форма — цепочка",
        "«последняя волна → сборка → независимая приёмка → терминальная проверка → выдача → миссия»",
        "(обратное ребро к миссии), а не `parents=[миссия]` у рабочих карточек.",
        "Правку делает оркестратор через `hermes kanban link/unlink`; линтер только читает доску.",
        "",
        "## Критерии приёмки (действие → наблюдаемое)",
        "1. Повторный прогон `mission_graph_lint.py --db <доска> --board ...` по этой миссии даёт rc=0.",
        "2. `hermes kanban list` показывает цепочку: выдача достижима по рёбрам от приёмки.",
        "3. Ни одна карточка не пересоздана: ключ дедупликации "
        f"`graphlint:{m['mission']}` дал одну карточку.",
    ]) + "\n"


def all_board_dbs() -> list:
    """Все живые базы досок хоста: общая и профильные. Автопилот не привязан к одной миссии."""
    home = os.path.expanduser("~/.hermes")
    cands = [os.path.join(home, "kanban.db")]
    cands += sorted(glob.glob(os.path.join(home, "profiles", "*", "kanban.db")))
    cur = os.path.join(home, "kanban", "current")
    if os.path.exists(cur):
        cands.append(os.path.join(os.path.realpath(cur), "kanban.db"))
    out = []
    for c in cands:
        if os.path.exists(c) and _has_tasks(c) and c not in out:
            out.append(c)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--window-hours", type=int, default=72)
    ap.add_argument("--all-boards", action="store_true",
                    help="пройти все доски хоста, а не только активную")
    args = ap.parse_args()
    if args.all_boards:
        rc = 0
        for db in all_board_dbs():
            rc = max(rc, run_for_db(db, args))
        return rc
    return run_for_db(kanban_db(), args)


def run_for_db(db: str, args) -> int:
    rows, links = load(db)
    now = dt.datetime.now().timestamp()
    horizon = now - args.window_hours * 3600
    said = []

    # 1) разгон: ready есть, running нет
    ready = [r for r in rows if r.get("status") == "ready"]
    running = [r for r in rows if r.get("status") == "running"]
    if ready and not running:
        if args.dry_run:
            said.append(f"РАЗГОН: ready={len(ready)}, running=0 — нужен dispatch")
        else:
            p = subprocess.run(["hermes", "kanban", "dispatch"],
                               capture_output=True, text=True, timeout=300,
                               env={**os.environ, "HERMES_KANBAN_DB": db}, check=False)
            said.append(f"РАЗГОН: ready={len(ready)}, running=0 → dispatch "
                        f"exit={p.returncode} {(p.stdout or '').strip()[:160]}")

    # 2-3) вердикты
    verdicts = [
        r for r in rows
        if r.get("status") == "done"
        and VERDICT_TITLE.search(r.get("title") or "")
        and ts(r.get("completed_at")) >= horizon
    ]
    for v in sorted(verdicts, key=lambda r: ts(r.get("completed_at"))):
        text = verdict_text(v)
        done_ts = ts(v.get("completed_at"))
        kind = classify(text)
        if kind == "rework":
            if has_successor(rows, links, v["id"], done_ts, REWORK_RX):
                continue
            res = create_card(db, f"АВТОДОРАБОТКА: вердикт {v['id']} — нарезать правки",
                              rework_body(v), f"autorework:{v['id']}", 9, args.dry_run)
            said.append(f"ДОРАБОТКА: {v['id']} «{(v.get('title') or '')[:60]}» → "
                        f"{res.get('id') or res.get('title')}")
        elif kind == "accept":
            # Сдача — только последний шаг: пока на доске есть хоть одна открытая
            # работа, «принято» по промежуточной приёмке не повод отдавать итог.
            still_open = [r for r in rows if r.get("status") in OPEN and r["id"] != v["id"]]
            if still_open or has_successor(rows, links, v["id"], done_ts, ACCEPT_RX):
                continue
            res = create_card(db, f"СДАТЬ ИТОГ ВЛАДЕЛЬЦУ: приёмка {v['id']}",
                              deliver_body(v), f"deliver:{v['id']}", 9, args.dry_run)
            said.append(f"ПРИНЯТО: {v['id']} «{(v.get('title') or '')[:60]}» → сдача {res.get('id') or res.get('title')}")

    # 4) линтер формы графа живой миссии (только чтение доски)
    said.extend(run_graph_lint(db, args.dry_run))

    if said:
        print(f"[{dt.datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}] автопилот миссии:")
        for s in said:
            print("  -", s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
