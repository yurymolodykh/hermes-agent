# PROGRESS — t_12ee52a9 (ключевой пул не освобождается после таймаута)

## Состояние: код + тесты готовы; идёт сверка широкого набора с базой

* Ветка: `wt/t_12ee52a9`, worktree `/home/hermes/.hermes/hermes-agent/.worktrees/t_12ee52a9`
* База для code-health и red-proof: `9431f2e44879fd0ce1b490991473b3619361f836`
* Интерпретатор: `/home/hermes/.hermes/hermes-agent/.venv/bin/python` (PYTHONPATH=$PWD)

## Причина

`release_for_pid` — только atexit; `release_for_task` — только на нормальном терминальном
переходе. Пути `timed_out`/`crashed`/`stale`/`gave_up` закрывают прогон ИЗ ПРОЦЕССА
ДИСПЕТЧЕРА, поэтому воркер свой atexit не выполняет. Мёртвая бронь держала слот до TTL
(`max_runtime + 30 мин`), гейт `_keypool_has_free_slot` считал её занятой →
`skipped_keypool_capped` на всю готовую очередь.

## Что сделано

* `agent/kanban_key_pool.py`
  * `_drop_task_slots(task_id, only_stale=...)` — один скан под `_state_lock` для обоих
    вызывающих; `release_for_task` делегирует в него (`only_stale=False`).
  * `release_dead_task_slots(task_id)` — снимает ТОЛЬКО доказуемо мёртвые слоты
    (`_reservation_is_stale`); живой воркер сохраняет ключ.
  * `_pid_alive` — зомби (`State: Z` в `/proc/<pid>/status`) считается мёртвым:
    `psutil.pid_exists` держит зомби живым до `waitpid`, а это и была задержка в тик.
* `hermes_cli/kanban_db_keypool.py` (новый, 131 стр.) — гейт занятости / освобождение / sweep.
* `hermes_cli/kanban_db_dispatch.py` (3103 → 3089 стр., ратчет FILE_LINES соблюдён)
  * `DispatchResult.keypool_reaped` — что снял sweep этого тика (без секретов).
  * `enforce_max_runtime`, `detect_stale_running`, `detect_crashed_workers` снимают бронь
    в том же переходе, что закончил прогон.
  * `_run_reclaim_phase` — тиковый `sweep()` как страховка, ДО гейта спавна.
  * `describe_suppression` называет `keypool_capped` (иначе удержание выглядит как «stuck»).
  * `_keypool_has_free_slot` считает занятость по СЛОТАМ и не считает stale-слоты.
* `hermes_cli/kanban_ops.py` — `keypool_reaped` в `dispatch --json`.

## Тесты

* `tests/hermes_cli/test_kanban_keypool_release.py` — 15 тестов (новые).
* `tests/hermes_cli/test_kanban_keypool_red_proof.py` — 3 теста только на существующих API;
  на базе `3 failed`, на ветке `3 passed` (прогон в `/…/scratch/base-tree`).
* Регресс `tests/agent/test_kanban_key_pool.py` + `test_kanban_keypool_integration.py`
  → 130 passed; вместе с новыми → 148 passed.

## ГРАБЛИ (не повторять)

`kanban_home()` намеренно якорится на КОРЕНЬ (`~/.hermes`); `HERMES_HOME` игнорируется.
Проба/тест с одним `HERMES_HOME` открывает ЖИВУЮ доску и живой `kanban-keypool.state.json`.
Нужно пинить `HERMES_KANBAN_HOME` (+ `HERMES_KANBAN_KEYPOOL`, `HERMES_KANBAN_KEYPOOL_STATE`)
и убирать `HERMES_DELEGATED_CHILD_CONTEXT` (иначе `_assert_not_delegated_child_mutation`).
В тестах это уже сделано в autouse-фикстуре `_clean_env`.
Моя первая проба так создала на живой доске карточку `t_824e5872` и `boards/default/board.json`
— удалены; 6 живых воркеров не пострадали (heartbeat не прерывался).

## Осталось

1. Сверить широкий `tests/hermes_cli -k "kanban and not keypool"` с базой (набор падений).
2. `python -m scripts.code_health --base 9431f2e...` (прошлый прогон убит по 600 с).
3. Живая проба `hermes kanban dispatch --dry-run --json` + `keypool status`.
4. Отчёт `REPORT-keypool-release.md`, коммит.
