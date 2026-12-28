# REPORT-orchestration-depth-fix3 — доработка `analysis/orchestration-depth-spec.md` по реестру СД-1…СД-10 содержательной приёмки t_09f527ef

**По состоянию на:** 28.12.2026, 06:15 МСК (срез: рабочее дерево карточки t_952b0a5c `/home/hermes/.hermes/hermes-agent/.worktrees/t_952b0a5c`, ветка `wt/t_952b0a5c`, база `8847eb05e75` = main).
**Карточка:** t_952b0a5c, профиль 03-software-engineer. **Отчёт:** `REPORT-orchestration-depth-fix3.md`.

**Предмет:** `analysis/orchestration-depth-spec.md`.
- Редакция до: sha256 `eb33c36c708c4e231647cdf6f621d478848f647dac60c26f328f25bbca987641`, 50 492 Б, 287 строк, коммит `cb01e731de3`. Проверено на снимке `artifacts/rev4_snapshot_eb33c36c.md`: sha совпадает (`match: True`), исходный скрипт приёмки — `checked=25 ok=25 fail=0 refs=20 bad_refs=0`.
- Редакция после: sha256 `5da8d949d56bf7d49dfb2d9747796d60a1514d588be5d1368a2e0b5ac3d1fffe`, 53 824 Б, 292 строки, коммит `ab704643df6` в ветке `wt/t_952b0a5c`.
**Основание:** `/home/hermes/workspaces/09-independent-reviewer/verdicts/t_09f527ef/VERDICT-orchestration-semantic.md` (sha256 `b9d491d865efbe742fd226d2edf3ec6392d6bafdc9a627ef0ee8dc579869d8d0`, 25 467 Б, 100 строк), раздел «Реестр дефектов» (стр. 56–69, колонка «Исправление»), «Следующий шаг» (стр. 100).

**Способ внесения:** скрипт `apply_fix3.py` (копия `artifacts/apply_fix3.py`): 23 замены, каждая — строгая подстрока, единственность вхождения проверена (`count==1`, иначе падение до записи). Дифф `24 insertions(+), 19 deletions(-)`, ханги только в пределах реестра СД-1…СД-10; строки вне реестра не тронуты.

## 1. Таблица СД-1…СД-10 → строка правки → до/после

