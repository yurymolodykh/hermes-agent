# PROGRESS — t_93130d4b (обрыв потока убивает прогон; аренда хода)

## Состояние: ЗАВЕРШЕНО (код + конфиги + 63-мин окно + A/B + отчёт), коммиты опубликованы в ours

### Итог (всё проверено инструментом)

* `4e001cef8f` — код правки (3 механизма), `3ded6e7c73` — стенд, конфиги, отчёт, доказательства.
  Оба в `ours/wt/t_93130d4b` (`git ls-remote` → `3ded6e7c73`).
* **63-мин окно** (`probe_soak_60m.py`, реальные TTL 300 / интервал 60 / stale 900 из config.yaml):
  `window_minutes=63.1, turns=24, completed=24, failed=0, stall_turns_completed=8/8,
  renewals=56, receipt_faults_injected=18, lease_failures=0, hard_interrupts=0, EXIT=0`.
  Ходы с обрывом: 316–318 с при аренде 300 с → аренда продлевалась 5 раз внутри ожидания.
* **A/B**: база `0a1960695e` — на каждом ходе с обрывом жёсткое прерывание на 60.1 с с точным
  текстом инцидента (2 из 2); патч — 0 прерываний.
* **Критерий 1 закрыт**: `probe_lock_holders.py`, 60 с, 3 боевые базы (340/712/47 МБ),
  233–234 пробы, 0 отказов, max wait 1–3 мс, `holders_seen` пуст. Держателя нет — гипотезы
  (а) транзакция хода, (б) другая сессия, (в) FTS опровергнуты. Ложная атрибуция —
  `agent/turn_facade_lease.py:232`.
* **Пороги согласованы**: 240 в 16 профилях + корне (бэкапы `config.yaml.bak-stale240-20261122T034512`),
  проверено `hermes config get` и `doctor`.
* Тесты: 21 passed (`test_turn_lease_survives_a_missed_refresh`, `test_stream_stale_bounded_by_turn_lease`);
  `test_stream_stale_abandon` падает и на базе — не наше.

### Осталось только на оркестраторе (границы карточки)

1. Влить `wt/t_93130d4b` (`3ded6e7c73`) в общее дерево и перезапустить шлюз в окне без прогонов —
   **карточке это запрещено**. Конфиги тоже применятся только после перезапуска.
2. После перезапуска снять «после» по команде из отчёта §8 (ожидание: 0 строк аренды за окно,
   «Stream stale» может быть > 0 с порогом 240s).

### Для t_bcb9cc8e

Бюджет квитанции 20 с против 60 с у владельца (`agent/runtime_session_store.py:197` vs
`hermes_state.py:489`) остаётся предметом той карточки; здесь снято лишь следствие — неоднозначная
квитанция больше не убивает ход.

### Что сделано (актуально)

* Коммит `4e001cef8f` на базе `0a1960695e` — код правки (три механизма, см. ниже), опубликован
  в `ours/wt/t_93130d4b`.
* **Пороги согласованы в конфигах** (пункт 2 карточки): `probe_align_stale_configs.py`,
  бэкапы `config.yaml.bak-stale240-20261122T034512` в каждом профиле + в корне.
  `providers.letovo.stale_timeout_seconds: 900→240` (14 профилей; 11/16 остались 110),
  `providers.deepseek-kb...: 900→240`, `agent.local_stream_stale_timeout: 900→240`;
  корень: deepseek-kb/local 900→240, letovo 110 не тронут.
  Проверено `hermes -p <profile> config get` для 02/15/01/03/05/11/16.
* Пробы: `probe_soak_60m.py` (A/B-стенд), `probe_who_posts.py` (кто POST'ит: `/api/show` +
  титулы — не попытки хода), `probe_lock_holders.py` (критерий 1).
* Отчёт `REPORT-stream-stale-vs-lease.md` §2.1 (обоснование 240), §4.5 (soak), §5 (state.db).

### Итог A/B (одинаковый сценарий, реальные TTL 300/интервал 60, stale 900 из config.yaml)

| | база `0a1960695e` | патч `4e001cef8f` |
|---|---|---|
| ход с обрывом | 60.1 с, **1 жёсткое прерывание** «Session turn lease could not be refreshed» | 316.3 с, **0 прерываний**, 5 продлений, 2 инъекции квитанции, ответ получен на 2-й попытке |
| обычный ход | 75 с | 75 с |

