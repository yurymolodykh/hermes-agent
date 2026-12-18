#!/usr/bin/env python3
"""
mission_graph_lint.py — машинный линтер ФОРМЫ ГРАФА живой миссии на доске.

ЗАЧЕМ. 16.12.2026 в миссии `t_500775a4` (аудит платформы Hermes) приёмка,
терминальная проверка и выдача были поставлены с `parents=[живая миссия]` вместо
цепочки «сборка → независимая приёмка → выдача». Граф чинили руками через 20
минут после постановки (события linked/unlinked 10:54–10:58). Ошибка не
диагностируется ничем, кроме внимательного взгляда: карточки открыты, доска
«живая», а работа стоит — дочерние карточки ждут родителя-миссию, которая не
завершится никогда.

ЧТО ДЕЛАЕТ (только читает доску, ничего не правит):
  (а) живая миссия — родитель рабочей карточки: `parent_id` = миссия у карточки,
      кроме закрытых. Правильная форма — ОБРАТНОЕ ребро: последняя волна → миссия.
  (б) нет цепочки «сборка → независимая приёмка → выдача»: этапы опознаются по
      заголовкам (сборк/собрать, приёмк/независим, выдач/доставк); выдача не
      является (косвенно, транзитивно) ребёнком приёмки — дефект.
      Логика опознания этапов переиспользована из
      `shared-skills/operations/rgz-giant-tasks/scripts/order_graph_check.py`
      (режим `graph-shape`): оттуда берутся GRAPH_STAGES и функции
      `_stage_node_ids` / `_edge_pairs`, которым передаётся живой дескриптор
      `{"graph": {"nodes": [...], "edges": [...]}}`. Отличие одно и оно намеренное:
      `graph-shape` требует ПРЯМОГО ребра «приёмка → выдача», а на живой доске
      между ними законно стоит терминальная проверка соответствия, поэтому
      замыкание считается транзитивным (определение дефекта (б) в постановке —
      именно «косвенно»).
  (в) ребёнок в `dependency_wait` с родителем-миссией дольше порога.

ВЫВОД: по строке на дефект, с id карточек. Итоговая строка — вердикт.
КОД ВЫХОДА: 0 — чисто, 1 — есть дефекты, 2 — база недоступна/нечитаема.

ВЫЗОВ:
  python3 mission_graph_lint.py --all-boards          # все живые базы досок хоста
  python3 mission_graph_lint.py --board default       # одна доска по слагу
  python3 mission_graph_lint.py --db /path/kanban.db  # конкретная база (для тестов)
  python3 mission_graph_lint.py --all-boards --stale-min 45 --json
"""
from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import os
import re
import sqlite3
import sys
import time

MISSION_PREFIXES = ("Миссия:", "РГЗ:")
CLOSED = ("done", "archived")
OPEN = ("triage", "todo", "ready", "running", "blocked", "review",
        "scheduled", "changes_requested")
COMPONENT_CAP = 800

ORDER_GRAPH_CHECK = ("/home/hermes/.hermes/shared-skills/operations/rgz-giant-tasks/"
                     "scripts/order_graph_check.py")

# Резерв, если общий скрипт недоступен (другая машина, срезанные права).
_FALLBACK_STAGES = [
    dict(id="сборка", kinds=["сборка", "сборк", "build", "assembly"]),
    dict(id="независимая приёмка",
         kinds=["приёмка", "приемка", "независимая приёмка", "acceptance", "приёмк", "приемк"]),
    dict(id="выдача", kinds=["выдача", "выдач", "delivery", "доставка"]),
]
_STAGE_RX = {
    "сборка": re.compile(r"(сборк|собрать|build|assembly)", re.IGNORECASE),
    "независимая приёмка": re.compile(r"(приёмк|приемк|независим|acceptance)", re.IGNORECASE),
    "выдача": re.compile(r"(выдач|доставк|delivery)", re.IGNORECASE),
}


