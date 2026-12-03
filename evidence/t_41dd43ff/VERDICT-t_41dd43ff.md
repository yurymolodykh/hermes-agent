# t_41dd43ff — ВЕРДИКТ ревью (круг 1, линза «исполнение» после холодного чтения диффа)

Ревизия: worktree `wt/t_41dd43ff` поверх `93ce64132d724`; 5 файлов, **+194/−72**.
`git diff -- gateway/ tests/` → sha256 `5b3f7956fb86717b07f3256e3980f328711bbcea2ab0a05b98610c1486421cc4`
= `evidence/t_41dd43ff/fix.patch` побайтно. Оценка: **ПРИНЯТО** (с двумя неблокирующими замечаниями
и одним manual_review вне полномочий карточки).

## 1. Композиция дефекта воспроизведена живьём — не по словам отчёта

Проба `probe_composition_reviewer.py`: реальный `LocalSessionAdapter` (без handler, как в живом
шлюзе) + реальный тик нотификатора, **ни один отказ не подменён**.

| | база `93ce64132d724` | исправление |
|---|---|---|
| тик 1 | `wake deferred ... (reason=None field=None); claim rewound` | `wake refused ... field=no_message_handler; event consumed, subscription kept` |
| курсор | 1 → 1 (не сдвинулся) | 1 → **2** (событие потреблено) |
| тик 2 | **повтор** `wake deferred ... field=None` | строк нет |
| подписка | 1 | 1 (жива) |

Это ровно тот кадр из карточки (139 строк / 12 мин), и он воспроизведён на базе, а не заявлен.

## 2. Настоящий `receipt_missing` без monkeypatch

`probe_receipt_real_reviewer.py` — реальный пустой `SessionDB`, реальный `GatewayRunner`,
никаких подмен `restore_completion_route`:

- база: `restore_completion_route` вернул `None` (отказ подавлен) → `admit_route_wake` ушёл дальше;
- исправление: вернул `_ReceiptRefused(reason=storage_unavailable, field=receipt_missing)`,
  field ∈ `PERMANENT_REFUSAL_FIELDS`, и `admit_route_wake` его **бросил** вызывающему.

## 3. RED на чистой базе, GREEN на исправлении

Дерево базы `git archive 93ce64132d724` (без ловушек worktree), тот же тест-файл:

- база: **4 failed / 3 passed**;
- исправление: **7 passed / 0 failed**.

Заявление сдачи «3 failed на HEAD» занижено (фактически 4) — не влияет на вердикт, но в отчёте
число следует держать точным.

## 4. Регрессия: паритет база↔исправление на 7 смежных файлах

`test_automation_wake_route`, `test_completion_delivery`, `test_kanban_closed_card_wake`,
`test_kanban_closed_card_wake_seams`, `test_kanban_owner_mirror_notifier`,
`test_internal_wake_never_interrupts`, `test_wake_delivery`:

база **120 passed / 2 failed** = исправление **120 passed / 2 failed**, те же имена
(`test_deliver_wake_non_push_self_posts_raw_session_id`,
`test_deliver_wake_retries_429_then_succeeds` — `bind 127.0.0.1:0` запрещён политикой).
**Регрессии нет.** `test_internal_wake_never_interrupts` в worktree падает `home_io_guard` на
`.git/worktrees/.../hermes-update-pull`; на чистых деревьях обеих ревизий — 2 passed, то есть шум
окружения worktree, а не правки.

`ruff check` по 5 файлам — All checks passed.

## 5. Контрпроход: новая ветка не съедает то, что не должно

`probe_drain_not_permanent_reviewer.py`: `drain_gateway_runtime` в shutdown снимает
`set_message_handler(None)`, то есть на окно перезапуска адаптер одновременно draining И без
handler — ровно форма нового постоянного поля. Проверено, что порядок проверок спасает:

- draining + нет handler → `reason=runtime_draining`, `field=None`, **не** в
  `PERMANENT_REFUSAL_FIELDS` → rewind (событие переживает рестарт);
- не draining + нет handler → `field=no_message_handler` → bounded consume.

Это была главная опасность новой ветки; она закрыта.