### Осталось

1. Дождаться финальной 62-мин пробы (`t931copy/soak_run_62m.log`, proc `proc_de525474def3`):
   нужно `lease_failures=0`, `hard_interrupts=0`, `failed=0`, `completed>=1`,
   `stall_turns_completed>=1`, `receipt_faults_injected>=1`, `window_minutes>=60`.
2. Вписать её числа в §4.5 отчёта, закоммитить (пробы+отчёт+PROGRESS) и запушить в `ours`.
3. `kanban_complete` с явной пометкой: боевое окно на гейтвее требует публикации+перезапуска
   (границы карточки), поэтому окно отработано на патченном коде в отдельном HERMES_HOME.

### Критерий 1 (кто держит state.db) — закрыт замером, держателя нет

`probe_lock_holders.py`, 60 с, 233–234 пробы `BEGIN IMMEDIATE` (timeout=0) по трём живым базам
(03: 340 МБ, 02: 712 МБ, корень: 47 МБ), 22.11 04:10:

```
refusals: 0   max_wait: 0.001–0.003 s   p99: 0.000–0.001 s   holders_seen: {} (пусто)
```

То есть ни транзакция хода (а), ни конкурирующая сессия (б), ни FTS-перестройка (в) запись не
держат: `holders_seen` пуст на всех трёх базах всё окно, ни одного отказа. Локатор ложно
атрибутирующей строки — `agent/turn_facade_lease.py:232` (`_stop_on_exhausted_authority`): туда
попадает ЛЮБОЙ нераспознанный сбой продления, включая `worker_receipt_timeout`, а не только
блокировка. Настоящий сбой продления — потерянная квитанция (20 с у клиента против 60 с у
владельца, `agent/runtime_session_store.py:197` vs `hermes_state.py:489`), предмет `t_bcb9cc8e`;
здесь он перестал убивать ход (ветка `_refresh_error_is_ambiguous`).

### Для t_bcb9cc8e

Бюджет квитанции 20 с против нормы владельца 60 с остаётся предметом той карточки. Здесь
исправлено только то, что неоднозначная квитанция больше не убивает ход.

---

## Исходные заметки прошлой попытки (историческая часть, оставлена как есть)

* Дерево: `/home/hermes/.hermes/kanban/workspaces/t_93130d4b`, ветка `wt/t_93130d4b`
* База: `0a1960695e`
* Незакоммиченный диф прошлой попытки: `agent/turn_facade_lease.py` (+61),
  `tests/agent/test_turn_facade_lease.py` (+46) — `_stalled_since_last_tick` /
  `_recover_after_stall` (перезахват аренды после простоя хоста). Оставляю, но это НЕ первопричина.

## Установлено инструментом (не рассуждение)

### 1. Гипотеза карточки «state.db держит другой писатель» — ОПРОВЕРГНУТА

* Проба `probe_write_lock.py`, 300 замеров `BEGIN IMMEDIATE` по боевому
  `/home/hermes/.hermes/state.db`, бюджет 65 с:
  ```
  samples=300 failures=0
  min 0.000s  median 0.000s  p90 0.000s  p99 0.000s  max 0.000s
  write-lock wait >= 0.1s: 0   (и >= 1/5/20/60 s — тоже 0)
  ```
  Запись не конкурирует вообще.
* Строк `state.db write lock unavailable for Ns` (единственное место, где Hermes печатает
  держателя — `hermes_state_lockowners.py:115`, вызов `hermes_state.py:1099`) в журналах **нет**:
  `grep -rl "write lock unavailable"` по всем профилям и корню → пусто.
* `database is locked` за всё время: 2 строки (не 117).
* «Session turn lease refresh stayed locked through its lifetime» — **1 раз и от 19.11**
  (`profiles/01-orchestrator/logs/agent.log.3`, 23:24:05). За 21.11 таких строк 0, то есть ветка
  `is_sqlite_lock_error` в `refresh_tick` сегодня не срабатывала.

### 2. Настоящая причина: рассинхрон бюджетов на границе receipt

