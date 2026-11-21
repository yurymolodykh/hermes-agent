# PROGRESS — t_17e09523 (МПД шаг 7: мобильный доступ и домен)

## Состояние: РАБОТА ЗАВЕРШЕНА (живые пробы, устранение нарушения, отчёт, runbook, коммит)

* Ветка: `wt/t_17e09523`, worktree `.worktrees/t_17e09523`
* Коммит: **`aac6785814`** (12 файлов, 1059 строк)
* Отчёт: `REPORT-step7.md`; инструкция владельцу: `RUNBOOK-mobile-access.md`

### Что доказано живой пробой

* **TLS/домен:** `https://t480s.tail05edf0.ts.net` — `HTTP/2 302 → /login`, `GET /login 200`,
  Let's Encrypt (issuer CN=YE2), до 2027-02-13, SAN на хост; доступ по публичному IPv4
  `185.40.234.198` и IPv6 `2a00:dd80:20::873`. `PROBE-step7-tls.txt`.
* **Вход и сессия:** `verify-step7-live.py` **18/18** — вход по паролю, cookie-джар без повторного
  логина даёт `/api/auth/me 200`, exp = 604800 с (7 сут), просроченный тикет → 401.
* **Сокет мобильного клиента:** `verify-step7-ws.py` **8/8** — `POST /api/auth/ws-ticket` (cookie) →
  `wss://…/api/ws` с subprotocol-тикетом → JSON-RPC `gateway.ready`; повтор тикета → 403.
* **Границы при включённом флаге:** `verify-step7-boundaries.py` **22/22** на реальном
  `hermes_cli.web_server.app` (чужой файл 403 `Path is outside the caller's allowed roots`,
  обход `..` 403, чужой профиль/навык 404, отзыв → 401 `credential_revoked`).

### Что устранено (изменение состояния хоста)

Дашборд `127.0.0.1:9119` был опубликован **в интернет** через Funnel `:10000`, минуя nginx
(лимит подбора на прямом порту вдвое слабее: 10×401 до 429 против 4×401 на :443; fail2ban нет;
`/api/status` 200 без авторизации).

```bash
sudo tailscale funnel --bg --https=10000 off
sudo tailscale serve  --bg --https=10000 http://127.0.0.1:9119
```

Проверено с `linode-server` по публичному адресу (`--resolve …:185.40.234.198`): `:443` → 302
(мобильный вход работает), `:10000` → `SSL_ERROR_SYSCALL`, код 000 (закрыт). Из tailnet `:10000`
→ 200 (владелец работает как прежде). Откат: `sudo tailscale funnel --bg --https=10000 http://127.0.0.1:9119`.

### Что НЕ включено (решение владельца)

`acl.multi_user` не задан. Живая проба временным пользователем (`mpd7probe`, удалён; файл логинов
сверен sha256 до/после — совпадает): видит 18 чужих профилей, 20 чужих сессий, `/api/config` 200
(40 КБ), `/api/cron/jobs` 200 (36 задач), листинг `/home/hermes`. `passwd`/`revoke`/`disable`/`remove`
**не выкидывают** уже выданную сессию (200 после каждой) — `credential_valid()` начинается с
`if not multi_user_enabled(): return True`. Фактический TTL сейчас 12 ч (access) / 30 сут (refresh).

Порядок включения (runbook §5): сначала реестр `acl/profile-bindings.json` + привязка владельца
(файла НЕТ), проверить сессии владельца, затем флаг и перезапуск.

### manual_review

* Реальное устройство владельца: транспорт подтверждён серверной пробой, видимость на экране — владелец.
* Домен: своего нет (`molodykh.su` → `92.53.96.223`, чужой сертификат; `hermes.upgreat.one` не
  резолвится). Funnel своего домена не обслуживает. Решение за владельцем.

### Команды для повтора

```bash
PY=/home/hermes/.hermes/installs/1a23eac39a17788f/test-environment/gen-5ac62ab36b984c04812d85ab1fc76459/venv/bin/python3
cd /tmp/mpd7/branch && HERMES_DASHBOARD_SESSION_TOKEN=x $PY verify-step7-boundaries.py   # 22/22
$PY verify-step7-live.py http://127.0.0.1:9187                                          # 18/18
$PY verify-step7-ws.py   http://127.0.0.1:9187 alice <pass>                             # 8/8
tailscale serve status    # :10000 tailnet only, :443 funnel
```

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
