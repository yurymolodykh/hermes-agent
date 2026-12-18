# Отчёт карточки t_8fd24fa2 (продолжение t_c03cde04) — предпроверка доступа при постановке и запуске

Дата: 18.12.2026. Ветка `wt/t_c03cde04`, база `1e6a227a2032c012815c5f0a266905434514b997`.

## Что сделано

1. **Устойчивое хранение (схема канбана, `hermes_cli/kanban_db.py`).** В `SCHEMA_SQL`
   добавлены таблицы `kanban_identity_attestations` (аттестация инициатора) и
   `kanban_task_access_objects` (реестр обязательных объектов карточки). Обе —
   `CREATE TABLE IF NOT EXISTS`, поэтому существующие доски получают их при следующем
   открытии БД новым процессом; живые БД не правились вручную.
2. **Модуль предпроверки (`hermes_cli/kanban_access_preflight.py`).** Обёртка над чистым
   `hermes_acl.access_check.evaluate`: запись/чтение аттестации, реестр объектов,
   `preflight(conn, task_id, phase, ...)` → агрегированный вердикт по операции
   (`allow` / `deny` / `unknown` / `deferred` / `not_applicable`), ревизия политики —
   sha256 канонизированного раздела `acl` конфигурации, флаг `kanban.access_preflight`
   (по умолчанию ВЫКЛ).
3. **Граница подтверждённого запроса (`plugins/kanban/dashboard/plugin_api.py`).**
   `CreateTaskBody.access_objects` — реестр объектов карточки; аттестация пишется
   только из HTTP-обработчика создания по `request_identity_subject(request)`.
   `record_attestation` отказывает (PermissionError), когда активен контекст
   воркер-тура (`caller_subject()` непуст) или пуст субъект; `created_by` аттестацией
   не является.
4. **Штатные точки входа (`hermes_cli/kanban_db.py`, `hermes_cli/kanban_db_dispatch.py`).**
   - создание (`create_task`): при включённом флаге и переданных реестре/аттестации
     запись атомарно в той же транзакции, вердикт фазы `create` в событии
     `access_preflight`; `unknown`/`deny` → создание отклоняется (fail closed);
     при открытом предшественнике вердикт `deferred`;
   - запуск и повтор (`claim_task` — общий путь диспетчера и ручного запуска/повтора):
     вердикт фазы `dispatch` (без предшественников) или `post_parent` (с ними);
     `unknown`/`deny` → карточка паркуется `blocked`/`needs_input` с событием
     `access_preflight_refused`, исполнителю не выдаётся; карточка без реестра —
     `not_applicable`, путь не меняется;
   - диспетчер (`kanban_db_dispatch.py`): субъект исполнителя берётся из аттестации и
     экспортируется воркеру как `HERMES_SESSION_ACTOR_ID` (п. 10).
5. **Тесты.** `tests/test_kanban_access_preflight.py` — 18 тестов на изолированной БД:
   `not_applicable` без реестра (флаг вкл/выкл), `unknown` без/с просроченной
   аттестацией, при несовпадении субъекта и смене ревизии политики, `deny` при
   истёкшем/отозванном объекте, `allow` только при действующей аттестации и
   совпадающем субъекте, фаза `post_parent`, отказ записи аттестации из
   воркер-контекста, `created_by` ≠ аттестация, отсутствие откатa/создания при
   отказе, `deferred` при открытом предшественнике.
   Плюс ранее лежавший черновик `tests/test_kanban_access_check.py` — 14 тестов.

## Логи проверок (18.12.2026, рабочая копия)

```
scripts/run_card_tests.sh tests/test_kanban_access_check.py -q       → 14 passed
scripts/run_card_tests.sh tests/test_kanban_access_preflight.py -q   → 18 passed
scripts/run_card_tests.sh tests/plugins/test_kanban_dashboard_creator_subject.py -q → 2 passed
scripts/run_card_tests.sh tests/hermes_cli/test_kanban_block_kinds.py -q → 3 passed, 1 failed
    (test_dependency_block_with_open_parent_stays_parked_across_dispatch_tick — известный
     сбой базы, воспроизводится на HEAD 1e6a227a20 без изменений этой карточки)
```

Пять проверок pre-commit (вручную, п. 15):

```
$ just artifact-guard                                        → RC=0
$ python3 scripts/secret_scan.py -- $(git diff --cached --name-only) → секретов не найдено, RC=0
$ python3 scripts/secret_samples_check.py                    → цельных строк-образцов не найдено, RC=0
$ just ruff $(git diff --cached --name-only)                 → All checks passed!, RC=0
$ python3 scripts/import_guard.py --repo . --staged          → SAFE, RC=0
```

## Остаточный риск модели доверия (п. 13)

Воркер — кооперативный процесс той же учётной записи ОС с правом записи в файл БД
доски. Аттестация — это запись о том, кто/когда/по какому подтверждённому запросу
инициировал карточку и под какую ревизию политики; она не является криптографическим
доказательством против враждебного процесса, который пишет в общий SQLite напрямую
(отдельный ключ/HMAC не вводится — ключ был бы доступен тому же процессу). Защита
закрывает штатный путь: из CLI/воркер-контекста без подтверждённого запроса `allow`
недостижим, метаданные карточки (`created_by`) аттестацией не работают.

## manual_review

- Включение флага `kanban.access_preflight: true` в `config.yaml` на живой установке —
  после перезапуска процесса шлюза (новые таблицы создаются при открытии БД новым
  процессом). До включения флага живое поведение не меняется.
- Слияние ветки `wt/t_c03cde04` в живое дерево — за оркестратором (правило «принято = в
  живом дереве»).
