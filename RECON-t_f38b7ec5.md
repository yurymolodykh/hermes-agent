# Разведка t_f38b7ec5 — признак владельческой подписки и маршрут доставки артефактов

Снято: 2026-12-02 ~06:18 MSK (03:18Z) по живому коду `/home/hermes/.hermes/hermes-agent`
(HEAD `307a711dbe1ac`) и живой БД `/home/hermes/.hermes/kanban.db` (read-only).
Код не менялся. Дерево карточки `wt/t_f38b7ec5` = scratch-каталог
`/home/hermes/.hermes/kanban/workspaces/t_01ca29df`.

---

## 1. Как сейчас идёт доставка (по шагам)

### 1.1 Выбор подписок
1. `gateway/kanban_watchers.py:111` — тик нотификатора вызывает `_notifier_collect(...)`
   → `_Collector.collect()` (`kanban_watchers_notifier.py:508`).
2. `_Collector.__init__` (`:481-506`) считает объединение профилей, «принадлежащих» этому шлюзу:
   `self.notifier_profiles = {notifier_profile} | set(runner._profile_adapters)`
   (+ профили из `config.profile_routes` при `multiplex_profiles`), и
   `self.include_unowned = runner._owns_kanban_dispatcher_lock()`.
   `active_platforms` = объединение платформ первичной и профильных карт адаптеров.
3. `_Collector.collect_board(slug)` (`:728`) → `_kbn().list_notify_subs(conn,
   notifier_profiles=…, include_unowned=…)`
   (`hermes_cli/kanban_db_notify.py:239`) — `SELECT * FROM kanban_notify_subs`
   с фильтром `notifier_profile IN (…) OR (IS NULL/'' при include_unowned)`.
   Ключ подписки: `(task_id, platform, chat_id, thread_id)` (PRIMARY KEY).
4. На каждую подписку `_claim_for_sub` (`:633`): `owner_profile = sub["notifier_profile"]`,
   затем двойная проверка маршрута `_adapter_for_subscription(runner, Platform(platform), sub,
   owner_profile)` (`:348`) — если `None`, подписка молча пропускается
   (`_warn_anchorless_thread_sub_once`); затем `claim_unseen_events_for_sub(... kinds=TERMINAL_KINDS)`.
5. Доставка — `_KanbanNotification.deliver()` (`:1257`): повторный `_adapter_for_subscription`,
   затем `_send_pings()` → `_send_event()`.

**Список получателей** отдельно не формируется: получатель — это ровно `sub["chat_id"]`/`sub["thread_id"]`
одной строки `kanban_notify_subs`, платформа — `sub["platform"]`. Ветвление по платформе
делается один раз: `self.plat = self.platform_cls(self.platform_str)`.

### 1.2 Ветка артефактов
6. `_send_event` (`:1137`) для `completed`/`review_requested`:
   - при `self.policy_active` (owner-policy покрывает платформу, т.е. только `telegram`)
     payload сужается `_policy_artifact_payload(...)` (`:409`): остаются только расширения из
     `owner_delivery_policy.artifact_extensions` (+ помеченные `final`), подавленные пишутся
     в **suppression**-журнал причиной `service:extension:<ext>`;
   - `await self.runner._deliver_kanban_artifacts(adapter=…, chat_id=sub["chat_id"], …)` →
     `gateway/kanban_watchers.py:152`.
7. `_deliver_kanban_artifacts` (`kanban_watchers.py:152-259`) — **общий** путь для обеих платформ:
   - источники путей: `event_payload["artifacts"]` → `event_payload["summary"]` → `task.result`;
   - `BasePlatformAdapter.filter_local_delivery_paths(paths, subject=recipient)` — per-person копия;
   - `kanban_delivery.verdict_for(recipient, card)` → отказ = строка в `notify-delivery.jsonl`;
   - картинки → `send_multiple_images`, видео → `send_video`, прочее → **`adapter.send_document(...)`
     (`:248`)**.
8. Для подписки `platform=local` адаптер — `LocalSessionAdapter`
   (`gateway/session_local.py:21`), у него своего `send_document` нет → наследуется заглушка
   `BasePlatformAdapter.send_document` (`gateway/platforms/base.py:3238`) →
   `_send_media_fallback_notice` (`base.py:3115`), которая пишет в лог
   `WARNING … [Local] send_document fallback: native file send unavailable for <path>` и
   **отдаёт в чат только текстовое уведомление**; файла в десктоп-чате нет.
   (Живые примеры: `profiles/01-orchestrator/logs/agent.log` строки 7165, 7281, 7310-7312 от 06:05–06:08 MSK.)
