# t_cb05273d — точечный фильтр статуса карточки на claim/deliver route-wake FIFO

Состояние: разведка доведена до точного шва, код НЕ изменён (дерево worktree чистое).
Прогон остановлен по бюджету. Продолжение — карточкой-потомком с `parents` = эта.

## Подтверждено чтением кода в этом worktree

1. Путь: `kanban_watchers_notifier.wake()` → `gateway/wake.py:155 deliver_wake` →
   `gateway/session_automation.py::admit_route_wake` (producer `kanban-wake`) → строка FIFO
   `session_admissions` (payload key `local_automation_v1`) → `session_authority.py::_drain` →
   `_claim_with_retry` → `_claim_next` → `_execute_claimed`.
2. Шов фильтра — `gateway/session_automation.py::check_local_automation(authority, ref, row, *, route=None)`
   (строка 568). Вызывается на claim-пути (`restore_local_automation` → `check_local_automation`) и уже
   поднимает `RuntimeStoreError('permission_denied')` / `'admission_conflict'`. Отказ добавлять здесь:
   `row['payload']['local_automation_v1']['identity']` даёт producer,
   `row['payload']['text']` — `[kanban] Task <id> <status>.` (шаблон локали).
3. Симметричный push-путь — `check_automation_route(runner, payload, session_id, available_source, adapter)`
   (`session_automation.py:513`), работает на `native_text_v1`; текст события в `event.text`.
4. Существующий фильтр `kanban_watchers_notifier._is_stale` (`:547-573`) закрывает только
   `crashed/timed_out/gave_up` по времени события — НЕ трогать (инвариант «падение до закрытия
   доставляем один раз», тест `test_failure_before_the_close_is_delivered_to_the_chat`).
5. Статус карточки — `tasks.status` целевой доски: `hermes_cli/kanban_db.py` (`get_task` ~:385,
   `_task_status` ~:609).
6. Отказ — существующий `_refuse_head` (`session_authority.py:1197`); `RuntimeStoreError('card_closed')`
   ловится в `_claim_with_retry` (~:1224) по образцу `admission_conflict`.
7. Запись подавления — `gateway/owner_delivery_policy.py::record_suppressed`, файл
   `/home/hermes/.hermes/logs/delivery-policy-suppressed.log`, строка `suppressed: card_archived`.
8. Шаблоны тестов: `tests/gateway/test_kanban_notifier.py:809` (`_make_runner`), `:853`
   (`test_failure_before_the_close_is_delivered_to_the_chat`). Персистенция строки —
   `SessionDB.append_message` (`hermes_state_messages.py:398`), чтение — `SessionDB.get_messages`.

## План правки

1. `session_automation.py`: приватная `_closed_card_refusal(text, identity)` — парсит
   `[kanban] Task <id> <status>.`; при терминальном (`archived`/`cancelled`) статусе сверяет
   `tasks.status` доски; при подтверждении зовёт `record_suppressed(..., 'card_archived')` и возвращает True.
   Вызвать в `check_local_automation` (после проверок идентичности, до `route_entry`) и в
   `check_automation_route` (после `restore_native`), бросая `RuntimeStoreError('card_closed')`.
2. `session_authority.py::_claim_with_retry` — добавить `card_closed` в набор «refuse head и продолжить».
3. Новый тест `tests/gateway/test_kanban_closed_card_wake.py`: (a) `crashed`+`archived` → нет строки в
   `messages` + запись `suppressed: card_archived`; (b) `crashed`+`running` → доставляется;
   (c) `completed`+`archived` → доставляется.
4. Регрессии: `scripts/run_tests.sh tests/gateway/test_kanban_notifier.py
   tests/gateway/test_kanban_wake_acceptance.py tests/gateway/test_kanban_auto_continue.py`;
   `ruff check` по изменённым файлам. Коммит — уточнить ветку: карточка требует `wt/t_d0b34c64`,
   worktree — `wt/t_cb05273d`.

## Не сделано

AC1–AC3 не реализованы и не прогонялись (нет RED/GREEN). AC4-коммита нет; живой 24-часовой замер —
шаг оркестратора (`[>]`).
