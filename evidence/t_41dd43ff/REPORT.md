# t_41dd43ff — петля повторов нотификатора: `receipt_missing` доезжал как `field=None`

Ревизия: рабочее дерево `wt/t_41dd43ff` поверх `93ce64132d724` (+5 файлов, +194/−70);
патч — `evidence/t_41dd43ff/fix.patch` (23 026 байт). Запись в `.git` этого worktree
заблокирована ACL (`index.lock` вне политики), поэтому коммит не создан — изменения лежат в
рабочем дереве и в патче.

## 1. Причина — подтверждена пробой, а не только чтением кода

Петля складывалась из **двух независимых «безымянных» отказов**:

| Звено | Что было | Следствие |
|---|---|---|
| `session_local_recovery.restore_local_session` | бросает `RuntimeStoreError('storage_unavailable', field='receipt_missing', detail='no receipt in …/state.db')` | поле есть, диагноз есть |
| `session_local_recovery.restore_completion_route` | `with contextlib.suppress(RuntimeStoreError): restore_local_session(...)` | диагноз **проглатывался** |
| `session_automation.admit_route_wake` | `entry is None` → `return False` | wake уходил на адаптерный путь |
| `wake.admit_internal_event` | `handle_message` ничего не принял → `raise WakeNotAccepted()` без полей | **`reason=None field=None`** в логе |
| `kanban_watchers_notifier.deliver` | `None not in PERMANENT_REFUSAL_FIELDS` → `rewind()` | повтор каждые ~5 с |

Проверено пробой на живом `LocalSessionAdapter` (`/tmp/probe_wake.py`):

```
[Local] Dropping inbound message: no gateway message handler is installed on this adapter.
WakeNotAccepted reason=None field=None
--
handler: None
supports_async_delivery: True
overrides handle_message: False
```

Второй отказ самостоятелен: у desktop-адаптера `platform=local` **вообще нет**
`_message_handler` (его ходы идут через `admit_route_wake` в FIFO authority), поэтому
синтетическое событие в него подать нечем — ни при каком числе повторов.

## 2. Что изменено

- `gateway/session_local_recovery.py` — `restore_completion_route()` возвращает отказ
  (`RuntimeStoreError` | `None`) вместо подавления; убран ставший неиспользуемым
  `import contextlib`.
- `gateway/session_automation.py` — `admit_route_wake()` пробрасывает отказ, чей `field`
  входит в `PERMANENT_REFUSAL_FIELDS`, сохраняя `field`/`detail`/`reason`.
- `gateway/wake.py` — `admit_internal_event()` при `adapter._message_handler is None`
  бросает `WakeNotAccepted(reason='no_message_handler', field='no_message_handler',
  detail=<name>)`; значение добавлено в `PERMANENT_REFUSAL_FIELDS`.
- `gateway/kanban_watchers_notifier.py` — новый `_wake_refused()`: **одна** строка
  WARNING `kanban notifier: wake refused for <task> on <platform> (reason=… field=… detail=…);
  event consumed, subscription kept`, строка в `logs/delivery-policy-suppressed.log`
  (`wake_refused:<field>@<platform>`) и `advance()` курсора. Ветка `rewind()` остаётся только
  для переходных отказов.

### Решение по `local`-подписке (требование п.3)

Выбран **bounded fail без снятия подписки**: событие потребляется один раз, подписка живёт.
Основание: `local`-канал обслуживается `LocalSessionAdapter`, чьи ходы идут через FIFO authority
(`admit_route_wake`), и та же подписка доставит следующие события, как только сессия существует
(receipt восстановлен). Снятие подписки потеряло бы последующие артефакты молча — это хуже, чем
одна журнальная строка на неисполнимый wake. Вечный `rewind` устранён в любом случае.

## 3. Тесты — RED на текущем коде, GREEN на исправлении

`tests/gateway/test_kanban_wake_permanent_refusal.py` — 7 тестов (2 прежних про именование
receipt сохранены, 5 новых):

