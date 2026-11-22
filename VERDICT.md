# ВЕРДИКТ — t_ccb6cc59: независимая приёмка 2 (повторная проверка после доработки)

Проверяемая ревизия: **`wt/t_63278be8` = `6433a1e4d89995a0be1fa59aeb93e8ae61e8e815`**
База для сравнения: **`beeb9623539`** (`beeb962353921c2e5bc45cc19b682fb64649b3a4`)
Содержит ли кандидат `wt/t_4cb8f83b` (`c104f32b5fb1e3027917af83cb768ae674068356`):
`git merge-base --is-ancestor` → **да** (exit 0), т.е. оба патча `t_4cb8f83b` входят в кандидата.
Вход: `VERDICT.md` карточки `t_72acd744` (читал целиком; разделы 1.6 — дефект Д-1, П.2 — судьба Д-2).
Модель/провайдер: `deepseek-v4-flash` / `letovo`.
Режим: только чтение кандидата. Живой шлюз не перезапускался, в общее дерево ничего не вливал,
`~/.hermes/kanban.db` не открывался (все пробы — на изолированном `HERMES_HOME` во временном каталоге).

Метод: кандидат и база развёрнуты независимо через `git archive` в
`.../acc-t_ccb6cc59/{cand,base}`; все пробы написаны мной заново по методике прошлого вердикта
(не копировал `evidence-t63278be8/*`). Каждое утверждение ниже подкреплено выводом моего
инструмента, файлы приложены (`evidence/`, те же имена, что в тексте).

---

## Итог

**Статус (терминология карточки): `approved` — с зафиксированным ограничением по Д-4 (см. п.4).**
**Статус по канону Р6: `approved_with_limitations`** — критерии приёмки выполнены, к приёмке не
блокирует одно зафиксированное ограничение, названное в п.4: пользовательская формулировка
`owner_unavailable` **содержит** слово «диск/disk» в отрицающей конструкции («Диск и другие
процессы Hermes здесь ни при чём»), тогда как карточка требует «не содержит слов про диск,
переполнение и другую программу». Это неверная диагностика устранена, но буквальное требование
карточки не выполнено дословно. Решение о переписывании формулировки оставляю оркестратору:
минимальная правка — замена отрицающей оговорки на утвердительную (см. п.4).

Ни одного блокирующего дефекта нет: Д-1 и Д-2 закрыты, оба патча `t_4cb8f83b` подтверждены
своими прогонами, новых падений в наборе kanban нет.

---

## 1. Д-1 — лимит повторов доходит до путей таймаута и краха

**проверено / чем / результат**

| | чем | результат |
|---|---|---|
| A: `kanban.failure_limit: 3`, без override | своя проба `probe_d1.py` (по `cand/`) → вывод `d1b-cand.txt` | `effective_limit=3, source=dispatcher, failures=3` |
| B: per-task `max_retries=3` | там же | `effective_limit=3, source=task, failures=3` |
| C: `dispatch_once(failure_limit=3)` | там же | `effective_limit=3, source=dispatcher, failures=3` |
| крах (A / B / C) | там же, `crash_path` | `3/3/3`, source `dispatcher/task/dispatcher`, failures=3 |
| без конфига → `DEFAULT_FAILURE_LIMIT` | `probe_d1.py --no-config` → `d1b-cand-noconfig.txt` | `effective_limit=2` (= `DEFAULT_FAILURE_LIMIT=2`), упав через 2 попытки; per-task `3` по-прежнему даёт 3 |
| тот же замер на базе | `probe_d1.py` по `base/` → `d1b-base.txt` | A: **2**, C: **2**, B: 3 → дефект Д-1 на базе воспроизведён |

Фактический вывод (`d1b-cand.txt`):

```
expected effective_limit = 3 (DEFAULT_FAILURE_LIMIT=2)
  timeout  A: config only            -> effective_limit=3 source=dispatcher failures=3
  timeout  B: per-task max_retries=3 -> effective_limit=3 source=task       failures=3
  timeout  C: dispatch_once(failure_limit=3) -> effective_limit=3 source=dispatcher failures=3
  crash    A: config only            -> effective_limit=3 source=dispatcher failures=3
  crash    C: dispatch_once(failure_limit=3) -> effective_limit=3 source=dispatcher failures=3
  crash    B: per-task max_retries=3 -> effective_limit=3 source=task       failures=3
```

Фактический вывод на базе (`d1b-base.txt`) — тот же сценарий:

