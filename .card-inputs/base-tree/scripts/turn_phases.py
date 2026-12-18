#!/usr/bin/env python3
"""Фазовая разбивка долгих ходов: модель / инструменты / ожидание таймера.

Отчёт по итогам аудита платформы (Д5). Когда жалоба «ход шёл час», оптимизация бьёт
не туда без разбивки: ход на 3026 с из них 2121 с работы с файлами Nextcloud — это
не медленная модель. Скрипт честно разносит время хода по трём фазам:

  - инструменты      : паузы `assistant(tool_calls) -> tool`  (само исполнение инструмента);
  - ожидание модели  : паузы `tool -> assistant` и `user -> assistant` (вызов модели,
                       включая ретраи/таймауты провайдера — неудачные попытки не оставляют
                       сообщений в state.db, поэтому «модельное» время по БД завышено);
  - ожидание таймера  : часть модели, ушедшая в одну паузу, существенно длиннее нормальной
                       генерации (порог --stall_s, по умолчанию 300 с): это липкий дедлайн
                       автомата/провайдерский став, а не генерация.

Граница хода = НЕ следующий `user`/конец сессии, а ПЕРВЫЙ финальный `assistant` без
`tool_calls` (методический урок Д5 §9.1). Иначе в один «ход» попадают cron/kanban-сообщения,
дописанные в ту же сессию позже, и получается артефакт «хода 17664 с».

Только чтение (mode=ro). Ключи и .env не читаются. Запись результата — по запросу в файл.

    python3 scripts/turn_phases.py --profile 01-orchestrator --days 14 --threshold 600
    python3 scripts/turn_phases.py --all --days 14 --threshold 600 --top 10
"""
import argparse
import os
import time

HOME = os.path.expanduser("~/.hermes/profiles")


def _open_db(path):
    if not os.path.exists(path):
        raise SystemExit(f"нет state.db: {path}")
    return __import__("sqlite3").connect(f"file:{path}?mode=ro", uri=True)


def _final_assistant(role_tc):
    """Первый финальный assistant без tool_calls: (role, tool_calls)."""
    role, tool_calls = role_tc
    return role == "assistant" and not tool_calls


def iter_messages(con, since):
    try:
        rows = con.execute(
            "select session_id, role, tool_calls, timestamp from messages "
            "where timestamp >= ? order by session_id, timestamp",
            (since,),
        ).fetchall()
    except __import__("sqlite3").OperationalError:
        return []
    for r in rows:
        r = list(r)
        if r[2]:
            r[2] = "tool_calls"
        else:
            r[2] = ""
        yield r


def build_turns(con, since):
    """Нарезка на ходы: user -> первый финальный assistant (без tool_calls)."""
    turns = []
    cur = None  # [start_ts, seq]
    for sess, role, tc, ts in iter_messages(con, since):
        if role == "user":
            if cur is not None:
                turns.append(cur)
            cur = [ts, [(sess, "user", None, ts)]]
            continue
        if cur is None:
            continue
        cur[1].append((sess, role, tc, ts))
        if _final_assistant((role, tc)):
            turns.append(cur)
            cur = None
    if cur is not None:  # незакрытый ход — измерять до последнего сообщения
        turns.append(cur)
    return turns


def gap_seconds(prev, item):
    return max(0.0, item[3] - prev[3])


def phase_breakdown(seq, stall_s):
    """Фазы одного хода: (model, tools, timer) в секундах."""
    model = tools = 0.0
    prev = seq[0]
    for item in seq[1:]:
        if item[1] == "tool":
            tools += gap_seconds(prev, item)
        elif item[1] == "assistant":
            model += gap_seconds(prev, item)
        prev = item
    # Ожидание таймера = самая длинная «модельная» пауза в ходе сверх порога генерации.
    timer = 0.0
    if stall_s > 0 and model > 0:
        # наибольшая одиночная тишина (user->assistant или tool->assistant)
        longest = 0.0
        prev = seq[0]
        for item in seq[1:]:
            role = item[1]
            if role == "assistant":
                longest = max(longest, gap_seconds(prev, item))
            prev = item
        if longest > stall_s:
            timer = longest
    timer = min(timer, model)
    return model, tools, timer


