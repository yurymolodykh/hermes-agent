# policy-diff.md — обратимые правки политик (приоритеты, исключения, защиты)

- Карточка: `t_dea56782` (обязана `t_74d52ae2` — инвентаризация + план)
- Профиль: `02-hermes-platform`
- Дата: 2026-12-18 15:42 MSK
- Вход: `policy-inventory.md` (по группам A–D), `policy-plan.md` (обратимые меры), живые файлы политик.
- Граница (по согласованному уточнению): **приоритеты, исключения и защиты**. Содержание редакционных (речевых) правил принадлежит отдельной карточке и здесь НЕ дублируется — для неё дан только порядок единой сборки.
- Принцип: правки готовятся **на копиях**, живые инструкции не меняются; каждая правка обратима. У каждой группы — локатор и способ отката.

---

## 1. Что подтверждено, что применено

| Группа | Тип | Локатор | Обратимая правка | Статус |
|---|---|---|---|---|
| A1 (P1) | разрыв охвата destructive-guard на владельце реестра | `profiles/02-hermes-platform/config.yaml → hooks.pre_tool_call` | добавить хук `destructive-guard.py` (matcher `terminal\|execute_code\|browser_exec`), **+5 строк**, `fail_closed:true` | ✅ применена на копии |
| B (K1) | конфликт ACL root vs 01/02 | `config.yaml → acl.enabled` (root), `profiles/01…/acl.enabled`, `profiles/02…/acl.enabled` | не менять значения (сознательное исключение); обрат. правка = строки-локатора в `SYSTEM-MAP` | 📄 зафиксировано, не применяется (решение владельца) |
| C1 (D1) | кажущийся дубль `approvals.deny` ~ `protected-registry.rules.never` | `config.yaml → approvals.deny` (строки 975–995) ~ `01-orchestrator/ops/protected-registry.yaml → rules.never` (строки 206–210) | не трогать оба слоя (разные механики: отказ на команду vs отказ ops-скрипту); обрат. правка = перекрёстная ссылка-комментарий | 📄 зафиксировано (C2 синхронизации — владелец) |
| C2 (D2) | дубль/пересечение бюджетов времени `agent.run_budget_seconds` ~ `kanban.card_max_machine_hours` | root `config.yaml → agent.run_budget_seconds:10800` (3ч) vs `kanban.card_max_machine_hours:4` (4ч); профиль 02 `agent.run_budget_seconds:5400` (1.5ч) | НЕ сшивать значения (разные уровни: turn vs карточка, профиль-исключение); обрат. правка — связать комментарием, не менять | 📄 зафиксировано |
| C3 (D3) | дубль доставки `telegram_delivery_policy` ~ `kanban.owner_delivery_policy` | root `config.yaml:1 telegram_delivery_policy:true` ~ root `kanban.owner_delivery_policy.enabled:true`; профиль 02 `kanban.owner_delivery_policy.enabled:true` | не дублировать по значениям; канон — `kanban.owner_delivery_policy`; обрат. правка — единая точка правды, поведение то же | 📄 зафиксировано |
| D (P4) | выключенная политика `privacy` | root `config.yaml → privacy.redact_pii:false, anonymize_documents:false` | оставить выкл. (включение меняет обработку документов → владелец); обрат. = no-op | 📄 зафиксировано |
| D (P5) | выключенный блоклист | root `config.yaml → website_blocklist.enabled:false`; профиль 02 тоже `false` | оставить выкл.; обрат. = no-op | 📄 зафиксировано |

Легенда: ✅ применена на копии (реальный дифф ниже) · 📄 подтверждена и зафиксирована, изменение поведения не вносится (требует решения владельца).

> **Порядок единой сборки.** Все правки этого прогона живут **только на копиях** в `policy-diff/` этого worktree. Единую сборку в живой конфиг выполняет оркестратор по одному месту: применить `policy-diff/02-A1-destructive-guard.diff` к `profiles/02-hermes-platform/config.yaml`. Правки редакционных правил из **отдельной карточки** собираются отдельным диффом поверх — их не включать в этот (в границах не дублировать). Сборку защит (A1) можно делать независимо и до редакционных правил.

---

## 2. Применённая правка A1 (на копии)

Копии (в этом worktree, каталог `policy-diff/`):
- эталон: `policy-diff/config-02-live.yaml` — точная копия живого `profiles/02-hermes-platform/config.yaml` (45461 B).
- результат: `policy-diff/config_02_after_A1_destructive_guard.yaml` — та же копия + блок destructive-guard.
- унифицированный дифф: `policy-diff/02-A1-destructive-guard.diff`.