Трасса (`profiles/02-hermes-platform/logs/agent.log`, 7 записей 16:45–17:16) — не
`sqlite3.OperationalError`, а `WorkerPersistenceError: worker_receipt_timeout`:

```
agent/turn_facade_lease.py:225  refresh_tick -> db.refresh_session_turn_lease(...)
agent/runtime_session_store.py:393  _apply('turn.renew', ...)
agent/runtime_session_store.py:318  raise WorkerPersistenceError(self.failure)
```

1. Воркер не открывает `state.db`: запись идёт RPC `worker.persist` по WebSocket владельцу
   (`agent/runtime_session_store.py:1-4`; `retry_pending` → `self.rpc('worker.persist', ...)`).
2. **Клиент ждёт квитанцию 20 с — зашито**: `agent/runtime_session_store.py:197`
   `response = link.receive(20)`; истечение → `TimeoutError('worker_receipt_timeout')` (`:112`).
3. **Владелец на тот же вызов законно тратит до 60 с**: `hermes_state_runtime.py:1005` →
   `_execute_write(..., patience_s=db._TRANSCRIPT_WRITE_PATIENCE_S)`, а
   `_TRANSCRIPT_WRITE_PATIENCE_S = 60.0` (`hermes_state.py:489`).
   ⇒ 20 < 60: бюджет клиента втрое короче нормы владельца.
4. Владелец подтормаживает именно в эти секунды — рядом в том же журнале
   `tui_gateway.ws: ws write slow (loop stalled >10.0s)` (16:45:31/34/35, 16:46:43, 16:47:04/14) и
   `hermes_cli.web_server: event loop stalled 10.6s (GIL pressure suspected)`. Владелец один на все
   профили (мультиплекс); у 02 — 32 переподключения ws за день.
5. `_apply` кладёт ошибку в **липкое** `self.failure` (`agent/runtime_session_store.py:347`) и не
   сбрасывает нигде, кроме `retry_pending`/`adopt`; каждый следующий `_apply` падает сразу
   (`:317-318`), `flush_token_counts` тоже (`:409-410`).
6. Следствие: `_flush_messages_to_session_db` → False → `agent/turn_tool_round.py:169`
   `session_persistence_failed` → ход рвётся; тик аренды на том же липком `failure` →
   «Session turn lease could not be refreshed» → 130.

**Аренда хода — жертва и громкоговоритель, не причина.** Причина — необработанный неоднозначный
исход квитанции: короткий бюджет клиента + липкая ошибка без повтора.

### 3. Порог молчания против срока аренды несогласован арифметически

`LEASE_TTL_SECONDS = 300.0` (`agent/turn_facade_lease.py:26`), продление каждые 60 с; в профилях
`stale_timeout_seconds: 900` и `agent.local_stream_stale_timeout: 900`. 900 > 300 ⇒ сторож потока
физически не успевает раньше аренды — отсюда 0 «Stream stale» за 21.11 при 117
`worker_receipt_timeout`.

## Осталось

1. Замерить межчанковые паузы (не полную латентность) для обоснования числа.
2. Правка: бюджет квитанции ≥ нормы владельца; повтор неоднозначной квитанции вместо липкой
   ошибки; согласование stale < lease TTL.
3. Тесты + красная база, прогон `scripts/run_tests.sh`.
4. Живая проба: прогон карточки, переживший обрыв.
5. Коммит в `wt/t_93130d4b`.

---

# PROGRESS — t_44bd1c6a (гонка провижининга: воркер стартует раньше симлинка окружения)

## Состояние: КОД И ПРОВЕРКИ ГОТОВЫ; ОСТАЛОСЬ — КОММИТ

* Дерево: `/home/hermes/.hermes/hermes-agent/.worktrees/t_44bd1c6a`, ветка `wt/t_44bd1c6a`
* База: `b8c2c25eaf35`
* Отчёт: `REPORT-worker-env-race.md`
* Проба: `/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/live_probe_worker_env.py`
  (14/14 OK на боевом `HERMES_HOME`, включая красный бейзлайн)

### Что сделано

