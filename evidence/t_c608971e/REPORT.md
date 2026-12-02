# t_c608971e — Регресс-прогон и контрольные проверки доставки артефактов

Исполнитель: 15-sre-qa. Дата прогона: 2026-12-02 07:20–07:50 MSK.
Проверяемая ревизия: `wt/t_01ca29df` @ `741869f93e8` (+ мои evidence-коммиты `d3ef1f688e4`, `89cbed86911a`; код `gateway/` и `tests/` в них не менялся — `git diff --quiet 741869f93e8 89cbed86911a -- gateway/ tests/` → идентично).
База для RED-сравнения: `307a711dbe1ac` (живая голова `feature/multiuser-access`).

## Вердикт: НЕ ПРИНЯТО — критерии 1, 2, 3, 5 пройдены, критерий 4 ПРОВАЛЕН на десктопных карточках

| # | Критерий | Статус | Доказательство |
|---|---|---|---|
| 1 | A: десктопная карточка с итоговым `.html` → файл приходит в Telegram владельцу | [x] | проба A, `owner-mirror:delivered:1_artifact(s)`, `send_document(125805788, …/sno-infographic.html)` |
| 2 | B: карточка из Telegram → ровно одна копия | [x] | проба B: 1 документ, ни одной строки `owner-mirror:delivered` |
| 3 | C: негатив → причина в журнале, тихой пропажи нет | [x] | проба C: `owner-mirror:failed:0/1-artifact(s); 125805788: card-c.html: bot was blocked by the user` + `[Telegram] kanban owner mirror FAILED` в stdout |
| 4 | D: служебные расширения по-прежнему НЕ доставляются (правило владельца, t_bb0b19fc) | **[!] ПРОВАЛ на десктопных карточках** | Telegram-карточка: гейт работает (`.py/.json/.md` → `suppressed`, файлов 0). Десктопная карточка: в Telegram ушли `side.py, side.json, side.md, side.sh, side.log, side.slice` — `owner-mirror:delivered:7_artifact(s)` |
| 5 | E: десктопный канал не сломан (t_3829933f не затронут) | [x] | проба E: текстовая нотификация доходит в `local`, файл владельцу доезжает зеркалом; `gateway/session_local.py` не изменён (0 файлов в diff) |

## Критерий 4 — точное расхождение (дефект)

**Симптом.** Карточка с `local`-подпиской, у которой в `metadata.artifacts` лежит итоговый
`report.html` **и** служебные файлы, отправляет в личный Telegram владельца все семь файлов:
```
доставлено в Telegram: ['report.html', 'side.py', 'side.json', 'side.md', 'side.sh', 'side.log', 'side.slice']
delivery-journal.log:
  {"task_id": "t_1a422b57", "platform": "telegram", "chat_id": "125805788",
   "reason": "owner-mirror:delivered:7_artifact(s)"}
```
Требование владельца (t_bb0b19fc, дословно): «Итоговые артефакты (только итоговые) должны и в
телеграм приходить. Без каких-то джейсонов, промежуточных скриптов на питоне».

**Причина (по коду, не по описанию).**
1. `gateway/kanban_watchers_notifier.py:940` — `self.policy_active = self.owner_policy.covers(self.platform_str)`.
   Политика владельца покрывает только `telegram` (`OwnerDeliveryConfig.platforms = ("telegram",)`,
   `gateway/owner_delivery_policy.py:47`). На `local`-подписке `policy_active is False`.
2. Поэтому сужения набора нет: `gateway/kanban_watchers_notifier.py:1165` (`if self.policy_active:`)
   пропускается, и `_policy_artifact_payload` **не вызывается** — в журнале нет ни одной строки
   `service:extension:*` для этой карточки (проверено: `delivery-policy-suppressed.log` не создан).
3. Зеркало получает этот же несужённый payload (`event_payload`, `:1204`) и в
   `gateway/kanban_owner_mirror.py:446` (`paths = _artifact_paths(event_payload)`) берёт его целиком;
   фильтра по расширениям на пути зеркала нет вовсе — `:500` `fetch → for path in others: send_document(...)`.

**Почему это регресс, а не «так и было».** На базе `307a711dbe1ac` десктопная карточка вообще
ничего не отправляла в Telegram (`owner-mirror:skipped:no-owner-telegram-address`, файлов 0) — то
есть утечки не было, потому что не было доставки. Правка `741869f93e8` открыла десктопный путь и
вместе с ним открыла обход правила. Формально критерий 4 «гейт не сломан на telegram-пути»
выполняется, но по существу правило владельца нарушено на том самом пути, который карточка чинила.

**Воспроизведение (одна команда, из дерева карточки):**
```
PYTHONPATH=. TZ=UTC python3 evidence/t_c608971e/probe_c4_desktop_service_extensions.py
# exit 1; печатает список утёкших служебных файлов и строку журнала
```