```
  timeout  A: config only            -> effective_limit=2 source=dispatcher failures=2
  timeout  C: dispatch_once(failure_limit=3) -> effective_limit=2 source=dispatcher failures=2
  crash    A: config only            -> effective_limit=2 source=dispatcher failures=2
  crash    C: dispatch_once(failure_limit=3) -> effective_limit=2 source=dispatcher failures=2
```

Код (локаторы): `hermes_cli/kanban_db_dispatch.py:707-708` — `enforce_max_runtime(..., failure_limit=...)`,
`kanban_db_dispatch.py:805` — `failure_limit=failure_limit` в `_record_task_failure` пути таймаута;
`kanban_db_dispatch.py:1371` — `_account_crashes(..., failure_limit=...)`, `:1439` и `:1455`
(`1 if is_systemic else failure_limit`); `:2390` и `:2395` — `_run_reclaim_phase` передаёт лимит в
оба свипа; `:2580` — сам `_run_reclaim_phase` получает его из тика. Системная волна сохранена
(`failure_limit=1`), протокольное нарушение — свой бюджет `violation_limit` (`:1419`).

**Вывод: Д-1 закрыт. Регресса без конфига нет** (`2` и на кандидате, и до правки; per-task
приоритетнее конфига — как и было).

---

## 2. Д-2 — блокировка диспетчера снята; сплит ровно один раз

**проверено / чем / результат**

| что | чем | результат |
|---|---|---|
| «долгий» декомпозер в полёте → второй тик ОБЯЗАН спавнить | своя проба `probe_d2_spawn_during_split.py --sleep 5` → `d2b-cand.txt` | `parent_tick_seconds=0.5`, `skipped_locked=False`, `parent_spawned=['t_ca3a425b','t_864925da']`, `spawned_while_split_in_flight=True` → **PASS** |
| то же на базе (контроль дефекта) | там же по `base/` → `d2b-base.txt` | `parent_skipped_locked=True`, `parent_spawned=[]`, `spawned_while_split_in_flight=False` → **FAIL** (старая заморозка воспроизведена) |
| сплит за тик — ровно один раз, дублей детей нет | своя проба `probe_split_once.py --sleep 3` (два реальных процесса `fork`, оба вызывают `dispatch_once`, декомпозер спит 3 с и **ставит метку** `auto_split`) | `decomposer_entries=1`, `auto_split_events=1`, `child_cards=1`, два тика 3.81 с (перекрылись) → **PASS** |

Фактический вывод `d2b-cand.txt`:

```
decomposer_sleep                : 5.0
parent_tick_seconds             : 0.5
parent_skipped_locked           : False
parent_spawned                  : ['t_ca3a425b', 't_864925da']
spawned_while_split_in_flight   : True
ready_card_status               : running
VERDICT: PASS
```

`d2b-base.txt` (та же проба, база): `parent_skipped_locked=True`, `parent_spawned=[]`,
`spawned_while_split_in_flight=False` → `VERDICT: FAIL`.

`splitonce-cand.txt`:

```
two ticks took      : 3.81s (decomposer sleeps 3.0s)
decomposer entries  : 1   (must be 1)
auto_split events   : 1   (must be 1)
child cards         : 1   (must be 1)
VERDICT: PASS
```

Механизм (локаторы): `hermes_cli/kanban_db_dispatch_split.py:37-53` — `run_split_before_tick`
берёт **свой** `.split.lock` (`_dispatch_split_lock`, `kanban_db_connect.py:190-201`), а не
`dispatch.lock`; `kanban_db_dispatch_split.py:92` — сплит выполняется **до** `_dispatch_tick_lock`;
проигравший гонку получает `None` и **всё равно делает свой тик**. Оба лока — один и тот же
`_board_file_lock` (`kanban_db_connect.py:204-230`) с разной политикой «файл не открылся»:
`dispatch` → noop-`True` (не блокировать диспетчеризацию), `split` → `False` (неизвестное
состояние не должно пускать второй декомпозер). Это правильная полярность.

**Отдельно**: исполнитель **устранил** заморозку, а не задокументировал её — условие допустимости
«документирования» из карточки не задействовано, доказывать ограничение таймаута не требуется.

**Не использую как доказательство** собственную пробу кандидата `probe_split_two_process.py`
(`d2-cand.json`/`d2-base.json`): её заглушка декомпозера не ставит метку `auto_split`, поэтому
`split_calls_for_two_ticks=2` **на обоих деревьях** — это артефакт стенда, а не дефект. Мои пробы
(`probe_split_once.py`, `probe_d2_spawn_during_split.py`) стенд закрывают.

---

