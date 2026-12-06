<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `3297` (pid 426455), шаг: `46`, начат: 2026-12-05 22:57:26
- последний завершённый шаг: 2026-12-05 22:57:26 — `(ещё не было вызовов инструментов)`
- продолжение с: `шаг 46 прогона 3283`
- дерево: 2 изменённых/новых путей (незакоммичено)
- обновлено: 2026-12-05 22:57:26 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

# PROGRESS — t_b46dc031: проверки сценариев оставляли живых считающих детей (11 осиротевших)

## Статус: РЕАЛИЗОВАНО и проверено на живой голове.

## Что сделано (diff в `tests/agent/test_managed_worker_priority.py`)
Двухслойная защита «порождение + уборка» в проверке сценария вежливого класса:
1. Групповая уборка (`_kill_process_group` = `os.killpg(pgid, SIGKILL)`, pgid захвачен ДО
   смерти родителя) — переживает аварийный SIGKILL родителя, когда его `finally` не бежит.
   Дети НЕ делают `setsid`, остаются в группе родителя. Существующий worker-тест переведён
   с голого `process.kill()` на групповой kill.
2. Самоограничивающий счётчик: каждый ребёнок в счётном цикле с wall-clock дедлайном ~15 с,
   в `finally` — `os._exit(0)`.
3. Регресс-проверка `test_forced_parent_kill_leaves_no_counting_children` (fork×4 счётчиков
   под уникальной меткой, принудительный kill родителя, `killpg`, требование `_pgrep == []`).

## Доказательства (живой хост, 8 ядер)
- `scripts/run_tests.sh tests/agent/test_managed_worker_priority.py` → **11 passed, 0 failed** (17.8s).
- Вручную: новый тест + переработанный worker-тест → 2 passed.
- ruff → All checks passed.
- Живой замер: BASELINE_LOAD1 5.50 → пик при живых счётчиках 7.14 → после killpg+18s 6.64;
  `pgrep -f <метка>` → 0 реальных считающих (только self-match обёртки); хост после — 0
  считающих процессов `for i in range(200000)`.
- `test_run_tests_parallel.py` (4 forkserver-теста) падают в песочнице отдельно:
  `PermissionError` AF_UNIX bind в multiprocessing.forkserver — НЕ от моей правки (файл не
  тронут, diff только в test_managed_worker_priority.py), это не считающие дети и не регрессия.

## Артефакты
- Отчёт: `probes/REPORT-t_b46dc031.md`
- Зонды: `probes/verify_no_orphans.py`, `probes/measure_load.py`
- Diff кода: `tests/agent/test_managed_worker_priority.py` (+`_pgrep_cmdline`,
  `_kill_process_group`, `test_forced_parent_kill_leaves_no_counting_children`,
  групповой kill в worker-тесте)

## Следующий шаг
- kanban_complete: сценарий зелёный (11 passed), принудительное снятие родителя не оставляет
  считающих детей (pgrep по метке → 0 реальных), счётчик самоограничен (15 с), хост без
  остатков. Транзиентность замерена живым замером.
- NB: PROGRESS.md ранее содержал устаревший контент от другой задачи (t_0d959274) — заменён
  на актуальный для t_b46dc031.