* `hermes_cli/kanban_db_worker_env.py` (новый) — `ensure_tree_install_state(workspace)`: мост
  install-key на пути спавна; `worker_terminal_timeout_env` (перенос тела из диспетчера);
  `UNREADY_REASON = "dependency_environment_unready"`; `_dependency_source_root` берёт главный
  checkout через `git rev-parse --git-common-dir` (не обходом ФС), чтобы мост был В ОДИН хоп.
* `hermes_cli/kanban_db_capacity.py` (новый) — `count_running_tasks` /
  `count_running_tasks_other_boards` вынесены из диспетчера (ratchet «facade may only shrink»).
* `hermes_cli/kanban_db_dispatch.py` — только швы: импорты `_kbenv`/`_kbcap`, поле
  `DispatchResult.skipped_env_unready`, `_hold_if_workspace_unready` (вызов в
  `_dispatch_lane_task` ПОСЛЕ материализации workspace и ДО спавна),
  `_record_nonspawnable_assignee` (вынос из той же функции ради CC ≤ 20), шимы
  `_worker_terminal_timeout_env` / `count_running_tasks*`, строка `env_unready` в
  `describe_suppression`.
* `tests/hermes_cli/test_kanban_worker_env_provisioning.py` (новый, 10 тестов).

### Проверки (все выполнены)

* `10 passed` — новый набор (в копии дерева `/tmp/t44branch`).
* `54 passed` — новый набор + 8 смежных канбан-наборов (там же; `tests/home_io_guard.py` рубит
  I/O по реальному дому, поэтому прогон вне `~/.hermes`).
* Красная база: на `b8c2c25eaf35` с подложенным новым модулем — **5 failed** из 10 (симлинка нет,
  спавн всё равно происходит, `env_unready` пуст); без модуля — ImportError на сборе.
* `python -m scripts.code_health --base HEAD` → **0 blocking, 0 advisory**.
* `ruff check` по 4 файлам — All checks passed.
* `scripts/boundary_lint.py --check` — те же предсуществующие кроссы, что и на базе (дельта 0).
* Живая проба на боевом `~/.hermes`: 14/14 OK; свежее дерево получает ссылку за 3 мс, воркерский
  бут на store-python выходит 0 и видит `ROOT /tmp/t44probe/wt-fresh` (изоляция worktree цела), а
  дерево-близнец без моста воспроизводит `no dependency environment is committed`.

### Осталось

1. `git add`/`commit` в ветке карточки.
2. Рестарт шлюза — шаг оркестратора (из карточки не делаем).
3. `manual_review`: «0 прогонов с `no dependency environment` за 24 ч после внедрения» —
   наблюдение после рестарта, вперёд агенту недоступно.

---

# PROGRESS — t_f3d28e37 (МПД шаг 6: результаты — файлы, скиллы, память, вложения)

## Состояние: РАБОТА ЗАВЕРШЕНА (код, 79 тестов, живая проба 25/25, база красная 16 LEAK, отчёт)

* Ветка: `wt/t_f3d28e37`, worktree `.worktrees/t_f3d28e37`
* База: `9b2e01a4f5` (merge шага 5 в ветку карточки)
* Отчёт: `REPORT-step6.md`
* Пробы: `verify-step6-live.py` + `PROBE-step6-output.txt` (25/25), `verify-step6-counts.py`
  (owner 20/10 до и после; alice 10 своих / 0 чужих / 0 в корне)

## Что сделано (шаг 6)

* `hermes_acl_results.py` (новый, 400 стр.) — одна точка политики Т6: `scoped`, `file_roots`
  (свои профили + `kanban/{workspaces,attachments}/<id>` СВОИХ карточек; пустой кортеж =
  fail closed), `path_allowed`/`require_path` (содержательность по `resolve()`, поэтому `..` и
  симлинк наружу = 403), `resolve_profile` (без `?profile=` → свой профиль, не профиль запуска;
  чужое имя → 404 шага 5), `memory_dirs_for` (только свой бакет `u/<subject>`),
  `task_visible`/`require_task` (владение по карточке, не по id файла; чужое → 404 как у
  отсутствующего id).
* Швы: `web_server_files._resolve_managed_path` + `_hosted_fs_read_guard` + `_caller_default`;
  `web_routers/files.py` (`write-text` до записи байтов, `git-root` на точку и корень);
  `web_routers/skills.py` и `ops.py` (`results_profile` + `require_results_write` +
  `memory_dirs_for`); `plugins/kanban/dashboard/plugin_api.py` (`_require_owned_task` на всех
  четырёх ручках вложений).
