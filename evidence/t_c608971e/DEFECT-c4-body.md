## Дефект (приёмка t_c608971e, критерий 4 — ПРОВАЛ)

Правка `wt/t_01ca29df` @ `741869f93e8` чинит доставку итогового артефакта десктопной карточки в
Telegram владельца, но **открывает обход правила владельца (t_bb0b19fc) на том же пути**: с
десктопной карточки в личный Telegram уходят служебные файлы.

### Замер (не гипотеза)

```
$ PYTHONPATH=. TZ=UTC python3 evidence/t_c608971e/probe_c4_desktop_service_extensions.py
task: t_1a422b57
доставлено в Telegram: ['report.html', 'side.py', 'side.json', 'side.md', 'side.sh', 'side.log', 'side.slice']
служебных файлов в Telegram: ['side.py', 'side.json', 'side.md', 'side.sh', 'side.log', 'side.slice']
delivery-journal.log:
  {"ts": "...", "task_id": "t_1a422b57", "platform": "telegram", "chat_id": "125805788",
   "reason": "owner-mirror:delivered:7_artifact(s)"}
```

Карточка та же, но с `telegram`-подпиской — гейт работает: `.py/.json/.md` уходят в
`delivery-policy-suppressed.log` как `service:extension:<ext>`, документов 0
(`evidence/probe_c4_extension_gate.py` → `["report.html"]` из четырёх).

Требование владельца, дословно: «Итоговые артефакты (только итоговые) должны и в телеграм приходить.
Без каких-то джейсонов, промежуточных скриптов на питоне».

### Причина по коду

1. `gateway/kanban_watchers_notifier.py:940` — `self.policy_active = self.owner_policy.covers(self.platform_str)`.
   `OwnerDeliveryConfig.platforms = ("telegram",)` (`gateway/owner_delivery_policy.py:47`), поэтому на
   `local`-подписке `policy_active is False`.
2. `gateway/kanban_watchers_notifier.py:1165` — `if self.policy_active:` пропускается,
   `_policy_artifact_payload` не вызывается, набор артефактов не сужается, ни одной строки
   `service:extension:*` не пишется.
3. Зеркало получает этот же payload (`:1204`) и в `gateway/kanban_owner_mirror.py:446`
   (`paths = _artifact_paths(event_payload)`) берёт его целиком; на пути зеркала фильтра по
   расширениям нет вовсе (`:500` → `for path in others: send_document(...)`).

Корень смысловой: политика описана как «что попадает в Telegram», а зеркало **и есть** Telegram,
но сужение привязано к платформе ПОДПИСКИ-ИСТОЧНИКА, а не к платформе назначения.

### Что сделать

1. Сузить набор артефактов для зеркала тем же `owner_delivery_policy.deliverable_artifacts(...,
   extensions)`, независимо от платформы подписки-источника (зеркало всегда шлёт в Telegram).
2. Отсечённое журналировать как `service:extension:<ext>` (через тот же `record_delivered`/suppressed
   путь), чтобы отсечение не было тихим.
3. Тест (в `tests/gateway/test_kanban_owner_mirror_notifier.py`): десктопная карточка с
   `report.html + tool.py + data.json` → `telegram.documents == [report.html]`, а подавленные —
   строками `service:extension:.py` / `.json`. На текущей ревизии тест обязан быть красным.
4. Не менять `gateway/session_local.py` и не ослаблять существующий telegram-гейт.

### Приёмка

- `evidence/t_c608971e/probe_c4_desktop_service_extensions.py` → exit 0, «служебных файлов в Telegram: []».
- `PYTHONPATH=. pytest tests/gateway/test_kanban_owner_mirror.py tests/gateway/test_kanban_owner_mirror_notifier.py tests/gateway/test_owner_delivery_policy.py tests/gateway/test_kanban_artifact_recipient.py tests/gateway/test_kanban_changes_requested_notifier.py tests/gateway/test_kanban_notifier.py`
  → все зелёные (сейчас 113 passed; после правки должно стать больше и остаться зелёным).
- Отчёт с командой, выводом и выдержкой журнала.

### Контекст

- Ветка: `wt/t_01ca29df` (рабочее дерево `/home/hermes/.hermes/kanban/workspaces/t_01ca29df`,
  код в `741869f93e8`, дальше только evidence-коммиты).
- Полный отчёт приёмки: `evidence/t_c608971e/REPORT.md` в том же дереве.
- База для RED-сравнения: `307a711dbe1ac`.
- Эта карточка — родитель `t_01ca29df` (слияние) и `t_e2d2169c` (выкладка): ни слияние, ни рестарт
  не должны идти раньше исправления.
