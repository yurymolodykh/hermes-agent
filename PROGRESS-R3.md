# PROGRESS — t_9be97024 (приёмка ветки чекпойнт-замков, R3)

## Состояние: ЗАВЕРШЕНО

Вердикт: **approved_with_limitations**. Файл: `VERDICT-R3.md` в этом workspace
(`/home/hermes/.hermes/hermes-agent/.worktrees/t_9be97024/VERDICT-R3.md`), 227 строк, ~19.9 КБ.

## Что доказано (своими прогонами, не по handoff)

1. R2 §1 чек-лист: 5 стадий отказа → 1 notice с именем стадии; штатные skip молчат;
   preflight не затирает retry-запись. Локаторы: `checkpoint_manager.py:1630,1640,1662,1690,1701`,
   `checkpoint_locks.py:411-418, 464-486`, `_unstage_excluded:296`, `_drop_oversize_from_index:1785`.
2. Сверка со снимком: sha256 манифеста 5/5 OK; расхождения — только дельта второго круга +
   переработка LockHygiene/build_manager. `hermes_cli/checkpoints.py` идентичен снимку (0 строк).
3. Тесты: `test_checkpoint_index_locks.py` 26 passed rc=0; широкий набор 6 файлов
   181 passed / 2 skipped rc=0; «два пре-существующих падения» R2 на моём окружении проходят
   и на базе, и на ветке (2 passed / 2 passed) — не регресс.
4. ruff (конфиг репо) rc=0; py_compile OK; `code_health --base beeb962353` → 0 blocking, 0 advisory.
5. Живые свойства: SIGKILL→следующий чекпойнт создан, замок снят; живой держатель
   (`pid 2608567`) не снят; флот `--all-profiles` → removable=0 kept=0, журналы не изменились;
   `--clean` → по 1 строке журнала на профиль.
6. Границы: ровно 6 файлов, +1309/−58, конфигов/ретенции нет, `_prune` побайтово совпадает.

## Найденные дефекты (P3, неблокирующие)

- P3-1: сужение `except` (`checkpoint_locks.py:156,161,375`) + импорт notice над `try` (:342) +
  `_sweep_index_locks_once()` до `try` в `ensure_checkpoint` (`checkpoint_manager.py:1086`) →
  контракт «never raises» условен. Доказано `probe_escape.py` (RuntimeError вылетает) и
  `probe_notice_guard.py` (ImportError вылетает). Недосягаемо на 5 проверенных состояниях ФС;
  оба вызывающих места под `contextlib.suppress(Exception)` (`agent/tool_executor.py:1035`).
- P3-2: `tools/checkpoint_manager.py:68` — неиспользуемый `index_lock_contention` (F401 вне select).

## Артефакты

Скрэтч: `/home/hermes/.hermes/profiles/09-independent-reviewer/cache/scratch/t9be97024/`
(`probe.py`, `probe.json`, `probe_escape.py`, `probe_notice_guard.py`, `probe_edges.py`,
`probe_env.py`, `probe_card.py`, `probe_build_manager.py`, `compare_moved.py`, `snapdiff_*.diff`).
Чистый worktree ветки для code_health: `/var/tmp/wt-review`. База: `/var/tmp/revbase`,
ветка распакована: `/var/tmp/revbranch2`. Логи: `/var/tmp/t9_r3_idx.log`, `/var/tmp/t9_r3_wide.log`.

## Осталось (вне полномочий карточки)

merge `wt/t_61269209` в общую ветку + рестарт шлюзов — оркестратор.
Визуальный рендер уведомления в живом клиенте — `manual_review`.