* `hermes_cli/web_routers/_common.py` — `results_profile` / `require_results_write`.
* `tests/hermes_cli/test_results_route_scope.py` (новый, **79 тестов**, 12 классов).

## Найденный и исправленный собственный дефект

Первая редакция `_multi_user()` читала флаг через `load_config()`, а тот СОЗДАЁТ скелет
`~/.hermes` — т.е. листание каталога материализовало домашний каталог оператора. Ловилось
падением `test_web_server_files.py::test_directory_listing_skips_vanished_regular_file`
(лишний `.hermes` в листинге). Исправлено: флаг читается, только если домашний каталог уже
есть; запинено тестом `test_reading_the_flag_never_creates_a_hermes_home`.

## Проверенное

* 79 passed (`tests/hermes_cli/test_results_route_scope.py`, 14 s).
* Смежные 9 наборов: ветка **2 failed / 180 passed / 10 skipped**; база — ровно те же 2
  (предсуществующие `test_download_resolves_paths_in_the_originating_profile_session`
  [/api/fs/download] и [/api/fs/read-data-url], 503 «Session store is not initialized»).
* Живая проба `verify-step6-live.py`: **ИТОГ 25/25**, exit 0 (`PROBE-step6-output.txt`).
* База красная: та же проба, скопированная в дерево базы (`verify-step6-baseline-red.py` —
  копия `verify-step6-live.py`), на `9b2e01a4f5` — **9/25, 16 LEAK**.
* `python -m scripts.code_health --base 9b2e01a4f5` → **0 blocking, 0 advisory** (10 файлов).
* `ruff check` по 8 файлам — All checks passed.
* `scripts/boundary_lint.py --check` — падает так же, как база (те же 6 предсуществующих
  кроссов `plugins/dashboard_auth/basic`); единственная дельта — запись baseline
  `plugins/kanban/dashboard/plugin_api.py hermes_acl_results.require_task: 1` (осознанно).

## Ограничения

* `manual_review`: Windows-ограничение шима **не проверено** (прогон только на Linux) — так и
  написано в отчёте, за проверенное не выдаётся.
* `manual_review`: два живых браузера против запущенного шлюза с `acl.multi_user: true`
  (проверено на уровне роутеров/политики и живых HTTP-кодов через TestClient, не по TCP).
* Включение `acl.multi_user: true` — решение владельца, поставка ничего не включает.
* Тесты/пробы гонять на копии дерева вне `~/.hermes` (`/tmp/mpd6/branch3`):
  `tests/home_io_guard.py` рубит инициализацию БД внутри реального дома. Проба берёт
  `HERMES_HOME` в `/tmp`, иначе `get_default_hermes_root` вернёт реальный `~/.hermes`.
* `pre-commit` пропущен: `scripts/hermes-python` в worktree падает («no bootstrap Python found»).
* Шаги 3–5 не менялись, данные не переносились, общий каталог платформы не тронут.

## Команды для повтора

```bash
PY=/home/hermes/.hermes/installs/1a23eac39a17788f/test-environment/gen-5ac62ab36b984c04812d85ab1fc76459/venv/bin/python3
mkdir -p /tmp/mpd6/branch3 && cd <worktree> && \
  tar -c --exclude=.git --exclude=.venv --exclude=__pycache__ -f - . | tar -x -f - -C /tmp/mpd6/branch3
cd /tmp/mpd6/branch3 && HERMES_HOME=$(mktemp -d /tmp/mpd6t.XXXX) \
  $PY -m pytest -q tests/hermes_cli/test_results_route_scope.py      # 79 passed
cd /tmp/mpd6/branch3 && HERMES_DASHBOARD_SESSION_TOKEN=x $PY verify-step6-live.py       # 25/25
cd /tmp/mpd6/branch3 && $PY verify-step6-counts.py                                     # owner 20/10
cd /tmp/mpd6/base && HERMES_DASHBOARD_SESSION_TOKEN=x $PY verify-step6-baseline-red.py # 9/25
cd <worktree> && $PY -m scripts.code_health --base 9b2e01a4f5                          # 0 blocking
```