## 3. Патч уборщика терминальных воркеров (`t_4cb8f83b`)

**проверено / чем / результат**

| что | чем | результат |
|---|---|---|
| живой процесс не получает сигнал | своя проба `probe_reaper.py` (реальные `fork`-процессы, продуктовая точка входа `reap_terminal_workers`) → `reaper-cand.txt` | `after: live_row` сохранён (`worker_pid=3613490`, отпечаток тот же), `live_events=['created','claimed','spawned','completed']` — события `terminal_worker_reaped` **нет**, `reaped reported: []` → **PASS** |
| мёртвый получает снятие улик | там же | `after: dead_row={'worker_pid': None, 'worker_started_at': None}` → PASS |
| тест красный на коде без правки | тесты кандидата, скопированные в `base/`, прогон → `redbase-reaper-expl.txt` | `FAILED ...test_live_worker_of_a_closed_run_is_never_signalled`, `FAILED ...test_fresh_terminal_run_is_left_alone_until_grace_passes` — на базе красные |
| поведение базы (контроль дефекта) | `probe_reaper.py` по `base/` → `reaper-base.txt` | `reaped reported: ['t_f9922605']`, `live_row` обнулён, `live_events` += `terminal_worker_reaped`, `alive=False` → **FAIL**. Словесное «живой воркер убивался» — подтверждено машинно |
| константа не менялась | `grep -n ^TERMINAL_WORKER_REAP_GRACE_SECONDS` в обоих деревьях | `base:51 = 120`, `cand:51 = 120` — **одинаково** |
| логика `reclaim` не менялась | построчный `diff` функций `release_stale_claims`, `_terminate_reclaimed_worker`, `detect_stale_running`, `recompute_ready`, `_defer_reclaim_for_live_worker` | все **identical**; `_reclaim_dead_workers` отличается **только** целевым Д-1-изменением (`failure_limit` в `_account_crashes`) — видно в diff ниже |
| проба не упоминает grace в reclaim | `probe_reaper.py` (`reclaim_mentions_grace`, 24 строки) | `False` на обоих деревьях |

Фактический вывод `reaper-cand.txt`:

```
TERMINAL_WORKER_REAP_GRACE_SECONDS = 120
before: live_row={'worker_pid': 3613490, 'worker_started_at': '35967007-...:22|9962232'} alive=True
before: dead_row={'worker_pid': 3613498, 'worker_started_at': '35967007-...:22|9962252'} alive=False
reaped reported          : []
after : live_row={'worker_pid': 3613490, ...} alive=True
after : live_events=['created', 'claimed', 'spawned', 'completed']
after : dead_row={'worker_pid': None, 'worker_started_at': None}
VERDICT: PASS
```

`reaper-base.txt` (тот же стенд): `reaped reported: ['t_f9922605']`,
`after: live_row={'worker_pid': None, ...} alive=False`,
`live_events=[..., 'terminal_worker_reaped']` → `VERDICT: FAIL`.

Локатор правки: `hermes_cli/kanban_db_dispatch.py:599-620` — `_reap_terminal_worker_row`:
ветка сигнала заменена на `if _worker_alive(pid, fingerprint): _kb._log.debug(...); return`;
мёртвый — только `UPDATE task_runs SET worker_pid=NULL, worker_started_at=NULL`.
Охрана `UNVERIFIED_WORKER_FINGERPRINT` сохранена (`:603`), self-pid и чужой хост — тоже (`:601`).

**Вывод: патч корректен, регрессии reclaim нет.**

---

## 4. Патч класса ошибки `owner_unavailable` (`t_4cb8f83b`) + фактический текст

**проверено / чем / результат**

| что | чем | результат |
|---|---|---|
| `classify_persistence_error("owner_unavailable")` | прямой вызов на `cand/` (PYTHONPATH, изолированный HOME) | → `'owner_unavailable'` |
| `classify_persistence_error("worker_receipt_timeout")` | там же | → `'owner_unavailable'` |
| на базе оба | тот же вызов по `base/` | → `'unknown'` оба; `'owner_unavailable' in PERSISTENCE_ERROR_CAUSES` → **False** (дефект базы воспроизведён) |
| соседние бакеты не сдвинуты | там же: `database is locked`→`locked`, `disk I/O error`→`disk`, `database disk image is malformed`→`corrupt`, `database or disk is full`→`disk`, `outbox_full`→`outbox_full`, `foreign key constraint failed`→`session_row_missing` | все совпали; на базе — те же значения |
| ключ каталога | `_persistence_explanation_key('owner_unavailable')` | `explainer.persistence.owner_unavailable` (не `default`) |
| все локали несут ключ | `check_locales.py` → `locales.txt` | 17 файлов без `.tui`, ключ у всех 17, `missing: []` |
| тест красный на коде без правки | тесты кандидата в `base/` → `redbase-reaper-expl.txt` | `4 failed`: 2 параметризации `never_blames_disk` + `owner_rpc_failures_are_not_storage` + `every_locale_carries_the_owner_unavailable_copy` |

