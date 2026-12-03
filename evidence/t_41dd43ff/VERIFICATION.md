# t_41dd43ff — независимая проверка исправления (контрактный уровень)

Ревизия: рабочее дерево `wt/t_41dd43ff` поверх `93ce64132d724`; 5 файлов, +194/−71.
Патч `evidence/t_41dd43ff/fix.patch` сверен с рабочим деревом побайтно:
`git diff` пяти файлов → sha256 `5b3f7956fb86717b07f3256e3980f328711bbcea2ab0a05b98610c1486421cc4`,
совпадает с `fix.patch`.

## 1. RED на чистых источниках HEAD — воспроизведён мной, не по словам отчёта

Дерево HEAD извлечено `git archive 93ce64132d724` в отдельный каталог (`.git` карточки
ACL-закрыт, поэтому не worktree). Проба `probe_red.py` (без pytest, без home_io_guard):

| Проверка | HEAD | исправление |
|---|---|---|
| `PERMANENT_REFUSAL_FIELDS` | `['receipt_corrupt','receipt_missing']` | `+ 'no_message_handler'` |
| `admit_internal_event` без handler | `reason=None field=None` | `reason='no_message_handler' field='no_message_handler'` |
| `restore_completion_route` при `RuntimeStoreError(receipt_missing)` | вернул `None` (подавлен) | вернул сам `RuntimeStoreError` |
| `_wake_refused` / `no_message_handler` в нотификаторе | отсутствуют | присутствуют |

## 2. GREEN контрактных тестов — прогнано мной

`HERMES_PYTHON=<test-env> scripts/run_tests.sh tests/gateway/test_kanban_wake_permanent_refusal.py`
→ **7 passed, 0 failed** (11.2 s).

Тесты на источниках HEAD собираются, но дают падения/ошибки коллекции — RED подтверждён пробой
выше, а не только утверждением отчёта.

## 3. Контрпроход (линза «артефакт»): то, чего контрактные тесты не проверяют

Дописан отдельный тест (в карточку не входит, лежит рядом как свидетельство):

- **A. Переходный отказ обязан REWIND, а не потреблять событие.** Штатный тест
  `test_transient_refusal_still_rewinds_and_retries` проверяет только «нет строки wake refused» и
  «бюджет ошибок не тронут» — курсор он не проверяет. Мой тест читает `last_event_id` до и после
  двух тиков: `cursor_before=1 after1=1 after2=1`, `handled=2`, ровно одна строка
  `wake deferred ... (reason=runtime_draining field=None); claim rewound`. То есть событие
  возвращается в очередь и повторяется — переходная ветка не съедена общим advance().
- **B. Постоянный отказ: одна строка, событие потреблено.** Прямой вызов ветки
  `_wake_refused()` даёт ровно одну строку `wake refused ... field=receipt_missing` и `advance()`
  (не `rewind()`).

Обе проверки — **2 passed**.

## 4. Регрессия — прогнано мной на исправленном дереве

| Набор | Итог |
|---|---|
| 7 файлов wake/notifier (permanent_refusal, closed_card_wake, notifier, wake_scope, admitted_before_drain, wake_only_ordering, owner_mirror_notifier) | **96 passed / 0 failed** (153.9 s) |
| completion/session-local (completion_delivery, completion_owner_retry, session_local_route, internal_wake_never_interrupts, closed_card_wake_seams) | **54 passed / 2 failed** (105.6 s) |

Оба падения — `tests/gateway/test_session_local_route.py::test_alias_launch_carries_alias_endpoint_and_key`
и `::test_alias_key_is_a_launch_key_not_durable_policy`, причина
`home_io_guard: TEST BUG: file I/O against the REAL hermes home: …/.git/worktrees/t_41dd43ff/hermes-update-pull`
— окружение worktree (`home_io_guard` отказывает по пути `.git` этого дерева), а не поведение правки.
Что проверено по существу: оба теста импортируют `hermes_cli.model_switch`,
`gateway.session_local_route`, `gateway.session_policy` — ни один изменённый модуль
(`wake.py`, `session_automation.py`, `session_local_recovery.py`, `kanban_watchers_notifier.py`)
тест не загружает, поэтому причинной связи с правкой нет.
Что НЕ проверено: прогон этих двух тестов на неизменённом HEAD-дереве выполнить не удалось —
извлечённое дерево в `/var/tmp` оказалось вне ACL-политики (`run_tests.sh`: «Отказано в доступе»).
Утверждение «падает идентично на HEAD» из отчёта исполнителя я не воспроизвёл и не подтверждаю.

Линт: `ruff check` по 5 изменённым файлам — **All checks passed**.

## 5. Что осталось неподтверждённым (честно)

- **Живой прогон шлюза** (`grep -c 'wake deferred' gateway.log` после перезапуска на этой
  ревизии) — перезапуск живого процесса, полномочие оркестратора. Наблюдение экрана/живого лога
  не является блокирующим для инженерной поставки: контракт подтверждён тестами и пробой.
- **Коммит в ветку** невозможен: `.git` этого worktree закрыт ACL
  (`index.lock`: «вне политики»). Изменения лежат в рабочем дереве и в `fix.patch`.

## Вывод

Конкретных материальных дефектов в объёме карточки не найдено: причина устранена на обоих звеньях
(`receipt_missing` доезжает с полем; `no_message_handler` назван), постоянный отказ ограничен одной
строкой с потреблением события, переходный сохраняет durable-повтор. Остаётся `manual_review`
живого перезапуска и внешняя разблокировка `.git`.