---

# История: шаг 5 (t_a08e47a4) — профили

## Состояние: РАБОТА ЗАВЕРШЕНА (код, 73 теста, живая проба 24/24, база красная, отчёт, коммит)

* Ветка: `wt/t_a08e47a4`, worktree `.worktrees/t_a08e47a4`
* База: `8db3cd6c1c` (верхушка шага 4)
* Коммит шага 5: **`afaf9d8145`**
* Отчёт: `REPORT-step5.md`
* Пробы: `verify-step5-live.py` + `PROBE-step5-output.txt` (24/24 OK),
  `verify-step5-baseline-red.py` (на базе — 4 утечки)

## Что сделано (шаг 5)

* `hermes_acl_profiles.py` (новый, 389 стр.) — одна точка политики: `visible_profiles`,
  `allows`, `writable_profiles`, `shared_candidates`, `scope_for`/`scope_for_names`,
  `require_visible`/`require_writable`/`require_owner`/`require_create`.
  Owner — всё; человек — свои записи реестра шага 2 + shared; shared видим и используем,
  но не перенастраиваем; `acl.multi_user=false` → unscoped (прежнее поведение);
  битый/отсутствующий реестр → fail closed.
* `hermes_cli/web_routers/profiles.py` — фильтрация `GET /api/profiles`, отказ `POST`
  (`profile_not_allowed` 403), проверки на всех `/api/profiles/{name}/…` (чужое = 404,
  shared на запись = 403 `profile_read_only`), `active` не называет чужой sticky и
  POST owner-only, delete/export/import owner-only, веер `?profile=` только по видимым;
  кэши `_sidebar_payload` / `_projects_tree_payload` получили видимый набор и owner-скоуп
  в КЛЮЧ (иначе второй человек в том же процессе получил бы чужой payload).
* Строки внутри видимого профиля сохраняют свой owner-скоуп: `user_id=owner_scope` в
  `list_sessions_rich` / `session_count` / `usage_totals` и в дереве проектов
  (`tui_gateway/methods_projects.py` + `hermes_state_usage.py` —
  `_usage_owner_clause` → `hermes_state_sessions._owner_scope_clause`, один WHERE-арм).
* `tests/hermes_cli/test_profile_route_owner_scope.py` (новый, 563 стр., **73 теста**).

## Проверенное (шаг 5)

* 73 passed (`tests/hermes_cli/test_profile_route_owner_scope.py`, 6.8 s).
* 136 passed (session scope + profile scope + unification + gateway native profile
  create/registry grant).
* Смежные 12 наборов: ветка 8 failed / 153 passed / 3 skipped; база — ровно те же 8
  (предсуществующие `test_dashboard_param_clamps`) — падений не добавлено.
* Живая проба `verify-step5-live.py`: `ИТОГ: OK — 24/24`; критерии 2,3,4,5 подтверждены
  кодами и телами (alice → `['01-alice','02-hermes-platform','03-software-engineer']`;
  POST чужого имени → 403; bob → своя тройка; owner → весь roster).
* База красная: `verify-step5-baseline-red.py` на `8db3cd6c1c` — LEAK 1..4 все True;
  новый тестовый файл на базе не собирается (`ModuleNotFoundError: hermes_acl_profiles`).
* `python -m scripts.code_health --base 8db3cd6c1c` → 0 blocking, 0 advisory.
* `scripts/check --only health` — ни одной находки в изменённых файлах.
* `ruff check` по 7 файлам — All checks passed.

## Ограничения (шаг 5)

* `manual_review`: два живых браузера против запущенного шлюза с `acl.multi_user: true`
  (проверено на уровне роутеров, политики и живых HTTP-кодов, не по TCP).
* Включение `acl.multi_user: true` — решение владельца, поставка ничего не включает.
* Тесты гонять на копии дерева вне `~/.hermes` (`/tmp/mpd5/branch`): worktree внутри
  реального дома, `tests/home_io_guard.py` рубит инициализацию БД. Проба должна брать
  `HERMES_HOME` в `/tmp`, не в `~/.hermes/...` — иначе `get_default_hermes_root` вернёт
  реальный `~/.hermes`, и проба увидит настоящий roster.