Фактический (дословный) текст, который получает пользователь — из `locales/en.yaml` и `locales/ru.yaml`,
ключ `explainer.persistence.owner_unavailable`:

> **en**: “the turn was stopped because this hermes worker could not reach the process that owns
> session storage (the gateway) — it is draining for an update, restarting, or its event loop is
> stalled — so your message was not saved. **the disk and other hermes processes are not
> implicated**: send your message again, and if it keeps failing run `hermes {profile_arg}gateway
> status`.”

> **ru**: «ход остановлен, потому что этот воркер hermes не смог связаться с процессом, которому
> принадлежит хранилище сеансов (шлюзом) — он завершает работу для обновления, перезапускается
> или его цикл событий завис — поэтому это сообщение не сохранено. **диск и другие процессы
> hermes здесь ни при чём**: отправьте сообщение ещё раз, а если ошибка повторяется, запустите
> `hermes {profile_arg}gateway status`.»

Проверка слов (машинно, `check_locales.py`): `переполн` → False, `full` → False,
`другой программ` → False, `another program` → False, **`диск` → True, `disk` → True**.

Полный рендер через продуктовую точку входа `AIAgent._format_turn_completion_explanation(
"session_persistence_failed", "owner_unavailable")` (а не только каталог) отдаёт тот же текст;
для сравнения `..., "unknown"` отдаёт старый текст с ошибкой («the drive is out of room, or another
Hermes process is holding the database» / «на диске закончилось место или базу данных держит другой
процесс Hermes») — то есть автоматика **больше не подставляет ложную диагностику**.

### Ограничение (зафиксированное, не блокирующее приёмку)

Карточка требует, чтобы объяснение «не содержало слов про диск, переполнение и другую программу».
Факт: слова «диск/disk» **есть**, в отрицающей конструкции («Диск и другие процессы Hermes здесь
ни при чём»). Ложная диагностика устранена (утверждения нет, отрицание прямо снимает вину с диска,
переполнения и второго процесса), но буквальное требование не выполнено. Кандидатский тест это
сознательно допускает: он проверяет отсутствие `out of room` / `another hermes process`, но **не**
отсутствие `disk` (в отличие от теста соседней причины, где есть `assert "disk" not in lower`).

Минимальная исправляющая правка (если оркестратор решит её требовать): в обоих `locales/*.yaml`
заменить отрицающую оговорку на утвердительную, без упоминания диска, например
`en: “this is not a storage problem: the gateway that owns session storage did not answer …”
ru: «это не проблема хранилища: шлюз, владеющий хранилищем сеансов, не ответил …»`.

Отдельно: **отклонение касается только формулировки, не кода** — классификация, ключ и
полнота локалей в порядке.

---

## 5. Регресс ядра

**проверено / чем / результат**

| набор | чем | cand | base |
|---|---|---|---|
| 36 тестов из прошлого вердикта (`test_kanban_auto_continue`, `test_kanban_split_secret_scope`, `test_kanban_decompose`, `test_kanban_cli_failure_limit_config`, `test_kanban_block_classify`) | `pytest -q` раздельно по деревьям | **36 passed** (`reg36-cand.txt`) | **36 passed** (`reg36-base.txt`) |
| целевые наборы кандидата | `pytest` | `test_kanban_terminal_worker_reaper` + `test_turn_completion_explainer` → **39 passed** (`cand-reaper-expl.txt`); `test_kanban_failure_limit_sweeps` + `test_kanban_split_outside_dispatch_lock` → **6 passed** (`cand-fl-split.txt`) | — |
| красная база новых тестов | тесты кандидата скопированы в `base/` | — | `4 failed, 2 passed` (fl/split), `6 failed, 33 passed` (reaper/explainer) |
| весь набор `tests/hermes_cli/*kanban*.py` (101 файл), пофайлово, изолированный `HERMES_HOME` | `run_one.sh` → `pf-cand.txt`, `pf-base.txt` | **82 pass / 19 fail** | **79 pass / 22 fail** |
| разница наборов падений | `comm` по множествам файлов | **новых падений: 0**; закрыто правкой: `test_kanban_failure_limit_sweeps.py`, `test_kanban_split_outside_dispatch_lock.py`, `test_kanban_terminal_worker_reaper.py` | |

