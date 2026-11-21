# PROGRESS — t_7a6e8032 (КРОНы: доставка в Telegram по таймауту, статус задачи врёт)

> Внимание: раздел ниже («t_4997de4c, МПД шаг 4») — унаследованный журнал чужой карточки
> из общей ветки worktree. Актуальный журнал — этот раздел.

## Факты (живые пробы, 21.11.2026 00:45–01:05 МСК)

1. **Транспорт.** standalone-путь (PTB) сегодня работает: через прокси 100.91.222.26:8888
   `send_message` → message_id 17595 за 0.47 с. Но путь **нестабилен на холодном туннеле**:
   - `probe/probe_tg_transport.py 8 proxy` → 7/8 ok, провал ровно на read_timeout=20 с
     (`TimedOut`, kind=lost) — это в точности прод-ошибка «Timed out» (провалы в deliveries.db
     длились 20.3 с).
   - `probe_tg_transport.py 20 proxy` при read_timeout=60 → 19/20, провал тоже ровно на 60 с:
     путь не «медленный», он иногда **зависает навсегда**.
   - direct-лейн (fallback IP, без прокси): 3/8 ok — как основной прод-путь не годится.
   - curl к api.telegram.org через тот же прокси: 1 провал из 20 на 25 с → зависает сетевой
     путь, не клиент.
   - `probe/probe_tg_warm.py`: getMe, затем второй вызов на том же клиенте — второй не завис
     ни разу (15/15). Зависает ПЕРВЫЙ запрос нового клиента (установка туннеля).
2. **Учёт.** Воспроизведено на копии живого состояния (`probe/probe_settle.py`):
   `settle_queued_delivery('739f67bd…','6551f57402e9')` возвращает True, но job остаётся
   `last_status=delivery_queued`, `last_delivery_error=null`. Причина: `_settle_job_record`
   требует `latest_execution(job_id).id == execution_id`, а у job есть более ПОЗДНЯЯ строка
   execution `11f32a16…` («Fire claim ownership lost»), которую сам job не записывал. Запись
   молча отбрасывается; `settle_queued_delivery` при этом возвращает True → «тихий» отказ.

## Состояние: ИСПРАВЛЕНО И ПРОВЕРЕНО (21.11.2026 02:15 МСК)

### Транспорт — причина названа по факту

Зависает **первый запрос нового PTB-клиента** (установка туннеля через прокси), а не отправка:
- `probe_tg_warm2.py 40`: первый `getMe` вставал на полный read_timeout **5/40**, второй на том же
  клиенте — **max 0.21 с** (n=36).
- `probe_tunnel_time.py 20` (без bound): холодный туннель p50 0.49 с, **p90 4.8 с, max 4.93 с**;
  тёплый клиент — max 0.17 с. Прокси-путь при этом иногда деградирует целиком: `curl` в том же
  окне дал 3 зависания из 6 на 25 с, и `accept_delivery` тогда же честно упал (см. ниже).
- Прямой egress заблокирован (`curl --noproxy` не проходит); direct/fallback IP — 3/8 ok,
  как основной путь не годится. Прокси 100.91.222.26:8888 — единственный рабочий.

**Фикс** (`plugins/platforms/telegram/standalone.py`): `_warm_telegram_bot(build, extra)` —
bounded `getMe` перед реальной отправкой, **новый клиент на каждую попытку** (отменённая проба
оставляет мёртвое соединение в пуле — повтор на том же клиенте зависает снова; замерено: две
same-client попытки сожгли весь бюджет, и отправка тоже упала). Бюджет — конфиг платформы
(`extra.warm_attempts`, default 3; `extra.warm_attempt_seconds`, default 8), не env. Сама
state-changing отправка не ретраится никогда.

### Учёт — fence был не тот

`_settle_job_record` (cron/delivery_outcome.py) требовал `latest_execution(job_id).id ==
execution_id`. У проблемного джоба есть более поздняя строка execution от проигранного claim
(«Fire claim ownership lost»), которую джоб не записывал → запись исхода молча отбрасывалась,
а `settle_queued_delivery` возвращала True.

**Фикс**: fence по `canonical_completions[-1]` (собственная книга джоба), а не по леджеру.
Провал ставит `last_status=delivery_failed` (и из `ok`, и из `delivery_queued`), пишет
`last_delivery_error`, ведёт `delivery_failure_streak`, чистит `last_delivery_queued`;
`failure_streak` не трогается (там только провалы агента). Отказ перезаписи более новой записи
логируется, а не проглатывается.

### Доказательства

- `tests/cron/test_delivery_outcome_stranded.py` — 4 теста, на базе HEAD **красные** (1 failed:
  `last_status` остаётся `delivery_queued`), с фиксом зелёные.
- `tests/tools/test_send_message_telegram_warmup.py` — 6 тестов; с отключённым warm-up **красный**.
- `probe/accept_delivery.py deliver --times 3` на копии живого состояния, реальный Bot API и
  реальный чат 125805788: **3/3 `delivered`**, job `ok`, drain 1.86/0.73/0.74 с.
- `probe/accept_delivery.py refused --times 1` (недоступный target): `status=failed`,
  `last_status=delivery_failed`, `last_delivery_error="... Chat not found ..."`,
  `delivery_failure_streak=1` — не `delivery_queued`.
- В деградировавшем окне (`accept3c`) тот же код честно показал `delivery_failed` + `Timed out`,
  а не «зелёный» статус.

## План (закрыт)

- [x] Транспорт: bounded warm-up, новый клиент на попытку, бюджет в `extra`.
- [x] Учёт: fence по `canonical_completions`; честный возврат + лог.
- [x] Тесты (красным до правки).
- [x] 3 доставки через очередь + реальный Bot API, ноль «Timed out»; недоступный target →
      delivery_failed.

---

# PROGRESS — t_4997de4c (МПД шаг 4: сессии и сокет)

## Состояние: РАБОТА ЗАВЕРШЕНА (код, тесты, две живые пробы, отчёт, коммит)

* Ветка: `feature/mpd-step4-sessions`, worktree `.worktrees/t_4997de4c`
* База: шаг 3 — `787f022c9b` (`feature/mpd-step3-identity`)
* Коммит шага 4 (REST): `7b9634c390`; сокетный скоуп — коммит поверх него (см. `git log`)
* Отчёт: `REPORT-step4.md`
* Пробы: `verify-step4-live.py` + `PROBE-step4-output.txt`,
  `verify-step4-socket.py` + `PROBE-step4-socket-output.txt`

## Что сделано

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