9. Шов-компенсатор — `_mirror_artifacts_to_owner` (`kanban_watchers_notifier.py:1198`):
   только для `ev.kind == "completed"` и непустого payload вызывается
   `kanban_owner_mirror.mirror_final_artifacts(...)` (`kanban_owner_mirror.py:268`).
   Порядок проверок:
   - `adapter_can_attach_files(source_adapter)` (:142) — если у источника есть свой `send_document`,
     зеркало не нужно → `None` (без строки в журнале);
   - `_artifact_paths(payload)` пусто → `None`;
   - `has_telegram_subscription(board, task_id)` (:161) → `owner-mirror:skipped:telegram-subscription-exists`;
   - `already_mirrored(task_id)` (:182) → `…:already-mirrored`;
   - `owner_telegram_chat_id()` (:103) пусто → `…:no-owner-telegram-address`;
   - `_telegram_adapter(runner)` (:251) `None` → **`…:telegram-adapter-unavailable`** ← текущий живой отказ;
   - `filter_local_delivery_paths` пусто → `…:no-deliverable-path`;
   - иначе `adapter.send_document(chat_id=owner_id, file_path=path, caption=…)` по каждому файлу,
     итог `owner-mirror:delivered:<n>_artifact(s)` / `owner-mirror:failed:<n>/<m>…`.

### 1.3 Где теряется платформа
- Сама платформа на шагах 7-8 **не теряется**: `platform_str` берётся из адаптера
  (`kanban_watchers.py:170`) и пишется в `notify-delivery.jsonl` (`platform: "local"`,
  `chat_id: "local-<hash>"`, `verdict: delivered` — так и есть в живом журнале).
- Теряется она в **зеркале**: `mirror_final_artifacts` получает `source_platform`, но использует его
  только в тексте log-строки (`:295`, `:371-372`). Журнальная строка `_record` (`:229-248`)
  жёстко пишет `platform="telegram"`, `chat_id=""` — то есть по строке нельзя понять, что файл
  пришёл с **desktop/local** подписки и что адресат не определён. Живой `delivery-journal.log`:
  10 строк, все `{"platform":"telegram","chat_id":"","reason":"owner-mirror:skipped:telegram-adapter-unavailable"}`.
- Вторая потеря — в отборе кандидатов на транспорт: живой `_telegram_adapter(runner)`
  (`:251-265`) смотрит только `runner.adapters` и `runner._authorization_adapter(TELEGRAM, None)`.
  При `gateway.multiplex_profiles: true` и шлюзе, запущенном профилем `default` (у него нет
  `TELEGRAM_BOT_TOKEN`), обе карты пусты: бот живёт в
  `runner._profile_adapters["01-orchestrator"][Platform.TELEGRAM]`, но профиль подписки
  (`sub["notifier_profile"] = "01-orchestrator"`) в резолвер не передаётся. Отсюда
  `telegram-adapter-unavailable` на каждой десктопной карточке.

---

## 2. Схема и данные `kanban_notify_subs`

```
CREATE TABLE kanban_notify_subs (
    task_id TEXT NOT NULL, platform TEXT NOT NULL, chat_id TEXT NOT NULL,
    thread_id TEXT NOT NULL DEFAULT '', user_id TEXT, user_id_alt TEXT, chat_type TEXT,
    notifier_profile TEXT, delivery_mode TEXT NOT NULL DEFAULT 'notify',
    delivery_metadata TEXT, created_at INTEGER NOT NULL,
    last_event_id INTEGER NOT NULL DEFAULT 0, last_ping_event_id INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (task_id, platform, chat_id, thread_id))
```
Индексы: `sqlite_autoindex_…(task_id, platform, chat_id, thread_id)`, `idx_notify_task(task_id)`.
**Поля роли/владельца в таблице НЕТ.** Есть только `user_id`/`user_id_alt` (идентификатор
отправителя на платформе) и `notifier_profile` (какой профиль-нотификатор обслуживает строку).

Живой срез (2026-12-02 03:18Z, 162 строки):