* `pre-commit` пропущен: `scripts/hermes-python` в worktree падает на «no bootstrap
  Python found»; ruff прогнан напрямую.
* Шаг 6 (файлы) не трогался. Профили между пользователями не переносились.

## Команды для повтора

```bash
# тесты (копия дерева вне ~/.hermes)
tar -c --exclude=.git --exclude=.venv --exclude=__pycache__ -f - . | tar -x -f - -C /tmp/mpd5/branch
cd /tmp/mpd5/branch && HERMES_HOME=$(mktemp -d /tmp/mpd5home.XXXX) \
  /home/hermes/.hermes/hermes-agent/.venv/bin/python -m pytest -q \
  tests/hermes_cli/test_profile_route_owner_scope.py
# живая проба
cd /tmp/mpd5/branch && HERMES_DASHBOARD_SESSION_TOKEN=x \
  /home/hermes/.hermes/hermes-agent/.venv/bin/python verify-step5-live.py
# code health
cd <worktree> && /home/hermes/.hermes/hermes-agent/.venv/bin/python -m scripts.code_health --base 8db3cd6c1c
```

---

# История: шаг 4 (t_4997de4c)

## Состояние: РАБОТА ЗАВЕРШЕНА (код, тесты, две живые пробы, отчёт, коммит)

* Ветка: `feature/mpd-step4-sessions`, worktree `.worktrees/t_4997de4c`
* База: шаг 3 — `787f022c9b` (`feature/mpd-step3-identity`)
* Коммит шага 4 (REST): `7b9634c390`; сокетный скоуп — коммит поверх него (см. `git log`)
* Отчёт: `REPORT-step4.md`
* Пробы: `verify-step4-live.py` + `PROBE-step4-output.txt`,
  `verify-step4-socket.py` + `PROBE-step4-socket-output.txt`

## Что сделано (шаг 4)

Дашборд аутентифицирует профиль, а не человека: cookie выдавала `session:operator` каждому
входу, а 18 REST-путей `web_routers/sessions.py` владельца не проверяли вовсе.

* `gateway/owner_identity.py` — `is_host_owner` / `identity_is_host_owner` /
  `is_host_operator`; при `acl.multi_user=true` грант даёт обход владельца только владельцу,
  при выключенном флаге поведение прежнее (контракт шага 3).
* `session_listing` / `session_history_mount` / `session_authority` / `session_prune` /
  `session_group_controls` — перевод на `is_host_operator`.
* `hermes_cli/web_routers/_session_acl.py` (новый, 89 стр.) — один шов: `session_scope`,
  `require_row` (чужой ряд = 404, не 403), `visible_row`, `refuse_writes`, `scoped_ids`.
* `hermes_acl_scope.request_owner_scope` — личность из проверенного гранта или логина
  дашборда; заголовок только при `identity_trust=trusted-proxy`; несогласные свидетельства → отказ.
* `chat_ws.socket_operator` — при МПД оператор сокета только владелец; чужой профиль по имени
  не выбирается. Сокет не отключается.
* `gateway/session_subject_scope.py` (новый, 82 стр.) — владелец ряда считается тем же кодом,
  что REST (`owner_stamps` + `row_outside_scope`); `SessionAuthority.authorize` проверял владельца
  только для `Platform.LOCAL`, поэтому мессенджерный маршрут открывался второму человеку по id.
  Отказ — `not_found`, тот же кадр, что для несуществующего id (не оракул существования).
* `session_listing._stored_closed` → `is_host_operator`.
* `tests/gateway/test_session_subject_scope.py` (новый) — 19 тестов: модуль скоупа (стемпы,
  fail-closed, живой источник vs холодный ряд), грант, листинг, прямая ручка, attach, веер
  событий, канонический локальный ряд, режим с выключенным флагом.
* `hermes_state_owner_scope.py` (новый) — общие scope-SQL правила; `user_id=` в
  `message_count`, `session_count_by_source`, `count/delete_empty_sessions`; пустой scope = `1 = 0`.
* `hermes_state_empty_hygiene.py` (новый) — `SessionEmptyHygieneMixin` вынесен из
  `hermes_state_sessions.py` (файл упирался в лимит 2000 строк).