def fmt_sec(s):
    return f"{round(s)} с"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--profile", default="01-orchestrator")
    ap.add_argument("--all", action="store_true",
                    help="сканировать все профили ~/.hermes/profiles/*/state.db")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--threshold", type=int, default=600,
                    help="ход считается долгим, если полная длительность >= N секунд")
    ap.add_argument("--stall_s", type=int, default=300,
                    help="модельная пауза длиннее N секунд приписывается ожиданию таймера")
    ap.add_argument("--top", type=int, default=10,
                    help="сколько долгих ходов показывать поимённо")
    ap.add_argument("--out", default="",
                    help="файл для записи markdown-отчёта (иначе печать в stdout)")
    a = ap.parse_args()

    since = time.time() - a.days * 86400
    dbs = set()
    if a.all:
        for name in sorted(os.listdir(HOME)):
            p = os.path.join(HOME, name, "state.db")
            if os.path.exists(p):
                dbs.add(p)
    else:
        dbs.add(os.path.join(HOME, a.profile, "state.db"))
        if not os.path.exists(next(iter(dbs))):
            dbs = {os.path.join(os.path.expanduser("~/.hermes"), "state.db")}

    long_rows = []
    for db in sorted(dbs):
        con = _open_db(db)
        for start, seq in build_turns(con, since):
            total = seq[-1][3] - start
            if total < a.threshold:
                continue
            model, tools, timer = phase_breakdown(seq, a.stall_s)
            long_rows.append((total, model, tools, timer, seq))
        con.close()

    long_rows.sort(reverse=True, key=lambda r: r[0])

    lines = []
    lines.append("# Отчёт о долгих ходах: фазовая разбивка\n")
    lines.append("Способ счёта: ход = `user` -> первый финальный `assistant` без tool_calls "
                "(Д5 §9.1).")
    lines.append(f"Окно: {a.days} суток · порог долгого хода: {fmt_sec(a.threshold)} · порог «таймера»: {fmt_sec(a.stall_s)} · ходов долгих: {len(long_rows)}\n")
    if long_rows:
        tv = sum(r[1] for r in long_rows)   # модель всего (вкл. таймер)
        tt = sum(r[2] for r in long_rows)   # инструменты
        ttm = sum(r[3] for r in long_rows)  # таймер (часть модели)
        tm = tv - ttm                        # чистая генерация
        tot = tm + tt + ttm
        def shr(v):
            return f"{100.0 * v / tot:.1f} %" if tot else "0 %"
        lines.append(f"## Сводка по долгим ходам (n={len(long_rows)}, суммарно {fmt_sec(tot)})")
        lines.append("")
        lines.append("| Фаза | Секунд | Доля |")
        lines.append("|---|---|---|")
        lines.append(f"| Ожидание модели (чистая генерация) | {fmt_sec(tm)} | {shr(tm)} |")
        lines.append(f"| Исполнение инструментов | {fmt_sec(tt)} | {shr(tt)} |")
        lines.append(f"| Ожидание таймера (завис./провайдер/дедлайн) | {fmt_sec(ttm)} | {shr(ttm)} |")
        lines.append("")
        lines.append(f"## Долгие ходы поимённо (top {a.top}, total / модель / инструменты / таймер)"
                     )
        lines.append("")
        lines.append("| total | модель | инструменты | таймер | доминанта | ход |")
        lines.append("|---|---|---|---|---|---|")
        for total, model, tools, timer, seq in long_rows[:a.top]:
            clean_model = model - timer
            dom = "таймер"
            if tools >= clean_model and tools >= timer:
                dom = "инструменты"
            elif clean_model >= tools and clean_model >= timer:
                dom = "модель"
            label = seq[0][0] if len(seq) == 2 else f"{seq[0][0]}…"
            lines.append(f"| {fmt_sec(total)} | {fmt_sec(model)} | {fmt_sec(tools)} | {fmt_sec(timer)} | {dom} | {label} |")
        lines.append("")
    lines.append("")
    text = "\n".join(lines)
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
        print("отчёт записан:", a.out)
    else:
        print(text)


if __name__ == "__main__":
    main()