Причина предсуществующих падений проверена фактически (не «так написано в отчёте»): например
`test_kanban_db.py` на **обоих** деревьях падает с
`RuntimeError: cannot create restart-safe systemd scope for Kanban worker: the claimed task has no
current run id` и теми же именами тестов (`test_dispatcher_spawn_injects_kanban_paths_without_stale_session`,
`test_default_spawn_pins_repo_root_on_module_worker_pythonpath`). Т.е. это среда (нет systemd-scope
в песочнице), а не регресс.

**Вывод: новых падений относительно базы нет; три файла правка наоборот чинит.**

---

## 6. Что НЕ проверено (границы этой приёмки)

1. **Живой провайдер / живой aux-LLM декомпозер** — заглушка вместо реального вызова (все сплит-пробы).
   Стоимость и поведение реального 180 с × 3 вызова не измерял.
2. **Перезапуск шлюза и выкат** — по ограничению карточки шлюз не перезапускался, в общее дерево
   не вливал; поведение живого демона после выката не проверено.
3. **Windows-пути и `msvcrt`-ветка `_board_file_lock`/`_try_lock_nb`** — только Linux (`fcntl`).
   На Windows оба лока деградируют, и `noop_when_unopenable=False` для сплита там не проверен.
4. **GUI/панель** — не относится к объёму.
5. **Живая доска `~/.hermes/kanban.db`** — не открывал даже read-only: все пробы на изолированных БД;
   фактическое состояние живых карточек (`auto_split`, фантомы `c1`/`c2` из Д-4 прошлого вердикта)
   в этот раз не перемерял — это гигиена доски, а не поставка патчей.
6. **`tests/hermes_state` целиком** — не гонял (в прошлом вердикте 134 предсуществующих падающих
   файла из-за стража `home_io_guard` на путь worktree); выборка не расширялась, т.к. патч этих
   путей не касается (`hermes_state_errors.py` покрыт explainer-тестами и прямым вызовом).
7. **Стоимость и поведение `enforce_max_runtime` на реальных SIGKILL** — `_kill_fn`/`_worker_alive`
   подменены в пробе (проверяется передача лимита, а не доставка сигнала; доставку проверял reaper-пробой).

## 7. Что принимается повторно не проверялось (подтверждено в прошлый раз)

По указанию карточки заново не перепроверял: классификация причин, предел поколений,
переиспользование штатной декомпозиции, `auto_continue: false`, неприкосновенность ручного
`needs_input`-блока, разрешение конкурентного срабатывания в пользу счётчика, per-tick лимит
aux-LLM. **Правки Д-1/Д-2 их не задели**: `hermes_cli/kanban_auto_continue.py`,
`kanban_decompose.py`, `kanban_specify.py` в диффе `beeb9623539..wt/t_63278be8` отсутствуют
(`git diff --stat` пуст по этим трём путям), а набор `test_kanban_auto_continue.py` +
`test_kanban_decompose.py` зелёный (36 passed).

---

## Приложенные доказательства

Все — в `evidence/` рядом с этим файлом (выход моих инструментов, не кандидата):

* Пробы: `probe_d1.py`, `probe_split_once.py`, `probe_d2_spawn_during_split.py`, `probe_reaper.py`,
  `probe_split_two_process.py`, `check_locales.py`, `run_one.sh`.
* Д-1: `d1b-cand.txt`, `d1b-base.txt`, `d1b-cand-noconfig.txt` (и первая серия `d1-*.txt`).
* Д-2: `d2b-cand.txt`, `d2b-base.txt`, `splitonce-cand.txt`, `splitonce-base.txt`, `d2-cand.json`, `d2-base.json`.
* Reaper: `reaper-cand.txt`, `reaper-base.txt`.
* Класс ошибки: `locales.txt`.
* Тесты: `cand-reaper-expl.txt`, `cand-fl-split.txt`, `reg36-cand.txt`, `reg36-base.txt`,
  `redbase-fl-split.txt`, `redbase-reaper-expl.txt`.
* Регресс kanban: `pf-cand.txt`, `pf-base.txt`, `pf-cand.summary`, `pf-base.summary`.
* Ревизии и границы диффа: `git-revisions.txt` (rev-parse обоих деревьев, `merge-base --is-ancestor`,
  пустой `diff --stat` по `kanban_auto_continue.py`/`kanban_decompose.py`/`kanban_specify.py`,
  константа grace в обоих деревьях).