| platform | user_id | строк | notifier_profile | chat_type | delivery_mode |
|---|---|---|---|---|---|
| local | `uid:1001` | **80** | `01-orchestrator` | dm | notify+wake |
| telegram | `125805788` | **67** | `01-orchestrator` | dm | notify+wake |
| telegram | `449439313` | 11 | `01-orchestrator` | dm | notify+wake |
| telegram | `320318064` | 4 | `01-orchestrator` | dm | notify+wake |

Примеры строк (как есть):

```json
{"task_id":"t_96f623ee","platform":"local",
 "chat_id":"local-a58ad36f699795be0b695ef6e684e204c5d4b7c7dc088155418a2092395b6914",
 "thread_id":"","user_id":"uid:1001","user_id_alt":null,"chat_type":"dm",
 "notifier_profile":"01-orchestrator","delivery_mode":"notify+wake",
 "delivery_metadata":{"chat_type":"dm"},"created_at":1796180673,"last_event_id":105777}
{"task_id":"t_f38b7ec5","platform":"telegram","chat_id":"125805788","thread_id":"",
 "user_id":"125805788","chat_type":"dm","notifier_profile":"01-orchestrator",
 "delivery_mode":"notify+wake","created_at":1796180509,"last_event_id":105750}
```

`delivery_metadata` сейчас только `{"chat_type":"dm"}` (156 строк) либо `NULL` (6 строк);
`thread_id` у всех `''`. У `local`-подписок `chat_id` — не `uid`, а `local-<sha256-хэш сессии>`
(уникальных 9+ значений), поэтому владельца по `chat_id` определить нельзя — только по `user_id`.

Расхождение с текстом карточки: там «21 подписка platform=local uid:1001 против 63 телеграм».
Сегодня в БД **80 local / 82 telegram** (из них 67 — владелец). Карточка писалась на более
раннем срезе; выводы от роста чисел не меняются, но цифры в отчётах надо брать живые.

---

## 3. Существующий признак владельца — есть, и работать можно уже с ним

### 3.1 Единственный авторитетный источник личности
`/home/hermes/.hermes/dashboard-users.jsonl` (путь из *корневого* `config.yaml`
`dashboard.basic_auth.users_file`), запись с `"role": "owner"`:

```json
{"login":"yury","role":"owner","telegram_id":"125805788","disabled":false,
 "aliases":["yury.molodykh"],"email":"yury.molodykh@hermes.upgreat.one"}
```
Читается это уже сегодня: `gateway/kanban_owner_mirror.py:103 owner_telegram_chat_id()` →
кандидаты `owner_users_file_candidates()` (`:67`, сначала корневой установ, потом профильный
`users.jsonl`) → первая неотключённая запись `role == "owner"` с непустым `telegram_id`.
**Проверено живьём**: `owner_telegram_chat_id()` → `"125805788"`.

### 3.2 Штатный матчер «это владелец»
- `gateway/owner_identity.py:19 host_owner_subject()` → `"uid:1001"` (Linux; на Windows `sid:<SID>`);
- `gateway/owner_identity.py:144 is_host_owner(subject)` — истинно для
  `uid:1001`, `125805788`, `cron-owner`, `person/yury`, `basic:yury`, `tg:125805788`;
  ложно для `449439313`, `320318064`, `uid:1002`, `""`, `None` (проверено запуском);
- `hermes_acl_scope.owner_stamps("uid:1001")` →
  `['uid:1001','person/yury','cron-owner','125805788','basic:yury','tg:125805788']`,
  для `449439313` → `['449439313']`. Источник — реестр привязок
  `/home/hermes/.hermes/acl/profile-bindings.json`.

### 3.3 Применимость к подписям (проверено SQL-проходом)
Признак = пересечение `{sub.chat_id, sub.user_id}` с `owner_stamps(host_owner_subject())`:

- `local` (80 строк): `user_id = "uid:1001"` → **все 80 владельческие**;
- `telegram`: 67 строк `chat_id=user_id=125805788` → владельческие; 15 строк —
  **чужие** (`449439313` ×11, `320318064` ×4).

Итого 147 из 162 подписок владельческие, 15 — других сотрудников.
Этот признак работает и без правки схемы, и после неё.

### 3.4 Конфиг-ключ с owner chat_id
Отдельного ключа `owner_chat_id` / `owner_telegram_id` в `config.yaml` **нет**.
`125805788` встречается в `config.yaml` только как значение в `openwebui_telegram_users`
(карта `<uuid OpenWebUI> → telegram id`), и владельцем эта карта не помечена — использовать её
как признак нельзя (это просто один из 14 адресов). Единственный корректный источник —
`role: owner` в users-файле (см. 3.1).

