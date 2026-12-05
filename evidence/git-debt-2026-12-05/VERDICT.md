# Вердикт по 7 спорным веткам — git-debt 2026-12-05

Ветки-исходники: `origin/preserve/20261205/<имя>` на форке `yurymolodykh/hermes-agent`.
База сравнения: `origin/main` @ `2059e977e5c96fdf84e1e3da5c236b182280499f`.

Критерий вердикта — **по содержанию**: символы из подозрений в `main` не найдены, но
функциональность каждой ветки проверена под другим именем (`git grep -w <символ> main`
найдёт эквивалент) либо ветка явно брошена в пользу уже-слитого канонического фикса.

## Итоговая таблица

| Ветка | Вердикт | Доказательство (команда → вывод) |
|---|---|---|
| `wt/t_bff87eaa` | **уже в main** | `git grep -w _bare_platform_id origin/main` → нет (exit 1); но `git show origin/main:hermes_acl_scope.py \| grep -n "_platform_id_forms"` → `def _platform_id_forms` встроена в `owner_stamps` (строки 269–275): та же свёртка `tg:<id>`↔bare-id только для телеграма и только для цифровых. `_acl_rows`/`_sub_count` в ветке нет (`git grep -n _acl_rows origin/preserve/20261205/wt/t_bff87eaa` → exit 1). Прирост строк (`git diff --numstat main...branch -- hermes_acl_scope.py` → `27 0`) — это ранняя версия уже-слитой логики. |
| `wt/t_942578a3` | **уже в main** | `git grep -w _acl_rows origin/main` → нет; но `git show origin/main:hermes_acl/policy.py \| grep -n "def _acl_net_rows"` → `63:def _acl_net_rows()` (тот же root-inherit для `net_allow`) и `178:def _hermes_infra_roots()` + `_HERMES_INFRA`. `_sub_count` — только в общем тесте `tests/gateway/test_kanban_wake_permanent_refusal.py`, не продакшн. `git diff --numstat main...branch -- hermes_acl/policy.py` → `185 10` (вся суть присутствует в main под именами `_acl_net_rows`/`_hermes_infra_roots`). |
| `wt/t_200b0d37` | **уже в main** | `git grep -w _classify_kanban_message origin/main` → нет; но `git show origin/main:gateway/owner_delivery_policy.py \| grep -n "def classify_kanban_event"` → `262:def classify_kanban_event` (тот же набор решений blocked/block_loop/status/gave_up/completed); `git show origin/main:cron/scheduler.py \| grep -n "_is_routine_digest_job"` → `3069:def _is_routine_digest_job` + гейт в `_save_compose_deliver` (3146); `git show origin/main:gateway/kanban_watchers_notifier.py \| grep -n "_session_origin_chat"` → `492` + `foreign_recipient`. `git diff --numstat main...branch -- gateway/owner_delivery_policy.py` → `439 31` — ранняя редакция слитой фичи. |
| `wt/t_30a77820` | **уже в main** | `git cherry -v origin/main origin/preserve/20261205/wt/t_30a77820` → `- ab3d91a2 … receipt refusal`, `- c2168a5a … refusal's own traceback` (знак `-` = коммит уже в main); верхушка `25ceb29b` — `+` только `docs: PROGRESS` (45 строк PROGRESS.md). `git show origin/main:gateway/kanban_watchers_notifier.py \| grep -n "_wake_refused"` → `1083: async def _wake_refused` с `field=… detail=…`; `git show origin/main:gateway/session_local_recovery.py \| grep -n "field="` → `53,63,208` (`_ReceiptRefused(field=…)`). |
| `wt/t_0cf9f5f7` | **уже в main** | `git grep -w _terminal_profile_refused origin/main` → нет; но `git show origin/main:hermes_cli/web_routers/webapp.py \| grep -n "_ticket_principal_may_open"` → `47:def _ticket_principal_may_open` и `92:def _host_terminal_profile_matches`; `125: host_terminal_ws` гейтит профиль через `_host_terminal_profile_matches` + `_require_profile_for_principal` (минт-маршрут) → тот же security-гейт «чужой профиль → ws.close(4403)». `git diff --numstat main...branch -- hermes_cli/web_routers/webapp.py` → `41 1` (ранняя редакция слитой фичи). `.stop-reason.json` в диффе — runtime-штамп, не код. |
| `wt/t_7e82fbdc` | **уже в main** | Содержимо идентично `wt/t_0cf9f5f7`: `git diff origin/preserve/20261205/wt/t_0cf9f5f7 origin/preserve/20261205/wt/t_7e82fbdc -- hermes_cli/web_routers/webapp.py tests/hermes_cli/test_host_terminal_profile_gate.py` → пусто (идентично). Тот же `_terminal_profile_refused` → эквивалент `_host_terminal_profile_matches`/`_ticket_principal_may_open` в main. |
| `wt/t_0964b7dc` | **брошено** | верхушка `f641e305bcb` — `wip(t_0964b7dc): DRAFT alternate clamp - DO NOT MERGE, canonical fix is 0977d5c8ef43 (t_92056608)`. `git merge-base --is-ancestor 0977d5c8ef43 origin/main` → exit 0 (канонический фикс УЖЕ в main; влит через `2ef47c57da merge: … (wt/t_92056608, 0977d5c8ef43)`). `_is_restart_wait_refusal` в main нет (exit 1) — альтернативный DRAFT-подход брошен в пользу `0977d5c8ef43`, слитого отдельной карточкой t_92056608. |

## Детали по каждому символу подозрения

| Символ | В `main` (grep -w) | Что это было | Где эквивалент в `main` |
|---|---|---|---|
| `_bare_platform_id` | нет | свёртка `tg:<id>`→bare в `owner_stamps` | `_platform_id_forms` (hermes_acl_scope.py:287), вызов в `owner_stamps` (269) |
| `_acl_rows` | нет | root-inherit `acl.*` для `net_allow` | `_acl_net_rows` (hermes_acl/policy.py:63) |
| `_classify_kanban_message` | нет | классификатор kanban-событий | `classify_kanban_event` (owner_delivery_policy.py:262) |
| `_sub_count` | нет | только хелпер теста, не продакшн | `tests/gateway/test_kanban_wake_permanent_refusal.py` (общий тест) |
| `_terminal_profile_refused` | нет | гейт профиля host-terminal ws | `_host_terminal_profile_matches`/`_ticket_principal_may_open` (webapp.py:52,125) |
| `_is_restart_wait_refusal` | нет | DRAFT-альтернатива restart-клампа | канонический `0977d5c8ef43` (в main) + `owner_wait_seconds()`/`outside_restart_wait()` |

## Вывод

**Ни в одной из 7 веток нет реального невлитого кода.** 6 веток — ранние редакции функциональности,
которая уже живёт в `main` под другими именами (`уже в main`); `wt/t_0964b7dc` — явно брошенный
DRAFT («DO NOT MERGE»), чей канонический фикс `0977d5c8ef43` уже в `main` (`брошено`).

## Методика

Для каждой ветки выполнены три инструмента над `origin/main` @ `2059e977e5c`:
- `git cherry -v main origin/preserve/20261205/<ветка>` — какие коммиты эквивалентны в `main`;
- `git diff --numstat main...origin/preserve/20261205/<ветка>` — реальный прирост строк;
- `git grep -w <символ> main` — функциональность под другим именем.

Все выводы — сырой вывод инструментов, команды приведены в таблице.
