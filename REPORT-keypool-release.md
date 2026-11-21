# Отчёт: ключевой пул не освобождается после таймаута прогона

Карточка: `t_12ee52a9` · профиль `02-hermes-platform` · ветка `wt/t_12ee52a9`
База: `9431f2e44879fd0ce1b490991473b3619361f836`

## Симптом (воспроизведён)

`hermes kanban dispatch --dry-run --json` → `spawned: []`, все готовые задачи в
`skipped_keypool_capped`; шлюз писал 36 тиков подряд
`kanban dispatcher stuck: ready queue non-empty for 36 consecutive ticks but 0 workers spawned`.
`hermes kanban keypool status` показывал 6/6 занятых карточных слотов, из них 2 `STALE`
(`t_5d976dd4 run 264 pid 3994245`, `t_6ed9f674 run 263 pid 3994240`), оба прогона
`timed_out`, процессов уже нет.

## Причина

Бронь снималась только двумя путями:

* `release_for_pid` — **atexit** воркера: не выполняется при SIGKILL/рестарте хоста;
* `release_for_task` — **нормальный терминальный переход** (`kanban_complete`/`block`).

Пути `timed_out`, `crashed`, `stale`, `gave_up` закрывают прогон **из процесса диспетчера**,
поэтому воркер свой atexit не выполняет. Бронь мёртвого процесса жила до TTL
(`max_runtime + 30 мин`), а гейт `_keypool_has_free_slot` считал её занятой — и вся
готовая очередь стояла на пустом месте.

Второй вклад: `_pid_alive` через `psutil.pid_exists` считает **зомби** живым до `waitpid`.
Диспетчер убивает воркера по `max_runtime`, и до пережатия зомби его слот выглядел занятым
— ровно та задержка «в тик», которой не хватало.

## Что изменено

### `agent/kanban_key_pool.py`

* `_drop_task_slots(task_id, *, caller_pid, only_stale)` — **один** скан под `_state_lock`
  для обоих вызывающих (было дублирование). `release_for_task` делегирует в него
  (`only_stale=False`), `release_dead_task_slots` — с `only_stale=True`.
* `release_dead_task_slots(task_id)` — снимает **только доказуемо мёртвые** слоты
  (`_reservation_is_stale`: мёртв владелец и мёртвы соседи по слоту). Живой воркер
  сохраняет ключ: отдать его счёт другому процессу — единственная гарантия, которую пул
  и обеспечивает.
* `_pid_alive` — зомби (`State: Z` в `/proc/<pid>/status`) считается мёртвым, как и в
  `hermes_cli.kanban_db_dispatch._pid_alive`. Не-Linux и отсутствие psutil — прежнее
  поведение (fail-safe: недоказуемо мёртв → бронь остаётся).

### `hermes_cli/kanban_db_keypool.py` (новый, 131 стр.)

Один шов для диспетчера: `keypool_has_free_slot` (гейт занятости), `release_dead_card_key`,
`keypool_sweep`. Stdlib-only на импорте, `agent.kanban_key_pool` резолвится лениво.
Вынесен, потому что `kanban_db_dispatch.py` упёрся в ратчет `FILE_LINES`.

### `hermes_cli/kanban_db_dispatch.py` (3103 → 3089 стр., ратчет соблюдён)

* `DispatchResult.keypool_reaped` — что снял sweep этого тика (записи без секретов).
* `enforce_max_runtime`, `detect_stale_running`, `detect_crashed_workers` снимают бронь
  **в том же переходе**, который закончил прогон (вне `write_txn` — пул пишет свой файл).
* `_run_reclaim_phase` — тиковый `sweep()` как страховка, **до** гейта спавна: бронь,
  оставшаяся от рестарта хоста, стоит максимум один тик.
* `_keypool_has_free_slot` — занятость считается по **слотам**, `stale`-слоты не в счёт.
* `describe_suppression` называет `keypool_capped`: иначе удержание выглядит в логах как
  «диспетчер встал», хотя пул просто полон.

### `hermes_cli/kanban_ops.py`

`dispatch --json` отдаёт `keypool_reaped`.

Ни число ключей, ни `max_cards_per_key`, ни выделение фонового ключа не менялись.

## Доказательства

### Живая проба `verify-keypool-release.py` (ветка) — `RESULT: OK`

```
[A2] keypool status STALE rows: 1
      key #2 (account-02) -> task t_corpse_run264 run 264 pid 267090 host t480s ... STALE
[A3] dry-run with the corpse: spawned=1 keypool_capped=2
[A4] the same dry-run reaped: ['t_corpse_run264']
[B3] one tick: spawned=0 reaped=['t_corpse_run264']
[B4] keypool status STALE rows after: 0
```

То есть: бронь мёртвого прогона перестала считаться занятой (задача спавнится), и один тик
снимает бронь; строки `STALE` после тика нет. Проба гоняется на изолированном
`HERMES_KANBAN_HOME` и изолированном файле пула, живую доску не трогает.

### Тесты

* `tests/hermes_cli/test_kanban_keypool_release.py` — **15 passed**: снятие по каждому
  мёртвому пути, живой воркер сохраняет ключ, два воркера на одном ключе, no-op без пула,
  sweep как страховка, гейт не считает труп, `reserve` в тике, `max_cards_per_key`, зомби
  Linux, end-to-end `enforce_max_runtime` и `detect_crashed_workers` без `STALE`,
  тик диспетчера снимает бронь и спавнит.
* `tests/hermes_cli/test_kanban_keypool_red_proof.py` — **3 теста на API, существовавших
  до правки**. На базе `9431f2e4...` → **3 failed**, на ветке → **3 passed**. Это
  доказывает, что отсутствовало именно поведение, а не новое имя.
* Регресс пула: `tests/agent/test_kanban_key_pool.py` + `test_kanban_keypool_integration.py`
  → **130 passed**. Вместе с новыми — **148 passed**.

## Ограничения

* **`manual_review`**: 24-часовое наблюдение `gateway.log` на отсутствие интервала
  «ready непуста, `spawned=0`, слоты свободны» — требует суток работы шлюза под нагрузкой,
  в рамках прогона недоступно. Код-путь, который это вызывал, закрыт и доказан выше.
* Живой фикс поднят в ветке карточки; в основную ветку и под службу выкатывает оркестратор.
* Пока выкатка не сделана, ручной `hermes kanban keypool sweep` остаётся способом
  разблокировать очередь немедленно.

## Грабли для следующего

`kanban_home()` **намеренно** якорится на корень (`~/.hermes`) и игнорирует `HERMES_HOME`.
Проба или тест с одним `HERMES_HOME` открывает **живую** доску и живой
`kanban-keypool.state.json`. Пинить `HERMES_KANBAN_HOME` (+ `HERMES_KANBAN_KEYPOOL`,
`HERMES_KANBAN_KEYPOOL_STATE`) и убирать `HERMES_DELEGATED_CHILD_CONTEXT` (иначе
`_assert_not_delegated_child_mutation`). В новых тестах это делает autouse-фикстура
`_clean_env`.