1. `test_deliver_wake_names_a_missing_handler_instead_of_a_bare_refusal` — у `local`-адаптера
   нет handler ⇒ `field='no_message_handler'`, и он в `PERMANENT_REFUSAL_FIELDS`.
2. `test_a_store_proven_refusal_reaches_the_wake_caller` — `receipt_missing` доезжает до
   вызывающего `admit_route_wake`, а не превращается в «not accepted».
3. `test_a_store_proven_refusal_logs_one_line_and_never_repeats` — ровно **одна** строка
   `wake refused`, курсор сдвинут, на следующем тике повтора нет, подписка цела.
4. `test_a_local_subscription_with_no_handler_is_bounded_the_same_way` — то же для `platform=local`.
5. `test_transient_refusal_still_rewinds_and_retries` — `runtime_draining` не съедается:
   строка `wake refused` не пишется, бюджет ошибок не тратится, подписка жива.

| Прогон | Результат |
|---|---|
| рабочее дерево с исправлением | **7 passed** |
| те же тесты на источниках `HEAD` (исправление откачено, тесты оставлены) | **3 failed** (`no_handler`, `one-line`, `field-carry`) |

Команда (self-provision `scripts/run_tests.sh` в этом хосте невозможен — uv/pm-хранилища под ACL):

```
E=/home/hermes/.hermes/installs/019d0d114d22b7e6/test-environment/gen-8aed6c9fd60a4020be91911d88598c44/venv/bin/python3
HERMES_PYTHON=$E scripts/run_tests.sh <paths>
```

## 4. Регрессия — смежные пути

| Набор | Итог |
|---|---|
| `test_kanban_wake_permanent_refusal`, `test_kanban_closed_card_wake` (+`_seams`), `test_kanban_notifier`, `test_kanban_wake_scope`, `test_wake_admitted_before_drain`, `test_kanban_notifier_wake_only_ordering`, `test_kanban_owner_mirror_notifier` | **100 passed / 0 failed** |
| `test_completion_delivery`, `test_completion_owner_retry`, `test_completion_missing_origin`, `test_session_local_route`, `test_unviewed_completion_notes`, `test_internal_wake_never_interrupts`, `test_automation_wake_route`, `test_background_process_notifications` | **132 passed / 2 failed** |
| `test_local_chat_delivery`, `test_wake_delivery` | падают и **на не изменённых источниках** |

Все падения — среда, не код: `PermissionError: bind 127.0.0.1:0` (сеть запрещена) и
`home_io_guard: TEST BUG … .git/worktrees/t_41dd43ff/hermes-update-pull` (ACL этого worktree).
Проверено откатом исправления: те же 2 теста `test_session_local_route` и 3 теста
`test_wake_delivery` падают идентично на `HEAD` — стоимость окружения, не регрессия.

Линт: `ruff check` по 5 изменённым файлам — **All checks passed**.

## 5. Что осталось (вне полномочий карточки)

- **Живой прогон на шлюзе** (перезапуск на этой ревизии и наблюдение
  `grep -c 'wake deferred' gateway.log`) — это перезапуск живого шлюза, полномочие оркестратора;
  без него подтверждена только контрактная сторона (тесты + RED/GREEN), не видимость на экране.
- Коммит в ветку: `.git` worktree закрыт ACL; изменения в рабочем дереве и в
  `evidence/t_41dd43ff/fix.patch`.

## Приёмка

- [x] `field`/`detail`/`reason` отказа `session_local_recovery` доезжают до `WakeNotAccepted`
- [x] `receipt_missing` даёт **одну** строку `wake refused` и не повторяется на следующем тике
- [x] RED на текущем коде: повтор ≥2 раз (3 падения на `HEAD`)
- [x] решение по `local`-подписке: bounded fail, подписка сохраняется, вечный rewind убран
- [!] живой прогон шлюза — `manual_review` / оркестратор (перезапуск живого процесса)