def _load_order_graph_check():
    """Модуль общего гейта формы; None, если его нет или он не читается."""
    try:
        spec = importlib.util.spec_from_file_location("order_graph_check", ORDER_GRAPH_CHECK)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not hasattr(mod, "_stage_node_ids") or not hasattr(mod, "_edge_pairs"):
            return None
        return mod
    except Exception:
        return None


_OGC = _load_order_graph_check()
GRAPH_STAGES = list(getattr(_OGC, "GRAPH_STAGES", _FALLBACK_STAGES))


# ── чтение доски ───────────────────────────────────────────────────────────────

def open_db(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def read_board(db: str):
    """(tasks, links, latest dependency_wait по задаче). Только чтение."""
    con = open_db(db)
    try:
        rows = [dict(r) for r in con.execute(
            "select id, title, status, assignee, block_kind, created_at, started_at,"
            " completed_at, idempotency_key from tasks")]
        links = [(r["parent_id"], r["child_id"]) for r in con.execute(
            "select parent_id, child_id from task_links")]
        dep = {}
        try:
            for r in con.execute(
                    "select task_id, max(created_at) as ts from task_events"
                    " where kind='dependency_wait' group by task_id"):
                dep[r["task_id"]] = r["ts"]
        except sqlite3.DatabaseError:
            dep = {}
    finally:
        con.close()
    return rows, links, dep


def is_mission(row: dict) -> bool:
    title = (row.get("title") or "").strip()
    return title.startswith(MISSION_PREFIXES) and row.get("status") not in CLOSED


def is_closed(row: dict) -> bool:
    return (row.get("status") or "") in CLOSED


# ── построение дескриптора ─────────────────────────────────────────────────────

def component(mid: str, links, cap: int = COMPONENT_CAP):
    """Узлы, связные с миссией по рёбрам в обе стороны (форма миссии может быть
    и «последняя волна → миссия», и ошибочная «миссия → волна»)."""
    adj = {}
    for p, c in links:
        adj.setdefault(p, set()).add(c)
        adj.setdefault(c, set()).add(p)
    seen, queue = {mid}, [mid]
    while queue:
        n = queue.pop()
        for m in adj.get(n, ()):
            if m not in seen and len(seen) < cap:
                seen.add(m)
                queue.append(m)
    return seen


def descriptor(nodes: set, rows_by_id: dict, links):
    return {
        "graph": {
            "nodes": [{"id": i, "kind": "", "title": rows_by_id[i].get("title") or ""}
                      for i in sorted(nodes) if i in rows_by_id],
            "edges": [{"parent": p, "child": c} for p, c in links
                      if p in nodes and c in nodes],
        }
    }


def stage_ids(graph: dict, mission_id: str) -> dict:
    """id этапов по заголовкам. Использует функции общего гейта, если он загружен.

    Принимает и дескриптор целиком (``{"graph": ...}``), и его внутренний граф —
    `order_graph_check._stage_node_ids` ждёт второе.
    """
    graph = graph.get("graph", graph)
    out = {}
    for st in GRAPH_STAGES:
        if _OGC is not None:
            try:
                ids = _OGC._stage_node_ids(graph, st)
            except Exception:
                ids = []
        else:
            rx = _STAGE_RX.get(st["id"])
            ids = [n["id"] for n in graph.get("nodes", [])
                   if rx and rx.search(n.get("title") or "")]
        out[st["id"]] = [i for i in ids if i != mission_id]
    return out


def descendants(start: str, graph: dict) -> set:
    graph = graph.get("graph", graph)
    pairs = (_OGC._edge_pairs(graph) if _OGC is not None
             else [(e["parent"], e["child"]) for e in graph.get("edges", [])])
    down = {}
    for p, c in pairs:
        down.setdefault(p, set()).add(c)
    seen, queue = {start}, [start]
    while queue:
        n = queue.pop()
        for m in down.get(n, ()):
            if m not in seen:
                seen.add(m)
                queue.append(m)
    return seen


# ── проверки ───────────────────────────────────────────────────────────────────

def lint_mission(m: dict, rows_by_id: dict, links, dep_ts: dict, stale_min: float):
    """Список дефектов миссии: (класс, id карточек, текст)."""
    mid = m["id"]
    defects = []
    nodes = component(mid, links)
    graph = descriptor(nodes, rows_by_id, links)
    short = lambda i: f"{i}«{(rows_by_id.get(i, {}).get('title') or '?')[:60]}»"

    # (а) живая миссия — родитель рабочей карточки
    children = [c for p, c in links if p == mid]
    for cid in children:
        child = rows_by_id.get(cid)
        if child is None or is_closed(child):
            continue
        defects.append(("a", [mid, cid],
                        f"живая миссия {mid} — родитель рабочей карточки {short(cid)}: "
                        f"правильная форма — обратное ребро «последняя волна → миссия»"))

    # (б) цепочка сборка → независимая приёмка → выдача
    st = stage_ids(graph, mid)
    build, acc, dlv = st.get("сборка", []), st.get("независимая приёмка", []), st.get("выдача", [])
    if dlv:
        if not acc:
            defects.append(("b", [mid] + dlv,
                            f"нет цепочки сборка→приёмка→выдача: у миссии {mid} выдача "
                            f"{'/'.join(dlv)} есть, а независимая приёмка по заголовкам не опознана"))
        else:
            reach = set()
            for a in acc:
                reach |= descendants(a, graph)
            if not (reach & set(dlv)):
                defects.append(("b", [mid] + acc + dlv,
                                f"нет цепочки: выдача {'/'.join(dlv)} не является (косвенно) "
                                f"ребёнком приёмки {'/'.join(acc)} у миссии {mid}"))
        if not build:
            defects.append(("b", [mid],
                            f"нет цепочки сборка→приёмка→выдача: у миссии {mid} этап «сборка» "
                            f"по заголовкам не опознан"))

    # (в) ребёнок в dependency_wait с родителем-миссией дольше порога
    now = time.time()
    for cid in children:
        child = rows_by_id.get(cid)
        if child is None or is_closed(child):
            continue
        since = dep_ts.get(cid)
        waiting = since is not None or (child.get("block_kind") == "dependency")
        if not waiting:
            continue
        if since is None:
            since = child.get("started_at") or child.get("created_at") or now
        minutes = (now - float(since)) / 60.0
        if minutes > stale_min:
            defects.append(("c", [mid, cid],
                            f"ребёнок {short(cid)} в dependency_wait с родителем-миссией {mid} "
                            f"{minutes:.0f} мин (порог {stale_min:.0f} мин)"))
    return defects, len(nodes)


# ── базы досок ─────────────────────────────────────────────────────────────────

def _has_tasks(path: str) -> bool:
    try:
        con = open_db(path)
        try:
            return con.execute(
                "select count(*) from sqlite_master where type='table' and name='tasks'"
            ).fetchone()[0] > 0
        finally:
            con.close()
    except Exception:
        return False


def all_board_dbs():
    home = os.path.expanduser("~/.hermes")
    cands = [os.path.join(home, "kanban.db")]
    cands += sorted(glob.glob(os.path.join(home, "profiles", "*", "kanban.db")))
    cands += sorted(glob.glob(os.path.join(home, "kanban", "boards", "*", "kanban.db")))
    cur = os.path.join(home, "kanban", "current")
    if os.path.exists(cur):
        cands.append(os.path.join(os.path.realpath(cur), "kanban.db"))
    out = []
    for c in cands:
        if os.path.exists(c) and c not in out and _has_tasks(c):
            out.append(c)
    return out


def board_db(slug: str):
    env = os.environ.get("HERMES_KANBAN_DB")
    home = os.path.expanduser("~/.hermes")
    cands = []
    if env:
        cands.append(env)
    cands.append(os.path.join(home, "kanban", "boards", slug, "kanban.db"))
    cands.append(os.path.join(home, "profiles", slug, "kanban.db"))
    if slug == "default":
        cands.append(os.path.join(home, "kanban.db"))
    for c in cands:
        if os.path.exists(c) and _has_tasks(c):
            return c
    return None


# ── прогон ─────────────────────────────────────────────────────────────────────

def lint_board(db: str, stale_min: float):
    rows, links, dep_ts = read_board(db)
    rows_by_id = {r["id"]: r for r in rows}
    missions = [r for r in rows if is_mission(r)]
    result = []
    for m in sorted(missions, key=lambda r: (r.get("created_at") or 0)):
        defects, size = lint_mission(m, rows_by_id, links, dep_ts, stale_min)
        result.append({"mission": m["id"], "title": m.get("title") or "",
                       "status": m.get("status"), "component": size,
                       "defects": [{"class": k, "cards": ids, "text": t} for k, ids, t in defects]})
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Линтер формы графа живых миссий (read-only)")
    ap.add_argument("--all-boards", action="store_true", help="все живые базы досок хоста")
    ap.add_argument("--board", help="слаг доски")
    ap.add_argument("--db", help="путь к конкретной базе доски (для тестов и автопилота)")
    ap.add_argument("--stale-min", type=float, default=45.0,
                    help="порог ожидания в dependency_wait, минуты (по умолчанию 45)")
    ap.add_argument("--json", action="store_true", help="машиночитаемый вывод")
    args = ap.parse_args(argv)

    if args.db:
        dbs = [args.db]
    elif args.board:
        d = board_db(args.board)
        if not d:
            print(f"БАЗА НЕДОСТУПНА: доска {args.board!r} не найдена", file=sys.stderr)
            return 2
        dbs = [d]
    elif args.all_boards:
        dbs = all_board_dbs()
        if not dbs:
            print("БАЗА НЕДОСТУПНА: ни одной живой базы доски с таблицей tasks", file=sys.stderr)
            return 2
    else:
        ap.print_help()
        return 2

    boards, defects_total, missions_total, bad = [], 0, 0, []
    for db in dbs:
        try:
            res = lint_board(db, args.stale_min)
        except (sqlite3.DatabaseError, OSError) as exc:
            bad.append(f"{db}: {type(exc).__name__}: {exc}")
            continue
        boards.append({"db": db, "missions": res})
        for m in res:
            missions_total += 1
            defects_total += len(m["defects"])

    if args.json:
        print(json.dumps({"boards": boards, "defects": defects_total,
                          "missions": missions_total, "errors": bad},
                         ensure_ascii=False, indent=2))
    else:
        for b in boards:
            if not b["missions"]:
                continue
            print(f"== доска {b['db']}")
            for m in b["missions"]:
                if not m["defects"]:
                    print(f"  [ok] миссия {m['mission']} «{m['title'][:60]}» — граф чист "
                          f"(узлов в компоненте: {m['component']})")
                    continue
                for d in m["defects"]:
                    cards = " ".join(d["cards"])
                    print(f"  [{d['class']}] mission={m['mission']} cards={cards} — {d['text']}")
        verdict = ("ГРАФ МИССИЙ ЧИСТ" if defects_total == 0
                   else f"ДЕФЕКТОВ ГРАФА: {defects_total}")
        extra = f" (недоступно баз: {len(bad)})" if bad else ""
        print(f"ВЕРДИКТ: {verdict}; живых миссий проверено: {missions_total}{extra}")
        for b in bad:
            print(f"  [err] {b}", file=sys.stderr)

    if bad and not boards:
        return 2
    return 1 if defects_total else 0


if __name__ == "__main__":
    sys.exit(main())
