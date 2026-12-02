# Независимая ревизия t_b0433326 — доставка итоговых артефактов в Telegram владельца

**Объект:** `wt/t_01ca29df` @ `741869f93e8` (база `307a711dbe1ac`), три файла:
`gateway/kanban_owner_mirror.py`, `gateway/kanban_watchers.py`, `gateway/kanban_watchers_notifier.py`.
**Метод:** чтение diff, прогоны тестов, прямые пробы на реальном коде и реальной `kanban.db`,
replay 44 живых desktop-карточек через новый mirror, mutation-тест.
**Не правил ничего**: все новые файлы — только в `evidence/` этой карточки.

## Вердикт: нужны правки (revision_required)

Один блокер: правка включает зеркало на desktop-пути, но не наследует гейт служебных
расширений на этом пути — скрипты, логи и json поедут в Telegram владельца.

---

## Подтверждено (критерии выполнены)

**К1. Адрес владельца не хардкод.** `owner_telegram_chat_ids()` читает запись `role: owner`
из `dashboard-users.jsonl` (корневой инсталл, потом профильный). Живой прогон:
`['125805788']`; `owner_identity_stamps()` = `{125805788, basic:yury, cron-owner, person/yury,
tg:125805788, uid:1001}`. В коде три файлов правки единственное вхождение `125805788` —
докстринг. Признак минимален и назван явно (`role == "owner"`).

**К2 (в основном). Дедуп по получателю, а не по платформе.** `owner_telegram_subscription_chats`
фильтрует подписки через `subscription_is_owner` по owner-stamps. Живые данные: 83 telegram-подписки,
у 67 владелец, у `320318064`/`449439313` — нет. Проба с чужой подпиской на карточке →
`owner-mirror:delivered`, файл ушёл владельцу. Проба «источник подтвердил вложение» (`delivered:1`)
→ mirror молчит, второй копии нет.

**К3 (частично). Провалы попадают в журнал.** `SendResult(success=False)` больше не считается
доставкой: `_deliver_kanban_artifacts` возвращает `delivered:n` / `unconfirmed:failed/n` /
`refused:reason` / `no-artifacts`, и mirror журналирует `skipped:*` / `failed:*` строкой в
`notify-delivery.jsonl` + `delivery-journal.log`. 17 живых строк `owner-mirror:delivered` с
корректными `task_id`/`chat_id`.

**К5. Регрессий для telegram-карточек и обычных уведомлений нет.** Карточка с telegram-подпиской
получает одну копию (mirror снимается по `already_mirrored`/дедупу); ветка `review_requested` и
текстовые пинги не изменены. Мутация `confirmed`-ветки не ломает остальные тесты.

**Гейт в проекте не тронут.** `_policy_artifact_payload`, `owner_delivery_policy`,
`session_local.py` диффом не затронуты; `evidence/probe_c4_extension_gate.py` на ветке:
4 кандидата → `["report.html"]`.

---

## Замечания

### Б1 (блокер). Зеркало обходит гейт служебных расширений на desktop-пути

`OwnerDeliveryConfig.platforms = ("telegram",)`, проба: `covers('local') is False`,
`covers('desktop') is False`. Поэтому на `local`-подписке `policy_active=False`,
`_policy_artifact_payload` не вызывается, и в mirror уходит **сырой** payload. Mirror своего гейта
расширений не имеет — только `filter_local_delivery_paths` (это ACL-фильтр путей, не типы файлов).

Replay 44 реальных завершённых desktop-карточек (артефакты и task_id из живой `kanban.db`,
identity реальная, `owner_telegram_chat_ids()` = `['125805788']`):

```
cards: 44 | файлов к владельцу: 115 | из них вне whitelist: 89 | карточек затронуто: 44/44
t_b2a89d5a -> REPORT.md, document-quality.SKILL.md.patch, redpolitika_gate.py.patch, fp-after.json
t_c619c795 -> INDEX.md, library.md, build_index.py
t_3b26cf75 -> fix.patch, PROGRESS.md
t_5f53d278 -> ops-timers-modes.py, README.md
t_e24ad6c7 -> VERDICT-*.md, rv4-reviewer-*.log
```

