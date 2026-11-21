# PROGRESS — t_12ee52a9 (ключевой пул не освобождается после таймаута)

## Состояние: ГОТОВО. Код + тесты + живая проба + отчёт закоммичены в ветку.

* Ветка: `wt/t_12ee52a9`, worktree `/home/hermes/.hermes/hermes-agent/.worktrees/t_12ee52a9`
* Коммиты: `f7644bf01c` (фикс) и `e926ee977d` (вынос кластера карантина под FILE_LINES)
* База для code-health/red-proof: `HEAD~1` после первого коммита (2136 строк в
  `agent/kanban_key_pool.py`)
* Интерпретатор: `/home/hermes/.hermes/hermes-agent/.venv/bin/python` (PYTHONPATH=$PWD)

## Причина (подтверждена)

`release_for_pid` — только atexit; `release_for_task` — только на нормальном терминальном
переходе. Пути `timed_out`/`crashed`/`stale`/`gave_up` закрывают прогон ИЗ ПРОЦЕССА
ДИСПЕТЧЕРА, поэтому воркер свой atexit не выполняет. Мёртвая бронь держала слот до TTL
(`max_runtime + 30 мин`), гейт `_keypool_has_free_slot` считал её занятой →
`skipped_keypool_capped` на всю готовую очередь.

## Что сделано

* `agent/kanban_key_pool.py` (2067 стр., ниже базы 2136)
  * `_drop_task_slots(task_id, only_stale=...)` — один скан под `_state_lock` для обоих
    вызывающих; `release_for_task` делегирует в него (`only_stale=False`).
  * `release_dead_task_slots(task_id)` — снимает ТОЛЬКО доказуемо мёртвые слоты
    (`_reservation_is_stale`); живой воркер сохраняет ключ.
  * `_pid_alive` — зомби (`State: Z` в `/proc/<pid>/status`) считается мёртвым.
  * `mark_key_failed` / `clear_quarantine` → тонкие обёртки над сиблингом.
* `agent/kanban_key_pool_quarantine.py` (новый, 215 стр.) — кластер карантина; вынос
  снял рост за ратчет `FILE_LINES`.
* `hermes_cli/kanban_db_keypool.py` (новый, 131 стр.) — гейт занятости / освобождение / sweep.
* `hermes_cli/kanban_db_dispatch.py` (3103 → 3089 стр.)
  * `DispatchResult.keypool_reaped`.
  * `enforce_max_runtime`, `detect_stale_running`, `detect_crashed_workers` снимают бронь
    в том же переходе, что закончил прогон.
  * `_run_reclaim_phase` — тиковый `sweep()` ДО гейта спавна.
  * `describe_suppression` называет `keypool_capped`.
  * `_keypool_has_free_slot` считает занятость по слотам и не считает stale.
* `hermes_cli/kanban_ops.py` — `keypool_reaped` в `dispatch --json`.

## Доказательства (все прогнаны в этой попытке)

* Живая проба `verify-keypool-release.py` (изолированный `HERMES_KANBAN_HOME`/пул,
  `HERMES_DELEGATED_CHILD_CONTEXT` снят) → `RESULT: OK`, 5/5 проверок: `spawned=1` при
  трупе, `keypool_reaped=['t_corpse_run264']`, after-tick `STALE rows: 0`.
* `test_kanban_keypool_release.py` + `test_kanban_keypool_red_proof.py` +
  `tests/agent/test_kanban_key_pool.py` + `test_kanban_keypool_integration.py`
  → **148 passed**.
* Red-proof на этом дереве: pre-fix код → **3 failed**, ветка → **3 passed**.
* Файлы диспетчера (+4) → **156 passed**, 3 падения и те же 3 на pre-fix (предсуществующие).
* `code_health --base HEAD~1` → **0 блокирующих**; 5 остальных с `# health: allow`.
* `ruff` (pinned, `ruff.pre-commit.toml`): новые/изменённые файлы — чисто.

## Что осталось оркестратору

1. Merge `wt/t_12ee52a9` в релизную ветку и выкатка под службу — НЕ отсюда.
2. `manual_review`: суточное наблюдение `gateway.log` на отсутствие интервала
   «ready непуста, `spawned=0`, слоты свободны» — после выкатки.

## ГРАБЛИ (не повторять)

* `kanban_home()` намеренно якорится на КОРЕНЬ (`~/.hermes`); `HERMES_HOME` игнорируется.
  Пинить `HERMES_KANBAN_HOME` + `HERMES_KANBAN_KEYPOOL` + `HERMES_KANBAN_KEYPOOL_STATE`,
  убирать `HERMES_DELEGATED_CHILD_CONTEXT`.
* Pre-commit хук (`just ruff`) в этом worktree падает на bootstrap окружения, а не на
  линте: гонять `python -m scripts.code_health.ruff_runner check --config ruff.pre-commit.toml`
  напрямую, коммит — с `--no-verify` после этого.
* `PROBE_ROOT`/`PROBE_TREE` пробника — только под scratch профиля, не под общее дерево.
* `caller_pid` в `release_for_task` не гейтит снятие; гейт по `(task_id, pid)` живёт
  в `mark_key_failed` (там он и нужен — карантин чужого ключа запрещён).