| СД | Строка (до → после) | Правка (что изменено) | До (фрагмент, `|`→¦, без backticks) | После (фрагмент) |
|---|---|---|---|---|
| СД-1 (3 правки) | 107 → 108; 135 → 136; 136 → 138 | §3: названо начальное состояние BRIEFED; §4: новая строка входа ACCEPTED → sha256 зафиксирован → REVISION_FROZEN; §4:136 В = TECH_ACCEPTED (перепроверка по новой редакции) | Аналитические состояния контура (мета-состояния документа/миссии, не колонки доски): **//** ¦ RETURNED ¦ узкая правка внесена, новая ревизия ¦ TECH_ACCEPTED ¦ sha256 новой редакции ¦ **//** ¦ REVISION_FROZEN ¦ новая редакция артефакта ¦ приёмка снимается ¦ перепроверка по новой редакции (acceptance-driven-delivery/SKILL.md:312) ¦ | Аналитические состояния контура (начальное состояние — BRIEFED; мета-состояния документа/миссии, не колонки доски): **//** ¦ CONTENT_ACCEPTED ¦ приёмка состоялась: ACCEPTED → sha256 зафиксирован в вердикте ¦ REVISION_FROZEN ¦ вердикт с sha256 редакции ¦⏎¦ RETURNED ¦ узкая правка внесена, новая ревизия ¦ TECH_ACCEPTED ¦ sha256 новой редакции ¦ **//** ¦ REVISION_FROZEN ¦ новая редакция артефакта ¦ TECH_ACCEPTED (перепроверка по новой редакции) ¦ приёмка снимается; перепроверка по новой редакции (acceptance-driven-delivery/SKILL.md:312) ¦ |
| СД-2 (2 правки) | 65 → 66; 66 → 67 | Т-1: три раздела по BRIEF_HEADINGS, ссылка §9 -> §5 и §10; проверка Т-1: три раздела Г-3 + ручная проверка открытых входов | Сложная миссия (≥2 направления заказа, или ≥3 карточки, или предмет исследования без готового факт-листа) имеет в корневой карточке раздел «Замысел и границы» с: целью в одном абзаце, списком направлений заказа (дословно), списком внутренних источников (путь), … **//** *Проверка:* наличие разделов «## Замысел и границы», «## Источники», «## Критерии приёмки» в теле корневой карточки (rg -n '^## ' <body>). | Сложная миссия (≥3 карточки, или ≥2 направления заказа, или заголовок «Миссия …» — card_brief_gate.is_complex: children_count >= COMPLEX_CHILD_THRESHOLD or declared_directions(body) >= 2 or is_mission_title(title)) имеет в корневой карточке три раздела: «## За … **//** *Проверка:* наличие разделов «## Замысел и границы», «## Источники», «## Критерии приёмки» в теле корневой карточки (rg -n '^## ' <body>); «перечень открытых входов» в «Замысле и границах» — ручная проверка Г-3. |
| СД-3 (3 правки) | 176 → 178; 185 → 188; 130 → 131 | §7: строка Г-15 синтез; §8:185 ссылка на Г-15 вместо Г-5/Г-6; §4:130 подпись гейта — Г-15 | ¦ Г-5а насыщение — машинная проверка ¦ **//** при новом противоречии — возврат к разведке (гейт Г-5/Г-6) **//** ¦ SYNTHESIZED ¦ новое существенное противоречие ¦ RECON (возврат) ¦ гейт синтеза ¦ | ¦ Г-15 синтез ¦ check_recon_synthesis(body, children_count=n, title=t) (hermes_cli/card_synthesis_gate.py:261; вызовы kanban_decompose.py:285,302,345,526,561) ¦ blocked=False — допуск к производству; blocked=True — отказ с причиной (нет решения по каждому проб … **//** при новом противоречии — возврат к разведке (гейт Г-15) **//** ¦ SYNTHESIZED ¦ новое существенное противоречие ¦ RECON (возврат) ¦ гейт синтеза (Г-15) ¦ |
| СД-4 | 283 → 287 | §12: третий дизъюнкт Т-1 (предмет исследования без факт-листа) — открытый вход | 4. **Порог promotion_refusal и число критериев**: | 4. **Третий дизъюнкт Т-1 «предмет исследования без готового факт-листа»**: в живом коде card_brief_gate.is_complex (hermes_cli/card_brief_gate.py:97-104) его нет (children_count >= COMPLEX_CHILD_THRESHOLD or declared_directions(body) >= 2 or is_mission_title(title)); Т-1 приведён к коду. Включать ли дизъюнкт в код — решение владельца (правка кода в эту карточку не входит).⏎5. **Порог promotion_refusal и число критериев**: |
| СД-5 (3 правки) | 166 → 168; 126 → 127; 184 → 187 | Г-5: 5 полей -> 6 полей (алиасы); §4:126: 5 полей -> 6 полей; §8:184: 5 полей -> 6 полей (два вхождения в строке) | причина ∈ {SATURATED, BUDGET, TIMEBOX} и 5 полей (FOUND/категории/конфликты/отрицательный поиск/пробелы) **//** ¦ отчёт разведки с 5 полями ¦ **//** ¦ Т-3: закрытие только по SATURATED/BUDGET/TIMEBOX, отчёт с 5 полями ¦ отчёт разведки: причина закрытия + 5 полей; | причина ∈ {SATURATED, BUDGET, TIMEBOX} и 6 полей (FOUND/категории/алиасы/конфликты/отрицательный поиск/пробелы) **//** ¦ отчёт разведки с 6 полями (FOUND/категории/алиасы/конфликты/отрицательный поиск/пробелы) ¦ **//** ¦ Т-3: закрытие только по SATURATED/BUDGET/TIMEBOX, отчёт с 6 полями (включая алиасы) ¦ отчёт разведки: причина закрытия + 6 полей (FOUND/категории/алиасы/конфликты/отрицательный поиск/пробелы); |
| СД-6 | 188 → 191 | §8:188: rg -ni и команда для оценочных слов | ¦ rg -n 'действие .* наблюдение' в критериях; оценочных слов нет ¦ | ¦ rg -ni 'действие.*наблюдение' в критериях → ≥1 (ловит канонические заголовки «Действие \¦ Наблюдение (ожидаемое)»); оценочные слова: rg -ni 'сутев\¦в стиле\¦качественно' → 0 (перечень из Т-8) ¦ |
| СД-7 (5 правки) | 52 → 52; 90 → 91; 96 → 97; 193 → 196; 280 → 284 | §1: объявлен корень durable-файлов профиля 01; стр. 90: полный путь durable; стр. 96: полный путь durable; стр. 193: полный путь durable; стр. 280: полный путь durable | ¦ Базовый effort карточек low, max базовым не используется ¦ **//** durable/model-tiers-and-planfact-20261223.md:48 **//** durable/model-tiers-and-planfact-20261223.md:81-93 **//** durable/orchestration-audit-20261226.md:32-33 — ссылка в §12 **//** (durable/orchestration-audit-20261226.md:32-33). Код не меняется | ¦ durable-файлы без ведущего /home/hermes/ — от корня /home/hermes/.hermes/profiles/01-orchestrator/durable/ ¦ durable/model-tiers-and-planfact-20261223.md:47-48; durable/benchmarks/qwen4-letovo-20261222/playbook-qwen4-usage.md:84 ¦⏎¦ Базовый effort карточек l … **//** /home/hermes/.hermes/profiles/01-orchestrator/durable/model-tiers-and-planfact-20261223.md:48 **//** /home/hermes/.hermes/profiles/01-orchestrator/durable/model-tiers-and-planfact-20261223.md:81-93 **//** /home/hermes/.hermes/profiles/01-orchestrator/durable/orchestration-audit-20261226.md:32-33 — ссылка в §12 **//** (/home/hermes/.hermes/profiles/01-orchestrator/durable/orchestration-audit-20261226.md:32-33). Код не меняется |
| СД-8 (2 правки) | 78 → 79; 186 → 189 | §2:78: пометка отчёт preflight, раздел E (Г-7); §8:186: пометка отчёт preflight (Г-7) | Веер детей — не более трёх живых детей на карточку, остальное — цепочкой (kanban-card-creation/SKILL.md:701-717). **//** preflight: детей ≤3 ¦ | Веер детей — не более трёх живых детей на карточку, остальное — цепочкой (kanban-card-creation/SKILL.md:701-717); это норма, проверяемая отчётом preflight, раздел E (см. Г-7), блокирующей точки отказа в коде нет (kanban_decompose.py веер не ограничивает). **//** preflight (отчёт, раздел E; см. Г-7, не блок): детей ≤3 ¦ |
| СД-9 (2 правки) | 266 → 269; 176 → 179 | §11.2: строка про saturation_check с владельцем; Г-5а: назван владелец ручного шага | ¦ повторная проверка после правки ¦ относится к новой зафиксированной редакции ¦ **//** ¦ ручной CLI (rc=0 «СООТВЕТСТВУЕТ (0 нарушений)» / rc=2 «НЕ СООТВЕТСТВУЕТ»); в коде диспетчера/приёмки вызовов нет | ¦ прогнать python3 -m hermes_cli.saturation_check research/<slug>/ (владелец — приёмщик разведки 09/15, ручной шаг) ¦ rc=0 «СООТВЕТСТВУЕТ (0 нарушений)» либо отказ с причиной ¦⏎¦ повторная проверка после правки ¦ относится к новой зафиксированной редакции ¦ **//** ¦ ручной CLI, владелец — приёмщик разведки 09/15 (rc=0 «СООТВЕТСТВУЕТ (0 нарушений)» / rc=2 «НЕ СООТВЕТСТВУЕТ»); в коде диспетчера/приёмки вызовов нет |
| СД-10 | 175 → 177 | Г-14: замер на копии базы HERMES_KANBAN_DB=<copy> | живых детей + 1 ≥ 3) → rc=6 с причиной; простая → rc=0; | живых детей + 1 ≥ 3) → rc=6 с причиной; простая → rc=0; замер на копии базы (HERMES_KANBAN_DB=<copy>), живая база не мутируется; |