---

## 4. Формат `delivery-journal.log`

- Путь: `<HERMES_HOME>/logs/delivery-journal.log`, функция
  `gateway/owner_delivery_policy.py:296 delivery_log_path()`; при тике, привязанном к профилю,
  `HERMES_HOME` = профиль подписки → живой файл
  `/home/hermes/.hermes/profiles/01-orchestrator/logs/delivery-journal.log` (ротация `.1`, `.2.gz`).
- Писатель: `owner_delivery_policy.py:307 record_delivered()` — единственный, кто вообще пишет
  этот файл. Вызывают:
  1. `kanban_owner_mirror.py:241` (через `_record`) — строки `owner-mirror:*`;
  2. `kanban_watchers_notifier.py:449 _journal_offlist` — `delivered_despite_extension_list:<ext>`
     (диагностика обхода списка расширений).
- Формат: **одна JSON-строка на событие**, ровно шесть полей, других нет:
  ```json
  {"ts":"2026-12-02T01:03:50Z","task_id":"t_e24ad6c7","event_kind":"completed",
   "platform":"telegram","chat_id":"","reason":"owner-mirror:skipped:telegram-adapter-unavailable"}
  ```
  `ts` — UTC `%Y-%m-%dT%H:%M:%SZ`; `event_kind` — `completed`/`review_requested`;
  `platform`/`chat_id` — как передал вызывающий (`_record` зеркала передаёт `"telegram"`/`""`);
  `reason` — `owner-mirror:skipped:<причина>` | `owner-mirror:delivered:<n>_artifact(s)` |
  `owner-mirror:failed:<n>/<m>-artifact(s); <ошибки>` | `delivered_despite_extension_list:<ext>`.
  Ошибок записи не бросает — журнал не может сломать доставку.
- Живой срез: 10 строк, все `owner-mirror:skipped:telegram-adapter-unavailable` (последняя
  `2026-12-02T03:05:08Z t_3b26cf75`); в `.1` — 106 строк (102 `owner-mirror:skipped`, 4
  `delivered_despite_extension_list`).
- **Не путать** с двумя другими журналами:
  - `notify-delivery.jsonl` (`gateway/kanban_delivery.py:50 record_delivery`) — per-recipient
    handoff, 9 полей `ts, task_id, platform, chat_id, subject, event_kind, verdict, reason, artifacts`,
    `verdict ∈ delivered|refused|failed`. Живьём 613 строк.
  - `delivery-policy-suppressed.log` (`owner_delivery_policy.py:289 record_suppressed`) — то же
    6-полевое тело, но про подавленные события (в т.ч. `service:extension:<ext>`).

---

## 5. Ответы на вопросы карточки

**(а) Какой существующий признак использовать.** `owner_stamps(host_owner_subject())` из
`hermes_acl_scope` (над реестром `/home/hermes/.hermes/acl/profile-bindings.json`) ∩
`{sub["user_id"], sub["chat_id"]}`. Плюс адрес — `owner_telegram_chat_id()`
(`kanban_owner_mirror.py:103`, из `role: owner` в корневом `dashboard-users.jsonl`).
Обе части уже есть, проверены на живых данных; схему менять не нужно.

**(б) Если признака нет.** Он есть (`role: owner` + `owner_stamps`). Поле `role='owner'` в
`kanban_notify_subs` **не требуется** и было бы хуже: это денормализация личности в
подписке (миграция + рассинхрон при смене владельца). Минимальный вариант без схемы —
функция-предикат рядом с `has_telegram_subscription` в `kanban_owner_mirror.py`:
```python
def subscription_is_owner(sub: dict) -> bool:
    from hermes_acl_scope import owner_stamps
    from gateway.owner_identity import host_owner_subject
    owner = set(owner_stamps(host_owner_subject()))
    return bool({str(sub.get("user_id") or ""), str(sub.get("chat_id") or "")} - {""} & owner)
```
Если понадобится дешёвая проверка без чтения реестра на каждый тик — кэш
`owner_stamps(...)` на тик в `_Collector.__init__`. Конфиг-ключ `kanban.owner_mirror.chat_id`
— только как явный override; по умолчанию его быть не должно (личность не конфиг).