## 6. Журнал отказа — читаемый, а не мёртвый канал

Реальная запись из пробы на диске `logs/delivery-policy-suppressed.log`:

```
{"ts":"2026-12-03T04:01:57Z","task_id":"t_adeb605b","event_kind":"wake",
 "platform":"local","chat_id":"local-a58ad36f","reason":"wake_refused:no_message_handler@local"}
```

Писатель и читатель (тот же журнал, что у `card_archived` и `service:extension:*`) — один файл,
одна схема строки.

## 7. Границы изменения по вызывающим `admit_route_wake`

Новый `raise` из `admit_route_wake` доходит до трёх вызывающих (`grep -rn admit_route_wake`:
`gateway/wake.py:184`, `gateway/run_goals.py:345`, `:518`, `gateway/session_cron.py:60`), и все
держат отказ: `wake.deliver_wake:186` конвертирует его в `WakeNotAccepted(reason/field/detail)`;
`session_cron.deliver_to_local_chat:76` ловит `RuntimeStoreError` и возвращает текст ошибки;
`run_goals:343` и `:518` — best-effort `except Exception` с логом. Ни один путь не превращает
отказ в неперехваченный трейсбек.

## 8. Замечания (не блокируют приёмку)

1. **`_wake_failed(..., check=...)` осиротел.** Единственный вызывающий с `check=` заменён на
   `_wake_refused()`; теперь параметр не передаёт никто (`grep 'check=('` → пусто). Это мёртвый
   параметр, а AGENTS.md такие не держит. Поведение не затронуто — снять при следующем касании файла.
2. **`.stop-reason.json` удалён в рабочем дереве, но не в патче.** Файл (маркер reclaim от
   `t_eba78a2c`, попал в HEAD через `wip(auto)`) удалён как побочный эффект диспетчера, не правки.
   `fix.patch` его не содержит — это правильно. Но приёмка «по `git diff` целиком» утащила бы
   удаление постороннего файла в коммит: применять патч, а не `git diff`, либо восстановить файл.
3. **Механизм «одна строка» заменил прежний «кап 12 попыток».** По карточке это и требовалось
   (одна строка, без повтора), решение задокументировано в докстринге. Плата: отказ
   `receipt_missing` больше не имеет окна терпения — единичное событие теряется на первом тике.
   Смягчено тем, что in-flight случай (`_CatchUpPending`, компрессионный catch-up) вынесен из
   постоянного набора явно, а подписка остаётся живой для последующих событий.

## 9. Не входило в полномочия карточки (manual_review)

Перезапуск живого шлюза на этой ревизии и `grep -c 'wake deferred' gateway.log` — полномочие
оркестратора. Контрактный и композиционный уровень доказаны прогонами выше; видимость на живом
процессе не заявляю как проверенную.

## 10. Закрытые долги прошлого круга

- Прошлый круг оставил **непроверенным** «те же тесты падают идентично на неизменённом HEAD»
  (HEAD-дерево в `/var/tmp` не запускалось). Закрыто: паритет снят на двух чистых деревьях
  (`git archive` базы и `git archive HEAD` + патч) — §4, числа совпадают поимённо.
- Вложение `VERIFICATION-t_41dd43ff.md` (id 1088) прошлый круг сам объявил побитым. Оно **не
  читается** (ACL: `Permission denied` на `kanban/attachments/t_41dd43ff/`), поэтому в вердикте не
  использовалось вообще; весь отчёт выше — по файлам дерева и собственным прогонам.
- Заявление сдачи «коммит не создан — `.git` закрыт ACL» подтверждено мной вживую:
  `git add -n` → `fatal: не удалось создать .../index.lock: Отказано в доступе`. Правка существует
  только в рабочем дереве и в `fix.patch`; коммит/публикация — вне полномочий карточки.


## Итог

Дефект закрыт на том уровне, на котором он существует: поле отказа доезжает из хранилища и из
адаптера до продюсера, постоянный отказ даёт **одну** строку, событие потребляется, подписка
живёт, переходный отказ и окно рестарта по-прежнему повторяются. Регрессии на смежных наборах
нет, RED на базе воспроизведён независимо.