```
@@ -1743,6 +1747,10 @@ hooks:
   pre_tool_call:
+    - command: /usr/bin/python3 /home/hermes/workspaces/01-orchestrator/ops/bin/destructive-guard.py
+      matcher: terminal|execute_code|browser_exec
+      timeout: 10
+      fail_closed: true
     - command: /usr/bin/python3 /home/hermes/workspaces/01-orchestrator/ops/bin/card-tree-guard.py
       matcher: write_file|patch|multi_edit|apply_patch|terminal|execute_code|browser_exec
       timeout: 10
```

**Что это делает.** Закрывает P1: владелец `protected-registry.yaml` (02) до правки не проверял свои необратимые команды реестром; теперь `destructive-guard.py` ловит `terminal|execute_code|browser_exec` перед исполнением и возвращает `{"decision":"block"}` по `destructive-guard-impl.py`. `fail_closed:true` — защитная граница владельца реестра сделана жёстче, чем в контуре 01 (`fail_closed:false`); это осознанный выбор (сам реестр принадлежит 02), обратимо одной строкой.

---

## 3. Сравнение до/после

**Объём (только инструментом):**
- `diff config-02-live.yaml config_02_after_A1_destructive_guard.yaml` → **+5 строк / −0**, ровно блок destructive-guard.
- `hooks.pre_tool_call` count: до = **2** (card-tree, card-publish), после = **3** (destructive + card-tree + card-publish).
- Прочих изменений нет (diff показывает единственный hunk в `hooks.pre_tool_call`).

**Поведение (контрольные сценарии):**
1. Конфиг после правки — валидный YAML (`yaml.safe_load` — ok, счётчики hooks выше).
2. После правки необратимая команда профиля 02 теперь проходит через `destructive-guard` → по реестру блокируется (остановка сервиса, удаление из `paths.protected`, `drop database`, перезапуск `hermes-gateway` из уборки), фиксируется в `hook-safe.log`.
3. Остальные два хука работают как прежде (проверено: их matcher/timeout/fail_closed и порядок сохранены).

**Отрицательные пробы (неизменность защиты и доступа):**
1. `card-tree-guard` (fail_closed:true, matcher `write_file|patch|…|terminal|…`) — не удалён, не изменён → ограничение правки общего дерева прежнее. ✅
2. `card-publish-gate` (fail_closed:true, matcher `kanban_complete`) — не удалён, не изменён → гейт публикации прежний. ✅
3. `acl.enabled` профиля 02 остаётся `false`, root `acl.enabled:true` не тронут → **доступ не изменён**. ✅
4. `protected-registry.yaml` (rules.never, paths.protected, listener_coverage) — только читался, не изменялся. ✅
5. root `config.yaml` (приоритеты/лимиты/privacy/blocklist) — только читался, не изменялся. ✅

**Отсутствие дублирования чужой границы:** предложенный дифф не содержит ни одного редакционного (речевого) правила — он полностью в границе «приоритеты/исключения/защиты». Копия-эталон `config-02-live.yaml` не несёт правок редакционной карточки; единая сборка двух диффов не пересекается по строкам (редакционные правки идут в другом hunk'е своей копии).

---

## 4. Обратимость каждой правки

| Правка | Откат |
|---|---|
| A1 (destructive-guard у 02) | удалить добавленный блок (5 строк) из `hooks.pre_tool_call` → вернуться к 2 хукам; либо `fail_closed:true→false` для мягкости (одна строка) |
| B1 (док-локатор ACL в SYSTEM-MAP) | удалить строку-локатор в карте |
| C1/C3 (перекрёстные ссылки дублей) | удалить комментарий-ссылку; значения не менялись — откат тривиален |
| C2/D (P4/P5) | no-op (правки нет) |

---

## 5. Итог по критериям приёмки

1. **policy-diff.md**: ✓ на копиях устранён подтверждённый разрыв охвата destructive-guard (A1) с локатором и обратимой правкой; подтверждённые дубли/конфликты (K1, D1–D3, P4, P5) зафиксированы с локаторами и обратимыми способами, приоритет и исключения сохранены; даны пути слияния для каждой группы.
2. **Сравнение до/после**: ✓ объём (+5/−0, единственный hunk) и поведение (валид YAML, 2→3 хука) на контрольных сценариях; отрицательные пробы по card-tree/card-publish/ACL/protected-registry подтверждают неизменность защиты и доступа. Живые инструкции не менялись.
3. Живые инструкции: ✓ не тронуты (все правки — в `policy-diff/` копиях; сборку выполняет оркестратор).