**Где чинить (предложение, решение — за исполнителем правки).** Набор артефактов для зеркала
надо сужать тем же `deliverable_artifacts(..., extensions)` независимо от того, какая платформа у
подписки-источника (политика описывает, что попадает **в Telegram**, а зеркало и есть Telegram),
и журналировать отсечённое как `service:extension:<ext>`. Тест-кейс: десктопная карточка с
`report.html + tool.py` → в `telegram.documents` ровно `[report.html]` (сейчас там оба).

## Что реально прогонялось (команды и результаты)

Изолированный прогон на двух деревьях (`/home/hermes/t_c608971e-base` = `307a711dbe1ac`,
`/home/hermes/t_c608971e-branch` = `741869f93e8`), интерпретатор `/home/hermes/t86-final2/.venv/bin/python3`
(3.14.9, pytest 9.2.0), `PYTHONPATH=.`, `TZ=UTC`:

| Прогон | База `307a711dbe1ac` | Ветка `741869f93e8` |
|---|---|---|
| Набор зеркала/политики/нотифаера (6 файлов) | **20 failed, 93 passed** | **113 passed** (56 s) |
| `test_kanban_owner_mirror_notifier.py` (7 тестов) | **7 failed** | 7 passed |
| Все `tests/gateway/test_kanban*.py` + `test_session_kanban*.py` | **29 failed, 164 passed** | **9 failed, 184 passed** (268 s) |
| `test_local_chat_delivery.py` (десктопный канал) | 11 passed | 11 passed |
| `test_owner_delivery_policy.py` | 56 passed | 56 passed |
| `test_completion_delivery.py` / `test_delivery.py` / `test_kanban_customer_delivery.py` | — | 42 / 15 / 1 passed |

**Регрессий от ветки нет:** множество падений на ветке (9) — строгое подмножество падений базы (29);
`comm -13 base branch` пуст. Все 9 — предсуществующие/средовые
(`test_kanban_recovery::test_owner_board_recovery[*]`, `test_session_kanban.py::test_real_dispatcher_lifecycle[*]`,
`test_kanban_multiplex_served_profile_parity`), одинаково красные до и после правки.

**Оговорка по среде (не дефект ветки).** `test_local_chat_delivery.py` и `test_session_local_route.py`
при прогоне из каталога под `/home/hermes/.hermes/profiles/...` падают на `tests/home_io_guard.py`
(«TEST BUG: file I/O against the REAL hermes home») — это guard, срабатывающий на путь самого scratch-
каталога, и он же валит эти два файла на базе. В каталогах `/home/hermes/t_c608971e-*` оба файла
зелёные на обеих ревизиях.

## Живое состояние (снимок, только чтение)

`evidence/t_c608971e/live-snapshot.json`:
```
health:  {"ok": true, "version": "0.23.1", "commit": "fe162873dffe..."}
repo:    HEAD 307a711dbe1ac на feature/multiuser-access; wt/t_01ca29df -> 89cbed86911a (мои evidence-коммиты над 741869f93e8)
merged:  false   (правка в живое дерево НЕ влита)
journal: 12 строк, все 12 — owner-mirror:skipped:telegram-adapter-unavailable
         последняя 2026-12-02T04:26:20Z t_b2a89d5a
```
То есть живой шов всё ещё активен: живой процесс `fe162873dffe` собран до правки, и до рестарта
десктопные карточки продолжают получать `skipped:telegram-adapter-unavailable`. Критерии 1–3
на **живом** трафике не проверяемы до слияния + рестарта (полномочие оркестратора, карточка
`t_e2d2169c`); здесь они доказаны на реальном коде нотификатора в изолированном HERMES_HOME.

## Что подтверждено отдельно

- `evidence/probe_c4_extension_gate.py` (telegram-путь): `["report.html","tool.py","data.json","notes.md"]` → `["report.html"]`.
- `evidence/probe_real_resolver.py`: настоящий `GatewayAuthorizationMixin` в multiplex-раскладке,
  `_telegram_adapter(runner,'01-orchestrator') == FakeTelegram`, `send_document("125805788", "…/report.html",
  "Итоговый артефакт карточки t_probe0002 — …")`, журнал `owner-mirror:delivered`.
- `gateway/session_local.py` в diff база→ветка отсутствует (0 изменённых файлов).

## Артефакты

- `evidence/t_c608971e/probe_acceptance_5.py` — прогоны A–E (одна команда, exit 0 = все зелёные).
- `evidence/t_c608971e/probe_c4_desktop_service_extensions.py` — проба дефекта критерия 4 (exit 1 сейчас).
- `evidence/t_c608971e/probe-branch.txt` — полный вывод A–E на ветке.
- `evidence/t_c608971e/c4-desktop-branch.txt` / `c4-desktop-base.txt` — утечка на ветке / отсутствие доставки на базе.
- `evidence/t_c608971e/kanban-suite-branch.txt` / `kanban-suite-base.txt` — полные прогоны канбан-набора.
- `evidence/t_c608971e/live_snapshot.py`, `live-snapshot.json` — снимок живого состояния.