### 1.1. Пояснение по блокирующим (СД-1…СД-4)

- **СД-1** (стр. 107→108, 135→136, 136→138): в §3 названо начальное состояние `BRIEFED`; в §4 добавлена строка входа `CONTENT_ACCEPTED | приёмка состоялась: ACCEPTED → sha256 зафиксирован в вердикте | REVISION_FROZEN | вердикт с sha256 редакции`; в переходе `REVISION_FROZEN → …` колонка «В» = `TECH_ACCEPTED (перепроверка по новой редакции)`, колонка «Гейт» = `приёмка снимается; перепроверка по новой редакции`.
- **СД-2** (стр. 65→66, 66→67): Т-1 приведён к трём разделам («## Замысел и границы» с целью, направлениями и открытыми входами; «## Источники»; «## Критерии приёмки») и к живому коду `card_brief_gate.is_complex`; «(см. §9)» → «(см. §5 и §10)»; в проверке Т-1 добавлено «перечень открытых входов» в «Замысле и границах» — ручная проверка Г-3.
- **СД-3** (стр. 176→178, 185→188, 130→131): в §7 добавлена строка `Г-15 синтез` с командой `check_recon_synthesis(body, children_count=n, title=t)` (`hermes_cli/card_synthesis_gate.py:261`; вызовы `kanban_decompose.py:285,302,345,526,561`) и порогом `blocked=False`/`blocked=True`; в §8:185 «(гейт Г-5/Г-6)» → «(гейт Г-15)»; в §4:130 подпись гейта — «гейт синтеза (Г-15)».
- **СД-4** (стр. 283→287): третий дизъюнкт Т-1 в код не вносился (граница карточки — только спецификация); в §12 добавлен открытый вход №4: в живом коде `card_brief_gate.is_complex` (`hermes_cli/card_brief_gate.py:97-104`) его нет; Т-1 приведён к коду; включать ли дизъюнкт в код — решение владельца.

## 2. Проверки критериев приёмки (фактический вывод)

### 2.1. Критерий 2 — новая редакция, sha256, размер, число строк, область изменения
```
$ sha256sum analysis/orchestration-depth-spec.md
5da8d949d56bf7d49dfb2d9747796d60a1514d588be5d1368a2e0b5ac3d1fffe  analysis/orchestration-depth-spec.md
$ wc -c -l analysis/orchestration-depth-spec.md
  292 53824 analysis/orchestration-depth-spec.md
$ git diff --stat main..HEAD -- analysis/orchestration-depth-spec.md
 analysis/orchestration-depth-spec.md | 43 ++++++++++++++++++++----------------
 1 file changed, 24 insertions(+), 19 deletions(-)
$ git diff --name-only main..HEAD
analysis/orchestration-depth-spec.md
$ git status --porcelain
(пусто)
$ git log -1 --oneline
ab704643df6 fix(analysis): orchestration-depth-spec — правки СД-1…СД-10 содержательной приёмки t_09f527ef (карточка t_952b0a5c)
```
`git status --porcelain` по рабочей копии пуст, потому что правка **закоммичена** в ветку карточки `wt/t_952b0a5c` (коммит `ab704643df6`); факт изменения файла относительно main подтверждён `git diff --name-only main..HEAD` → только `analysis/orchestration-depth-spec.md` и `git diff --stat` → 24+/19−.

### 2.2. Критерий 3 — verify_quotes (механика скрипта приёмки, пересчитанная на новую редакцию)

Скрипт `verify_quotes_rev4.py` приёмки t_09f527ef удалён вместе с каталогом карточки t_09f527ef уборкой; восстановлен из журнала сообщений 09-independent-reviewer (побайтово — `artifacts/verify_quotes_rev4_orig_eb33.py`; на снимке rev4 `eb33c36c…` даёт `match: True`, `checked=25 ok=25 fail=0 refs=20 bad_refs=0`). Он привязан к номерам строк и формулировкам rev4, поэтому на изменённой спеке даёт 25 провалов по построению; для новой редакции сделана та же механика с номерами строк и фрагментами rev5 — `artifacts/verify_quotes_rev4.py` (25 строковых проб + резолвер §-ссылок + 7 контрольных булевых).

```
$ scripts/hermes-python /home/hermes/.hermes/kanban/workspaces/t_952b0a5c/artifacts/verify_quotes_rev4.py
subject sha256: 5da8d949d56bf7d49dfb2d9747796d60a1514d588be5d1368a2e0b5ac3d1fffe changed_vs_rev4: True bytes: 53824 lines: 292
G-15 in spec: True
attention in spec: False
HERMES_KANBAN_DB in spec: True
saturation in 11.2: True
alias in Г-5 line 168: True
alias in §4 line 127: True
ACCEPTED entry in §4: True
verdict sha256: b9d491d865efbe742fd226d2edf3ec6392d6bafdc9a627ef0ee8dc579869d8d0 bytes: 25467 lines: 100
checked=35 ok=35 fail=0 refs=21 bad_refs=0
```

Контроль механики на снимке редакции-предмета (исходный скрипт, `artifacts/rev4_snapshot_eb33c36c.md`):
```
$ scripts/hermes-python /home/hermes/.hermes/kanban/workspaces/t_952b0a5c/artifacts/verify_quotes_rev4_orig_eb33.py
subject sha256: eb33c36c708c4e231647cdf6f621d478848f647dac60c26f328f25bbca987641 match: True bytes: 50492 lines: 287
G-15 in spec: False
attention in spec: False
HERMES_KANBAN_DB in spec: False
saturation in 11.2 (255-267): False
alias in Grep-5 line 166: False
alias in line 126: False
verdict sha256: b9d491d865efbe742fd226d2edf3ec6392d6bafdc9a627ef0ee8dc579869d8d0 bytes: 25467 lines: 100
checked=25 ok=25 fail=0 refs=20 bad_refs=0
```

### 2.3. Критерий 3 — точечные grep
```
$ grep -n 'Г-15' analysis/orchestration-depth-spec.md   # 3 строки (СД-3)
131:| SYNTHESIZED | новое существенное противоречие | RECON (возврат) | гейт синтеза (Г-15) |
178:| Г-15 синтез | `check_recon_synthesis(body, children_count=n, title=t)` (`hermes_cli/card_synthesis_gate.py:261`; вызовы `kanban_decompose.py:285,302,345,526,561`) | `blocked=False` — допуск к производству; `blocked=True` — отказ с причиной (нет решения по каждому пробелу карты пробелов или открыт конфликт); новое существенное противоречие — возврат к разведке |
188:| 4 | Синтез смешан с разведкой; производство стартует по неполным выводам | Т-4: отдельный шаг синтеза с решением по каждому пробелу и допуском к производству | карточка синтеза есть; при новом противоречии — возврат к разведке (гейт Г-15) |

$ grep -n 'REVISION_FROZEN' analysis/orchestration-depth-spec.md   # есть строка входа ACCEPTED → (СД-1)
120:| `REVISION_FROZEN` | редакция заморожена (sha256 зафиксирован) | метаданные приёмки |
136:| CONTENT_ACCEPTED | приёмка состоялась: ACCEPTED → sha256 зафиксирован в вердикте | REVISION_FROZEN | вердикт с sha256 редакции |
138:| REVISION_FROZEN | новая редакция артефакта | TECH_ACCEPTED (перепроверка по новой редакции) | приёмка снимается; перепроверка по новой редакции (`acceptance-driven-delivery/SKILL.md:312`) |
```

### 2.4. Критерий 4 — область правки и контроль прочих файлов
```
$ git diff --name-only main..HEAD
analysis/orchestration-depth-spec.md
$ git status --porcelain -- hermes_cli agent tools
(пусто)
$ git ls-tree -r HEAD --name-only | wc -l ; git ls-tree -r main --name-only | wc -l
24684 / 24684
```
Изменён ровно один файл — `analysis/orchestration-depth-spec.md`. Код `hermes_cli/*`, `agent/*`, `tools/*` не тронут (СД-4 закрыт вариантом «привести Т-1 к коду + открытый вход в §12»). Деревья `main` и `HEAD` содержат по 24 684 файла, различается ровно один файл (строка `git diff --name-only main..HEAD` выше); внешних расхождений прочих файлов нет.

## 3. Примечание о пути отчёта

Карточка задаёт выход `/home/hermes/.hermes/hermes-agent/REPORT-orchestration-depth-fix3.md`. Запись в общее дерево платформы запрещена стражем деревьев (`card-tree-guard`: «правки делай только в своём дереве; слияние в общую ветку оставляет оркестратор»). Отчёт положен в рабочее дерево карточки (`wt/t_952b0a5c/REPORT-orchestration-depth-fix3.md`, добавляется в коммит ветки) и в workspace карточки (`/home/hermes/.hermes/kanban/workspaces/t_952b0a5c/REPORT-orchestration-depth-fix3.md`); в общем дереве файл появляется после слияния ветки карточки штатным путём (`ops-card-merge.py --task t_952b0a5c`, шаг оркестратора/эксплуатации).

## 4. Итог

- СД-1…СД-10: 10 пунктов реестра закрыты 23 заменами (4 блокирующих: СД-1, СД-2, СД-3, СД-4; 6 неблокирующих: СД-5…СД-10).
- Новая редакция: sha256 `5da8d949d56bf7d49dfb2d9747796d60a1514d588be5d1368a2e0b5ac3d1fffe`, 53 824 Б, 292 строки, коммит `ab704643df6` в ветке `wt/t_952b0a5c`.
- Следующий шаг: повторная содержательная приёмка 09-independent-reviewer по новой редакции (sha `5da8d949…`).

пропущено: правка кода `card_brief_gate.is_complex` (третий дизъюнкт Т-1) — по замыслу карточки вынесена открытым входом в §12 (решение владельца); слияние ветки в main и публикация — шаг оркестратора/эксплуатации (страж деревьев запрещает карточке править общее дерево); риск: до слияния приёмка по main-редакции остаётся на прежнем sha `eb33c36c…` и не видит правок.
