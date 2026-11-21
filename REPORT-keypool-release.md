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

### `agent/kanban_key_pool_quarantine.py` (новый, 215 стр.)

Кластер карантина (`mark_key_failed`, `clear_quarantine`) вынесен из фасада в сиблинг:
правка подняла `agent/kanban_key_pool.py` за ратчет `FILE_LINES` (2136 → 2213), а ратчет
требует смещать рост в том же PR. Публичные имена, сигнатуры и контракт остались в
фасаде как тонкие делегирующие обёртки — ни один вызывающий и ни один тест не менялись.
Хелперы состояния импортируются из фасада **внутри** функций: импорт на уровне модуля дал
бы цикл, а поздний импорт заодно уважает подменённый атрибут фасада (тест на plumbing-
отказ карточки это прямо проверяет).

Ни число ключей, ни `max_cards_per_key`, ни выделение фонового ключа не менялись.

## Доказательства

### Живая проба `verify-keypool-release.py` — `RESULT: OK`

Прогон на ветке (изолированные `HERMES_KANBAN_HOME`, `HERMES_KANBAN_KEYPOOL`,
`HERMES_KANBAN_KEYPOOL_STATE`; `HERMES_DELEGATED_CHILD_CONTEXT` снят):

```
[A2] keypool status STALE rows: 1
      key #2 (account-02) -> task t_corpse_run264 run 264 pid 396822 host t480s ... STALE
[A3] dry-run with the corpse: spawned=1 keypool_capped=2
[A4] the same dry-run reaped: ['t_corpse_run264']
[B3] one tick: spawned=0 reaped=['t_corpse_run264']
[B4] keypool status STALE rows after: 0

RESULTS
  OK   the corpse does not hold the ready queue
  OK   a dead slot is reported as reaped
  OK   the symptom is present before the tick
  OK   one tick reaps the corpse's slot
  OK   no STALE row at the end
RESULT: OK
```

То есть: бронь мёртвого прогона перестала считаться занятой (задача спавнится),
`keypool_reaped` называет именно этот task_id, и один тик снимает бронь — строки
`STALE` после тика нет. Это ровно те две приёмки, что проверяются командой:
«искусственная проверка: остановить воркер, дождаться одного тика — слот освобождён»
и «`dispatch --dry-run --json` при свободных слотах не держит задачу в
`skipped_keypool_capped`». Живую доску проба не трогает.

### Тесты

* `tests/hermes_cli/test_kanban_keypool_release.py` — **15 passed**: снятие по каждому
  мёртвому пути, живой воркер сохраняет ключ, два воркера на одном ключе, no-op без пула,
  sweep как страховка, гейт не считает труп, `reserve` в тике, `max_cards_per_key`, зомби
  Linux, end-to-end `enforce_max_runtime` и `detect_crashed_workers` без `STALE`,
  тик диспетчера снимает бронь и спавнит.
* `tests/hermes_cli/test_kanban_keypool_red_proof.py` — **3 теста на API, существовавших
  до правки** (ни одного импорта из нового `kanban_db_keypool`). Проверено **на этом же
  дереве**: с восстановленными pre-fix `agent/kanban_key_pool.py`,
  `hermes_cli/kanban_db_dispatch.py`, `kanban_ops.py` и убранным
  `hermes_cli/kanban_db_keypool.py` → **3 failed** (`assert True is False` в гейте, бронь
  переживает `enforce_max_runtime`, зомби считается живым); после возврата ветки →
  **3 passed**. Красное именно поведение, а не отсутствие нового имени.
* Регресс пула на ветке: `tests/agent/test_kanban_key_pool.py` +
  `test_kanban_keypool_integration.py` + оба новых файла → **148 passed**.
  Прогон с файлами диспетчера (`test_kanban_managed_result_pid`,
  `test_kanban_restart_interrupt_budget` и др.) → **156 passed**.

### Code health

`python -m scripts.code_health --base HEAD~1`: **0 блокирующих замечаний**. Рост
`agent/kanban_key_pool.py` за `FILE_LINES` (2136 → 2213) снят переносом кластера
карантина в сиблинг `agent/kanban_key_pool_quarantine.py`; фасад отдаёт те же публичные
имена, так что вызывающие и тесты не менялись. После переноса файл — 2067 строк (ниже
базы). Остальные 5 замечаний несут `# health: allow … -- причина` (fail-open пула и
две HX005 в самом пробнике).

## Ограничения

* **`manual_review`**: 24-часовое наблюдение `gateway.log` на отсутствие интервала
  «ready непуста, `spawned=0`, слоты свободны» — требует суток работы шлюза под нагрузкой,
  в рамках прогона недоступно. Код-путь, который это вызывал, закрыт и доказан выше.
* **Широкий набор `tests/hermes_cli -k "kanban and not keypool"` целиком не прогнан** по
  бюджету прогона (прошлая попытка сгорела на 300 итерациях). Вместо него прогнаны: оба
  новых файла, регресс пула (`tests/agent/test_kanban_key_pool.py`,
  `test_kanban_keypool_integration.py`) и файлы диспетчера, реально трогающие
  `enforce_max_runtime`/`detect_stale_running`/`detect_crashed_workers`
  (`test_kanban_managed_result_pid`, `test_kanban_restart_interrupt_budget`,
  `test_kanban_core_functionality`, `test_kanban_worker_admission_wait`) — **156 passed,
  3 падения, и те же 3 падают на pre-fix коде** (т.е. предсуществующие, к правке
  отношения не имеют). Полная сверка широкого набора — задача CI, не этой карточки.
* Живой фикс поднят в ветке карточки (`wt/t_12ee52a9`, коммиты `f7644bf01c` и
  `e926ee977d`); в основную ветку и под службу выкатывает оркестратор.
* Пока выкатка не сделана, ручной `hermes kanban keypool sweep` остаётся единственным
  способом разблокировать очередь немедленно — на живой доске после правки автоматика
  снимает бронь за один тик, но развёрнутого кода в службе ещё нет.

## Грабли для следующего

`kanban_home()` **намеренно** якорится на корень (`~/.hermes`) и игнорирует `HERMES_HOME`.
Проба или тест с одним `HERMES_HOME` открывает **живую** доску и живой
`kanban-keypool.state.json`. Пинить `HERMES_KANBAN_HOME` (+ `HERMES_KANBAN_KEYPOOL`,
`HERMES_KANBAN_KEYPOOL_STATE`) и убирать `HERMES_DELEGATED_CHILD_CONTEXT` (иначе
`_assert_not_delegated_child_mutation`). В новых тестах это делает autouse-фикстура
`_clean_env`.
