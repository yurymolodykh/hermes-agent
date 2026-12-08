#!/usr/bin/env python3
"""Отчёт по дублям подписок kanban — t_f3475ae2.

Считает карточки с несколькими подписками на одну карточку и применяет правило
«главной» строки. ПРАВИЛО (принято в этой карточке): главная (primary) — самая
ранняя по (created_at, rowid) подписка карточки — это беседа-создатель, в которой
карточка была создана. Остальные строки на той же карточке — дубли «чужой беседы»,
накопленные исторически. Строки НЕ удаляются (чистка — отдельная карточка).

Применяемо и к изолированной доске (для демонстрации и регрессии), и к живой базе
(исполнитель, имеющий доступ к kanban.db, подставляет свой коннект).
"""
import sqlite3
import sys
import time


def build_report(conn: sqlite3.Connection) -> dict:
    """Возвращает словарь: primary-подписка на каждую карточку + списки дублей."""
    rows = conn.execute(
        """
        SELECT task_id, id AS rowid, platform, chat_id, COALESCE(thread_id,'') AS thread,
               chat_type, delivery_mode, created_at
          FROM kanban_notify_subs
         ORDER BY task_id, created_at, id
        """
    ).fetchall()
    by_task: dict[str, list] = {}
    for r in rows:
        by_task.setdefault(r["task_id"], []).append(dict(r))
    cards = [
        {"task_id": tid, "subs": subs, "primary": subs[0], "duplicates": subs[1:]}
        for tid, subs in by_task.items() if len(subs) > 1
    ]
    return {
        "total_subs": len(rows),
        "cards_with_multi_sub": len(cards),
        "cards": cards,
    }


def _fmt(s: dict) -> str:
    return (f"{s['platform']}:{s['chat_id']}"
            + (f"/{s['thread']}" if s["thread"] else "")
            + f" [mode={s['delivery_mode']}, created_at={s['created_at']}]")


def render(report: dict) -> str:
    lines = [
        f"Всего подписок: {report['total_subs']}",
        f"Карточек с НЕСКОЛЬКИМИ подписками: {report['cards_with_multi_sub']}",
        "",
        "Правило главной: самая ранняя (created_at) подписка карточки — беседа-создатель.",
        "Прочие на той же карточке — дубли чужой беседы (не удаляются этим прогоном).",
        "",
    ]
    for c in report["cards"]:
        lines.append(f"  {c['task_id']}:")
        lines.append(f"    PRIMARY (создатель): {_fmt(c['primary'])}")
        for d in c["duplicates"]:
            lines.append(f"    ДУБЛЬ (чужая беседа): {_fmt(d)}")
    return "\n".join(lines)


def demo() -> None:
    """Демонстрация на изолированной (посевной) доске — воспроизводит измеренный
    сценарий: карточка создана в A (21:38), позднее добавлена подписка на B (23:09).
    Использует сырой sqlite (минимальная схема) — сам отчёт дружит только с таблицей
    kanban_notify_subs; реальный доступ к живой базе у исполнителя с правами."""
    import os, tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        conn = sqlite3.connect(str(Path(td) / "kb.sqlite"))
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT);
            CREATE TABLE kanban_notify_subs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT, platform TEXT, chat_id TEXT, thread_id TEXT,
                chat_type TEXT, delivery_mode TEXT, created_at INTEGER,
                UNIQUE(task_id, platform, chat_id, thread_id)
            );
        """)
        t0 = int(time.time()) - 90 * 60  # 21:38
        t1 = t0 + 91 * 60                # 23:09
        conn.execute("INSERT INTO tasks(id, title) VALUES ('t_demo_dup','дубль-сценарий')")
        # главная подписка — создатель A (21:38)
        conn.execute(
            "INSERT INTO kanban_notify_subs(task_id,platform,chat_id,thread_id,chat_type,delivery_mode,created_at) "
            "VALUES('t_demo_dup','telegram','A','','dm','notify+wake',?)", (t0,))
        # исторический дубль — чужая беседа B (23:09)
        conn.execute(
            "INSERT INTO kanban_notify_subs(task_id,platform,chat_id,thread_id,chat_type,delivery_mode,created_at) "
            "VALUES('t_demo_dup','telegram','B','','dm','notify+wake',?)", (t1,))
        conn.commit()
        report = build_report(conn)
        print(render(report))
        # идемпотентность: повторная подписка на тот же (карточка+чат) не плодит дубль
        before = len(conn.execute("SELECT id FROM kanban_notify_subs WHERE task_id='t_demo_dup'").fetchall())
        conn.execute(
            "INSERT OR IGNORE INTO kanban_notify_subs(task_id,platform,chat_id,thread_id,chat_type,delivery_mode,created_at) "
            "VALUES('t_demo_dup','telegram','B','','dm','notify+wake',?)", (t1,))
        conn.commit()
        after = len(conn.execute("SELECT id FROM kanban_notify_subs WHERE task_id='t_demo_dup'").fetchall())
        assert before == after == 2, f"идемпотентность нарушена: {before} -> {after}"
        print(f"\nИдемпотентность (повторная подписка на тот же chat B): {before} -> {after} (не выросла)")
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        conn = sqlite3.connect(sys.argv[1])
        conn.row_factory = sqlite3.Row
        print(render(build_report(conn)))
    else:
        demo()