Статистика по 800 последним completed: `.md` 770, `.json` 283, `.py` 201, `.log` 104 — то есть
поток служебных файлов не редкий случай. Ни один из них не помечен `final: true`
(`('off','plain'): 98`, `('on','plain'): 27`), то есть штатный гейт их и должен отсекать.

Это ровно правило владельца, которое формулирует `_policy_artifact_payload`:
«без джсонов, промежуточных скриптов на питоне». Правка не «затронула» гейт в коде, но
**отменила его действие** на том самом пути, который она включает, — а включается он именно
сейчас, для каждой desktop-карточки.

Сейчас в живом журнале ущерба нет (`0` из 17 delivered-строк с off-whitelist артефактами), но это
потому, что зеркало заработало только 02.12 на probe-карточках. Первая же настоящая desktop-карточка
с артефактами отправит владельцу `.py`/`.json`/`.log`.

**Минимальное исправление:** в `_mirror_artifacts_to_owner` пропускать payload через тот же гейт,
что и telegram-путь, вне зависимости от `policy_active`
(напр. `_policy_artifact_payload(task_id, "telegram", chat_id, payload, self.owner_policy.artifact_extensions)`),
либо применить `deliverable_artifacts(...)` внутри `mirror_final_artifacts` перед отправкой.
Плюс тест: desktop-карточка с `report.html`+`tool.py`+`data.json` → у владельца только `report.html`,
а подавленные записаны как `service:extension:<ext>`.

Замечание к доказательству автора: тест
`test_the_mirror_never_sends_more_than_the_source_channel_was_given` подменяет
`_policy_artifact_payload` и `covers` заглушками, поэтому он проверяет «что передали», а не то,
что при `local`-платформе гейт вообще применяется. Настоящая конфигурация (`platforms: [telegram]`)
этим тестом не покрыта.

### Ж1 (желательно). Владелец с собственной подпиской не получает спасения при сбое загрузки

Если owner-подписка на карточке есть (40 из 44 живых карточек) и её загрузка провалилась,
mirror снимается по `owner_telegram_subscription_chats` ещё до чтения исхода:

```
outcome='unconfirmed:1/1; report.html: upload failed' -> 'owner-mirror:skipped:telegram-subscription-exists'
outcome='error:adapter exploded'                      -> 'owner-mirror:skipped:telegram-subscription-exists'
```

То есть страховочная сеть молчит именно тогда, когда она нужна: дедуп проверяет **наличие
подписки**, а не **подтверждённую доставку** по ней. Строка в журнале есть (критерий 3 формально
выполнен), но файл владельцу не уходит. Минимальное исправление: учитывать исход — пропускать
дедуп, когда `source_attachment_outcome` начинается с `unconfirmed:`/`error:`, и слать копию.

### Ж2 (желательно). Отсечение путём ACL-фильтра не журналируется

`_deliver_kanban_artifacts` при пустом результате `filter_local_delivery_paths` возвращает
`"no-artifacts"` — то же значение, что «файлов не было». Проба (`/etc/hostname` вне корней доставки):

```
filter kept: []  | outcome: no-artifacts | adapter calls: 0
delivery-journal.log -> (no file) | notify-delivery.jsonl -> (no file)
```

Файл выброшен политикой безопасности, а в журналах об этом ничего; mirror видит `no-artifacts` и
тоже молчит. Это единственный найденный путь, где причина пропажи не сохраняется. Минимальное
исправление: отдельный исход `refused:path-not-deliverable:<n>` с записью в журнал.

### Ж3 (желательно). В подписи картинки нет id карточки (критерий 6 частично)

Документы подписаны правильно: `send_document(..., caption="Итоговый артефакт карточки t_probe0002 —
Инфографика СНО")`. Но для чисто-картиночной карточки:

```
images sent as: [('file:///.../infographic.png', '')]
```