**(в) Точные функции/строки, которые будут меняться** (живое дерево `307a711dbe1ac`):

| файл:строка | что | зачем |
|---|---|---|
| `gateway/kanban_owner_mirror.py:251-265` | `_telegram_adapter(runner)` | передать профиль подписки в `_authorization_adapter(TELEGRAM, profile)`; сейчас `None` → пустая карта под multiplex |
| `gateway/kanban_owner_mirror.py:268-280` | `mirror_final_artifacts(...)` | новый kwarg `source_profile: Optional[str] = None` |
| `gateway/kanban_owner_mirror.py:229-248` | `_record(...)` | писать в журнал фактическую платформу-источник и реальный `chat_id` (сейчас хардкод `"telegram"`/`""`) |
| `gateway/kanban_watchers_notifier.py:1198-1218` | `_mirror_artifacts_to_owner` | передать `source_profile=self.sub_profile or None` (поле уже есть в `self.sub_profile`, `:918`) |
| `gateway/kanban_owner_mirror.py:161-179` | `has_telegram_subscription` (опционально) | сейчас «есть любая telegram-подписка» = повод НЕ зеркалить; для чужой подписки (449439313/320318064) это молча лишает владельца файла — решать через `subscription_is_owner(sub)` |
| `gateway/kanban_watchers_notifier.py:409-436` | `_policy_artifact_payload` (только чтение) | не меняется; границы роли запрещают трогать правило отсечения служебных расширений |

`LocalSessionAdapter` (`gateway/session_local.py`) и `BasePlatformAdapter.send_document`
(`base.py:3238`) **не трогаются** — по границам карточки.

Замечание: в ветке `wt/t_01ca29df` (карточка t_01ca29df, тот же каталог) уже лежит
реализация строк 251-280 и 1198-1218 этого списка (`_adapter_profile_candidates`,
`_telegram_adapter(runner, profile=None)`, `source_profile`). Живое дерево их ещё не содержит
(HEAD `307a711dbe1ac`, `_telegram_adapter` без параметра профиля). Правки этой карточки не
должны дублировать/конфликтовать — сначала слияние той ветки, либо правка поверх неё.

**(г) Формат записи `delivery-journal.log`** — см. § 4: одна JSON-строка,
ровно `{ts, task_id, event_kind, platform, chat_id, reason}`, `ts` в UTC
`%Y-%m-%dT%H:%M:%SZ`. Для успешного зеркала строка должна выглядеть так:
```json
{"ts":"2026-12-02T09:15:00Z","task_id":"t_xxxxxxx","event_kind":"completed",
 "platform":"telegram","chat_id":"125805788","reason":"owner-mirror:delivered:1_artifact(s)"}
```
(т.е. `chat_id` — реальный адрес, а платформа-источник фиксируется отдельно, если решено его
сохранять; расширять набор полей можно только согласованно с писателем `record_delivered`,
иначе читатели `.1` и `already_mirrored` разъедутся).

---

## 6. Что проверено инструментом (доказательства)

- `sqlite3`-проход по `kanban.db` (ro): схема, 162 строки, срез по platform/user_id/notifier_profile.
- `owner_telegram_chat_id()` → `"125805788"`; `is_host_owner` на 8 входах;
  `owner_stamps` на 3 входах (запуск из дерева карточки, `sys.path='.'`).
- `delivery-journal.log` (10 строк) и `.1` (106 строк) разобраны json-парсером; ключи ровно шесть.
- `notify-delivery.jsonl` (613 строк): `local/delivered/recipient-on-card` 471,
  `telegram/refused/owner-mirror:skipped:telegram-adapter-unavailable` 26,
  `…no-owner-telegram-address` 86 (историческая, уже мёртвая причина), `telegram/delivered/owner-mirror:delivered:*` 4.
- Живой `agent.log`: `[Local] send_document fallback` — 40 вхождений, последние 06:05–06:08 MSK.

## 7. Ограничения разведки

- Строки `platform=local` за вычетом 80 проверенных могли попасть в срез после 03:18Z — числа
  даны на момент снятия.
- Профильный `profiles/01-orchestrator/users.jsonl` тоже содержит `role: owner`
  (`telegram_id 125805788`), но кандидаты читаются корневым первым — поведение подтверждено.
- Карточка t_f38b7ec5 — только разведка: код не изменён, ветка `wt/t_f38b7ec5` пуста,
  `git status` в дереве карточки чист.
