"""Автоархив нестартованных карточек (ремонт по аудиту platform-audit-2026-12).

Мусор «создано-не-стартовало» — карточки, которые поставили, но диспетчер ни разу не
забрал в работу: они навсегда остаются в предстартовом статусе (`todo`/`ready`) с
нулём прогонов, копятся в очереди и раздувают метрику «создано» без «закрыто», хотя
работы в них нет. До ремонта такой мусор чистился только вручную.

Этот модуль добавляет возрастной бэкоп-стоп, минимальный и безвредный:

* трогает ТОЛЬКО карточки в предстартовых статусах (`todo`, `ready`, `triage`);
  `blocked` из выбора исключён: блокированная карточка ждёт решения человека и
  уходит с доски только по явному решению (t_e39b6baa);
* карточка считается «нестартовавшей», если у неё НЕТ ни одного `task_runs` (ни разу
  не была взята в работу) И она старше `older_than_seconds`;
* живая/в работе (`running`, `scheduled`) и терминальная (`done`/`failed`/`cancelled`)
  карточка никогда не архивируется — бэк-стоп не трогает то, что движется;
* `dry_run` ничего не меняет: только перечисляет, что ушло бы в архив.

Вызов: из CLI `hermes kanban archive-stale --older-than-hours 36 [--dry-run]`.
Предназначен для расписания (systemd timer / cron), не для горячего тика диспетчера.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Optional

from hermes_cli import kanban_db as kb

#: Статусы ДО первого прогона — здесь живёт «создано-не-стартовало».
#: `blocked` исключён: такая карточка ждёт решения человека (t_e39b6baa).
PRE_START_STATUSES = frozenset({"todo", "ready", "triage"})


def find_never_started(
    conn: sqlite3.Connection,
    *,
    older_than_seconds: int,
    now: Optional[int] = None,
) -> list[str]:
    """Карточки в предстартовом статусе без единого прогона, старше ``older_than_seconds``.

    Возвращает ``task_id`` упорядоченно (по ``created_at``, самые старые первыми).
    ``now`` — для тестов и точных замеров; по умолчанию ``int(time.time())``.
    """
    now = int(now if now is not None else time.time())
    placeholders = ",".join("?" * len(PRE_START_STATUSES))
    rows = conn.execute(
        f"SELECT id, created_at FROM tasks "
        f"WHERE status IN ({placeholders}) AND created_at IS NOT NULL "
        f"AND NOT EXISTS (SELECT 1 FROM task_runs r WHERE r.task_id = tasks.id) "
        f"AND ? - CAST(created_at AS INTEGER) > ? "
        f"ORDER BY CAST(created_at AS INTEGER) ASC",
        (*sorted(PRE_START_STATUSES), now, older_than_seconds),
    ).fetchall()
    return [row["id"] for row in rows]


def archive_never_started(
    conn: sqlite3.Connection,
    *,
    older_than_seconds: int,
    now: Optional[int] = None,
    signal_fn=None,
) -> dict:
    """Архивировать нестартованные карточки старше ``older_than_seconds``.

    Возвращает ``{"archived": [task_id, ...], "skipped": [task_id, ...]}``.
    Переиспользует существующий ``kanban_db.archive_task`` — одну точку архивации,
    а не второй (объём карточки не расширяется). ``skipped`` — карточки, которые
    выбыли из кандидатов между находкой и архивацией (гоночная защита).
    """
    ids = find_never_started(conn, older_than_seconds=older_than_seconds, now=now)
    archived: list[str] = []
    skipped: list[str] = []
    for tid in ids:
        try:
            if kb.archive_task(conn, tid, signal_fn=signal_fn):
                archived.append(tid)
            else:
                skipped.append(tid)
        except kb.ArchiveProtectedError:
            # Гонка: карточка ушла в blocked/review между находкой и архивацией —
            # центральный охранитель archive_task её не пускает; уборка не форсирует.
            skipped.append(tid)
    return {"archived": archived, "skipped": skipped}


__all__ = [
    "PRE_START_STATUSES",
    "archive_never_started",
    "find_never_started",
]