`send_multiple_images` вызывается с пустой подписью (`[({" ", ""})` в `_deliver_kanban_artifacts`
и `(f"file://{quote(p)}", "")` в mirror) — id карточки в подписи отсутствует. Минимальное
исправление: передавать тот же `caption` в `send_multiple_images` (в Telegram это подпись к
медиагруппе).

### Ж4 (желательно). `refused:` трактуется как «канал доставил»

`confirmed = outcome.startswith(("delivered:", "refused:"))`. Отказ «получатель не привязан к
карточке» относится к *тому* получателю; владелец при этом не получает ничего:

```
outcome='refused:recipient-not-on-card; materials-not-shared' -> mirror None, sent=[]
```

Если единственная подписка — коллега, владелец остаётся без копии. Минимальное исправление: не
считать `refused:` подтверждением для владельческого зеркала (отказ — это отсутствие доставки).

### Н1 (нит). Ветка `refused:` не покрыта тестами

Мутация `startswith(("delivered:", "refused:"))` → `startswith(("delivered:",))` в копии дерева:
`26 passed`. Ни один тест не падает, т.е. различие между «отказано» и «доставлено» не зафиксировано.

---

## Тесты и пробы (все прогоны — в этом дереве, `.venv` из живого инсталлятора)

- `test_kanban_owner_mirror.py` + `_notifier.py` + `test_kanban_artifact_recipient.py` +
  `test_owner_delivery_policy.py` → **89 passed** (16.9 s), трижды, без flaky.
- **RED на базе `307a711dbe1ac`**: те же два mirror-файла на дереве базы → **7 failed**
  (`test_desktop_card_delivers_the_file_to_the_owner_telegram`, `test_a_telegram_card_gets_exactly_one_copy`,
  `test_a_failed_mirror_lands_in_the_journal_with_its_reason`,
  `test_the_mirror_never_sends_more_than_the_source_channel_was_given`,
  `test_a_desktop_card_on_a_multiplex_host_reaches_the_owner_telegram`,
  `test_a_local_channel_that_cannot_attach_still_sends_the_file_to_the_owner`,
  `test_a_local_channel_that_confirms_the_attachment_gets_no_second_copy`).
- `evidence/probe_c4_extension_gate.py` → `["report.html"]` из четырёх кандидатов.
- `evidence/probe_real_resolver.py` → `send_document("125805788", ".../report.html",
  "Итоговый артефакт карточки t_probe0002 — …")`, журнал `owner-mirror:delivered:1_artifact(s)`.
- Новые пробы ревизора: `reviewer_probe_ext_gate_both.py` (гейт на базе и на ветке — одинаково
  пропускает 4 файла), `reviewer_probe_replay_real_dedup.py` (44 карточки, 115/89/44),
  `reviewer_probe_owner_sub_upload_fail.py` (Ж1), `reviewer_probe_filter_drop.py` (Ж2),
  `reviewer_probe_image_caption.py` (Ж3), `reviewer_probe_refused_outcome.py` (Ж4),
  `reviewer_probe_final_flag.py` (ни один off-whitelist файл не помечен `final`),
  `reviewer_probe_dedup_engage.py` / `_crosscheck.py` (карточек с telegram+local подписками — 0),
  `reviewer_probe_live_journal_stats.py` (`no-owner-telegram-address` 86, последняя 2026-12-01T10:41Z —
  корень уже снят; `telegram-adapter-unavailable` 42, последняя 2026-12-02T02:13Z).

## Ограничения ревизии

- Живой шлюз на диске — `307a711dbe1ac`; ревизия проверяет **ревизию**, а не живой процесс.
  Слияние, рестарт и живая приёмка остаются за оркестратором (`card-tree-guard` и ночной запрет).
- Пробы mirror используют реальные identity/stamps и реальную `kanban.db`, но транспорт Telegram —
  записывающий дублёр: факт «Telegram API принял файл» этой ревизией не проверяется.
- `LocalSessionAdapter` (`t_3829933f`) не тронут диффом; его поведение отдельно не перепроверялось.