* `tests/hermes_cli/test_session_route_owner_scope.py` (новый) — 33 теста: по тесту на путь,
  сокет и режим с выключенным флагом.

## Проверено

* `tests/hermes_cli/test_session_route_owner_scope.py` → 33 passed (16.95 s).
* `tests/gateway/test_session_subject_scope.py` → **19 passed**; на базе `7b9634c390`
  (без сокетного скоупа) → 13 failed / 6 passed: `session.info`/`resume`/`events.since`
  открывали чужой ряд, листинг A содержал чужое, модуля не существовало.
* Он же + `test_session_route_owner_scope` + `test_session_owner_scope` +
  `test_session_operator_scope` → **91 passed** (42.15 s).
* Смежные сокетные наборы (authority connection/principal/listing/reconnect/approval/cold route,
  listener lazy dashboard, ws-upgrade failure, detach end_reason, commands session scope) →
  **61 passed** на ветке и **61 passed** на базе, набор падений совпадает (пусто).
* Широкий смежный прогон (session api, list live hidden, list allowed sources, stored picker,
  stored reads + consistency, info, hygiene, route identity, authenticated identity) →
  **17 failed / 74 passed / 1 error и ровно те же 17+1 на базе** — падения предсуществующие.
* Смежные наборы (timeline, message-page owner, foreign sessions, dashboard ws auth,
  webapp ticket, mutation standalone, empty hygiene, scaffold notices) → 120 + 18 passed.
* Живая проба `verify-step4-live.py` на изолированном `HERMES_HOME` с `acl.multi_user: true`:
  A(alice) → сессия B(bob) — 404 на детали, сообщениях, таймлайне, странице сообщений,
  экспорте, снапшоте, наследнике; список/поиск/статистика/пустые — 200 без утечки; мутации
  чужого id 404 (удаление ничего не удалило, переименование не изменило); prune и
  owner-backfill → 403; свои пути 200; владелец видит `['owner-s1']`. ИТОГ: OK.
* Живая проба сокета `verify-step4-socket.py` на изолированном `HERMES_HOME` с
  `acl.multi_user: true`: alice=False/owner=True на гранте; по прямому id чужая сессия `not_found`
  на info/resume/events.since/mutate (своя — OK, ответ на чужой id совпадает с ответом на
  несуществующий); `session.list`/`active_list` у A — только своя строка, у владельца все 4;
  prune → permission_denied; событие B не дошло до сокета A, своё дошло, владелец получил все 4;
  владелец открыл все 4 строки. ИТОГ: OK. На базе `7b9634c390` проба падает: чужая открывалась.
* `python -m scripts.code_health --base 7b9634c390` → **0 blocking, 0 advisory** (одна `BLE001`
  разрешена комментарием с причиной).
* `scripts/check --only health` — новых находок нет (набор «файл+правило» — подмножество базы:
  вынос пустых сессий снял `FILE_LINES` с `hermes_state_sessions.py`).
* `scripts/check` целиком — те же 5 падающих проверок, что и на базе (состояние репозитория).

## Ограничения

* `manual_review`: живой браузер второго пользователя на сокете против запущенного шлюза с
  `acl.multi_user: true` — проверено на уровне `socket_operator`, `SessionAuthority.authorize`
  и `AuthorityConnection.dispatch` (настоящий веер событий), но не по TCP в браузере.
* Включение `acl.multi_user: true` — решение владельца, эта поставка ничего не включает.
* Тесты гоняются на копии дерева вне `~/.hermes` (`/tmp/mpd4/repo5`): worktree лежит внутри
  реального дома, `tests/home_io_guard.py` рубит инициализацию БД и на базе (те же 17+1).
* `pre-commit` пропущен при коммите: `scripts/hermes-python` в worktree падает на
  «no bootstrap Python found»; ruff по изменённым файлам прогнан напрямую — All checks passed.
* Шаги 5 (профили) и 6 (файлы) не трогались.

## История: шаг 3 (t_00544442)

Сделан в ветке `feature/mpd-step3-identity`, коммит `931a460a17`; отчёт —
`.worktrees/t_00544442/REPORT-step3.md` (в этой ветке — как база `787f022c9b`).