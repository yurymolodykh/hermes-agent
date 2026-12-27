# Отчёт t_6a1081b5 — 7 точечных правок analysis/orchestration-depth-spec.md по вердикту t_18d9855b

Дата: 27.12.2026. Ветка: `wt/t_6a1081b5` (worktree `/home/hermes/.hermes/hermes-agent/.worktrees/t_6a1081b5`), база `3b612067d2a`; головной коммит ветки — `fix(analysis): orchestration-depth-spec — 7 точечных правок по вердикту t_18d9855b…` (точный хэш — в handoff карточки `t_6a1081b5`, т.к. сам файл отчёта входит в этот коммит).
Источник правок: `/home/hermes/.hermes/kanban/workspaces/t_18d9855b/VERDICT-orchestration-tech.md` («Минимальные исправления», строки 135–146; реестр дефектов 69–80).
Правка закоммичена в ветку карточки `wt/t_6a1081b5` (перенос в main — шаг оркестратора: страж деревьев `card-tree-guard` запрещает карточке-исполнителю писать в общее дерево `/home/hermes/.hermes/hermes-agent`). Файл отчёта `REPORT-orchestration-depth-fix.md` попадает в `.gitignore` (`/REPORT-*.md`) и вне sparse-checkout worktree — закоммичен с `git add --sparse -f`; после слияния ветки в main он появится в `/home/hermes/.hermes/hermes-agent/REPORT-orchestration-depth-fix.md`.

**sha256 ДО:** `aeb054ad18eeb0b764318866e78c298f024c05c7c6c1985ce222f811a264a81c` (287 строк, 48061 Б)
**sha256 ПОСЛЕ:** `ab823ff3fad8db0e8f25b036ab0bc31ec28d8b04def370bd82ab5e2d5d68b880` (287 строк, 48780 Б)

Команда: `sha256sum analysis/orchestration-depth-spec.md` (в worktree)
Вывод:
```
ab823ff3fad8db0e8f25b036ab0bc31ec28d8b04def370bd82ab5e2d5d68b880  analysis/orchestration-depth-spec.md
```

Команда: `git diff --stat -- analysis/orchestration-depth-spec.md` (в worktree)
Вывод:
```
 analysis/orchestration-depth-spec.md | 26 +++++++++++++-------------
 1 file changed, 13 insertions(+), 13 deletions(-)
```
Затронуты только строки реестра дефектов: 36, 49, 50, 51, 54, 155, 168, 170, 172, 173, 175, 187, 201 (13 строк).
Разделы §2 (60–101), §4 (121–136), §8 (178–193) не затронуты — `git diff --unified=0` даёт hunk-ы только `@@ -36,1 +36,1 @@`, `@@ -49,3 +49,3 @@`, `@@ -54 +54 @@`, `@@ -155 +155 @@`, `@@ -168 +168 @@`, `@@ -170 +170 @@`, `@@ -172,2 +172,2 @@`, `@@ -175 +175 @@`, `@@ -187 +187 @@`, `@@ -201 +201 @@`.

---

## Правка 1 — стр. 54 (`--reasoning` есть, `:232` → `:237`) · Т-Д-1

**Строка ДО:**
```
| Флаги `kanban create` | `hermes_cli/kanban_parser.py:215` (`--model`), `:219` (`--provider`), `:232` (`--initial-status`); флага `--reasoning` нет (подтверждено: `rg reasoning hermes_cli/kanban_parser.py` — 0 строк; `playbook-qwen4-usage.md:77`) |
```
**Строка ПОСЛЕ:**
```
| Флаги `kanban create` | `hermes_cli/kanban_parser.py:215` (`--model`), `:219` (`--provider`), `:237` (`--initial-status`), `:222` (`--reasoning`) |
```
**Команда проверки (живой код на редакции):**
```
git -C /home/hermes/.hermes/hermes-agent show c3e4f35a107:hermes_cli/kanban_parser.py | grep -nE '"--reasoning"|"--initial-status"|"--model"|"--provider"'
```
**Вывод:**
```
215:        _arg("--model", dest="model_override",
219:        _arg("--provider", dest="provider_override",
222:        _arg("--reasoning", dest="reasoning_effort",
237:        _arg("--initial-status", choices=sorted(kb.VALID_INITIAL_STATUSES), default="running",
277:        _arg("--provider",
```
**Команда проверки (новая редакция спеки):**
```
grep -n 'kanban_parser.py' analysis/orchestration-depth-spec.md | sed -n '1p'
```
**Вывод:**
```
54:| Флаги `kanban create` | `hermes_cli/kanban_parser.py:215` (`--model`), `:219` (`--provider`), `:237` (`--initial-status`), `:222` (`--reasoning`) |
```

## Правка 2 — стр. 155 (`--reasoning` есть; `set_reasoning_effort` — смена на лету) · Т-Д-1

**Строка ДО:**
```
- **С CLI и инструментами.** У `kanban create` нет `--reasoning` (`kanban_parser.py`, нет строки с reasoning); уровень ставится через `kanban_db.set_reasoning_effort` (API/дашборд, `plugins/kanban/dashboard/plugin_api.py:799-800`) — действующий рабочий приём: создать карточку, поставить поле, затем `unblock` (`playbook-qwen4-usage.md:77`, `references/bulk-reasoning-effort-setting.md`). Внедрение «пинов» (t_5cd9f62c) должно сохранить этот путь.
```
**Строка ПОСЛЕ:**
```
- **С CLI и инструментами.** У `kanban create` есть `--reasoning` (`hermes_cli/kanban_parser.py:222`, коммит `a368977aad6` 27.12 00:08); `kanban_db.set_reasoning_effort` (API/дашборд, `plugins/kanban/dashboard/plugin_api.py:799-800`) остаётся для смены уровня на лету (`playbook-qwen4-usage.md:77`, `references/bulk-reasoning-effort-setting.md`). Внедрение «пинов» (t_5cd9f62c) должно сохранить этот путь.
```
**Команда проверки:**
```
git -C /home/hermes/.hermes/hermes-agent show -s --format='%h %ci' a368977aad6
```
**Вывод:**
```
a368977aad6 2026-12-27 00:08:07 +0300
```
**Команда проверки (новая редакция спеки):**
```
sed -n '155p' analysis/orchestration-depth-spec.md
```
**Вывод:**
```
- **С CLI и инструментами.** У `kanban create` есть `--reasoning` (`hermes_cli/kanban_parser.py:222`, коммит `a368977aad6` 27.12 00:08); `kanban_db.set_reasoning_effort` (API/дашборд, `plugins/kanban/dashboard/plugin_api.py:799-800`) остаётся для смены уровня на лету (`playbook-qwen4-usage.md:77`, `references/bulk-reasoning-effort-setting.md`). Внедрение «пинов» (t_5cd9f62c) должно сохранить этот путь.
```

## Правка 3 — стр. 36 (`SKILL.md:406/:385` → `:430-433`/`:451`) · Т-Д-2

**Строка ДО:**
```
| Матрица покрытия и «исследование ≠ производство» | `kanban-card-creation/SKILL.md:406`, `:385` |
```
**Строка ПОСЛЕ:**
```
| Матрица покрытия и «исследование ≠ производство» | `kanban-card-creation/SKILL.md:430-433` («Исследование и производство — разные карточки»), `:451` («Матрица покрытия при делении и проверка критериев до записи») |
```
**Команда проверки (живой навык):**
```
nl -ba /home/hermes/.hermes/shared-skills/operations/kanban-card-creation/SKILL.md | sed -n '430p;451p'
```
**Вывод:**
```
   430	## Исследование и производство — разные карточки
   451	## Матрица покрытия при делении и проверка критериев до записи
```
**Команда проверки (новая редакция спеки):**
```
sed -n '36p' analysis/orchestration-depth-spec.md
```
**Вывод:**
```
| Матрица покрытия и «исследование ≠ производство» | `kanban-card-creation/SKILL.md:430-433` («Исследование и производство — разные карточки»), `:451` («Матрица покрытия при делении и проверка критериев до записи») |
```

## Правка 4 — стр. 50, 51, 201 (`kanban-place.py`: `:163-170` → `:228-235`, `:198` → `:263`) · Т-Д-3

**Строка 50 ДО:**
```
| Защита от «qwen4 на letovo» при постановке | `/home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban-place.py:163-170` (`qwen4-guard`) |
```
**Строка 50 ПОСЛЕ:**
```
| Защита от «qwen4 на letovo» при постановке | `/home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban-place.py:228-235` (`qwen4-guard`) |
```
**Строка 51 ДО:**
```
| Бюджет прогона карточки: `max(12600, est_min*3*60)` | `kanban-place.py:198`; расхождение с SOUL — `durable/orchestration-audit-20261226.md:32-33` |
```
**Строка 51 ПОСЛЕ:**
```
| Бюджет прогона карточки: `max(12600, est_min*3*60)` | `kanban-place.py:263`; расхождение с SOUL — `durable/orchestration-audit-20261226.md:32-33` |
```
**Строка 201 ДО:**
```
(вне таблицы слотов; см. `qwen4-guard`, `kanban-place.py:163-170`; на доске 85 карточек
```
**Строка 201 ПОСЛЕ:**
```
(вне таблицы слотов; см. `qwen4-guard`, `kanban-place.py:228-235`; на доске 85 карточек
```
**Команда проверки (живой скрипт):**
```
nl -ba /home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban-place.py | sed -n '228p;233p;235p;263p'; grep -n 'qwen4-guard' /home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban-place.py; grep -n 'max(12600' /home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban-place.py
```
**Вывод:**
```
   228	    # Квота-гейт квен4 (решение владельца 22.12.2026): модель qwen4 на летово не должна
   233	        print(f"[qwen4-guard] модель qwen4 с привязкой {a.provider} -> letovo-qwen4 "
   235	        a.provider = "letovo-qwen4"
   263	            budget = max(12600, est_min * 3 * 60)
233:        print(f"[qwen4-guard] модель qwen4 с привязкой {a.provider} -> letovo-qwen4 "
263:            budget = max(12600, est_min * 3 * 60)
```
**Команда проверки (новая редакция спеки):**
```
grep -nE 'kanban-place.py:(228-235|263)' analysis/orchestration-depth-spec.md
```
**Вывод:**
```
50:| Защита от «qwen4 на letovo» при постановке | `/home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban-place.py:228-235` (`qwen4-guard`) |
51:| Бюджет прогона карточки: `max(12600, est_min*3*60)` | `kanban-place.py:263`; расхождение с SOUL — `durable/orchestration-audit-20261226.md:32-33` |
201:(вне таблицы слотов; см. `qwen4-guard`, `kanban-place.py:228-235`; на доске 85 карточек
```

## Правка 5 — стр. 168 (Г-7: отчёт preflight, не блок; путь `graph_preflight.py`; порог приёмки) · Т-Д-4

**Строка ДО:**
```
| Г-7 веер детей | preflight графа | живых детей ≤3 на родителя |
```
**Строка ПОСЛЕ:**
```
| Г-7 веер детей (отчёт preflight, не блок) | `python3 /home/hermes/.hermes/shared-skills/operations/kanban-graph-authoring/scripts/graph_preflight.py` — проверка E (`:154-164`); скрипт всегда `return 0` (`:432`), находка E — только печать; приёмка: строк `t_` в блоке E (между `E.` и `F.`) = 0 | живых детей ≤3 на родителя |
```
**Команда проверки (живой скрипт):**
```
grep -n 'return 0' /home/hermes/.hermes/shared-skills/operations/kanban-graph-authoring/scripts/graph_preflight.py | head -3; grep -n 'ВЕЕР' /home/hermes/.hermes/shared-skills/operations/kanban-graph-authoring/scripts/graph_preflight.py;
python3 /home/hermes/.hermes/shared-skills/operations/kanban-graph-authoring/scripts/graph_preflight.py 2>/dev/null | sed -n '/^E\. /,/^F\. /p'
```
**Вывод:**
```
432:    return 0
155:    head("E", "ВЕЕР >3 живых детей у живой карточки (дробление по равным кускам, а не по шву)")
E. ВЕЕР >3 живых детей у живой карточки (дробление по равным кускам, а не по шву)
   чисто

F. ИСПОЛНИТЕЛЬ НЕ СУЩЕСТВУЕТ
```
**Команда порога приёмки (то, что записано в строке 168):**
```
python3 /home/hermes/.hermes/shared-skills/operations/kanban-graph-authoring/scripts/graph_preflight.py 2>/dev/null | awk '/^E\. /{f=1;next} /^F\. /{f=0} f' | grep -c '^   t_'
```
**Вывод:** `0` (rc=1 — нет совпадений, порог «0 строк» выполнен).
**Факт на срезе:** у `t_20c4183a` на доске 6 неархивных детей (`sqlite3`-запрос через python: `select p.id,count(*) from task_links l join tasks p on p.id=l.parent_id join tasks c on c.id=l.child_id where p.id='t_20c4183a' and c.status<>'archived' group by p.id` → `[('t_20c4183a', 6)]`), а блок E печатает «чисто» — подтверждает, что механизм отчётный, а не блокирующий.
**Наблюдение (не правка, ограничение):** на текущей доске полный прогон `graph_preflight.py` падает в блоке L (`AttributeError: 'dict' object has no attribute 'lower'`, строка 320) с rc=1; блок E печатается до падения, поэтому порог приёмки по блоку E извлекается через `awk`/`sed` до строки `F.`. Скрипт не правился (вне объёма карточки).

## Правка 6 — стр. 170 (Г-9: порог только для карточек после `a368977aad6`) · Т-Д-5

**Строка ДО:**
```
| Г-9 пин effort | `select reasoning_effort from tasks where id=?` | значение из §8, не NULL у сложных; `max` — только с причиной |
```
**Строка ПОСЛЕ:**
```
| Г-9 пин effort | `select reasoning_effort from tasks where id=?` | значение из §8, не NULL у карточек, созданных после `a368977aad6` (27.12 00:08); для более старых — допустимо NULL или ручной пин; `max` — только с причиной |
```
**Команда проверки (срез доски и дата коммита):**
```
python3 -c "import sqlite3; c=sqlite3.connect('/home/hermes/.hermes/kanban.db'); print(c.execute(\"select id,reasoning_effort,datetime(created_at,'unixepoch') from tasks where id in ('t_098ea737','t_632fc2ec')\").fetchall())"
git -C /home/hermes/.hermes/hermes-agent show -s --format='%h %ci' a368977aad6
```
**Вывод:**
```
[('t_098ea737', None, '2026-12-27 01:51:24'), ('t_632fc2ec', None, '2026-12-27 01:51:38')]
a368977aad6 2026-12-27 00:08:07 +0300
```
(обе карточки созданы после 00:08, но остаются с NULL — порог «не NULL» к ним применим; карточки старше 00:08 — вне порога; формулировка приведена дословно по вердикту.)
**Команда проверки (новая редакция спеки):**
```
sed -n '170p' analysis/orchestration-depth-spec.md
```
**Вывод:**
```
| Г-9 пин effort | `select reasoning_effort from tasks where id=?` | значение из §8, не NULL у карточек, созданных после `a368977aad6` (27.12 00:08); для более старых — допустимо NULL или ручной пин; `max` — только с причиной |
```

## Правка 7 — стр. 172, 173, 187 (`§10.1/§10.2/§10` → `§11.1/§11.2/§11.1–11.2`), стр. 175 (полный путь теста), стр. 49 (`immutable_route_plugin.py` — файл на диске вне git + sha256) · Т-Д-6, неблокирующие

**Строки ДО:**
```
| Г-11 техническая приёмка | таблица §10.1 | все строки PASS |
| Г-12 содержательная приёмка | таблица §10.2 + `VERDICT-*.md` | все строки PASS, sha256 редакции зафиксирован |
| 6 | Приёмка смешивает машинную и смысловую проверки; смысловые разрывы проходят | Т-6/Т-7: два разных вердикта, три исхода, заморозка редакции | таблицы §10, `VERDICT-*.md` с sha256; вердикт «не доказано» запрещён |
```
**Строки ПОСЛЕ:**
```
| Г-11 техническая приёмка | таблица §11.1 | все строки PASS |
| Г-12 содержательная приёмка | таблица §11.2 + `VERDICT-*.md` | все строки PASS, sha256 редакции зафиксирован |
| 6 | Приёмка смешивает машинную и смысловую проверки; смысловые разрывы проходят | Т-6/Т-7: два разных вердикта, три исхода, заморозка редакции | таблицы §11.1–11.2, `VERDICT-*.md` с sha256; вердикт «не доказано» запрещён |
```
**Строка 175 ДО (фрагмент):** `… тест `scripts/tests/test_kanban_place_mission_gates.py` |`
**Строка 175 ПОСЛЕ (фрагмент):** `… тест `/home/hermes/.hermes/profiles/01-orchestrator/scripts/tests/test_kanban_place_mission_gates.py` |`
**Строка 49 ДО:**
```
| Модельный лок карточек по умолчанию ВЫКЛЮЧЕН (решение владельца 04.12.2026) | `agent/immutable_route_plugin.py:91`, `:133-139` |
```
**Строка 49 ПОСЛЕ:**
```
| Модельный лок карточек по умолчанию ВЫКЛЮЧЕН (решение владельца 04.12.2026) | `agent/immutable_route_plugin.py:91`, `:133-139` — файл на диске вне git (`.git/info/exclude:11`), по редакции не проверяется; sha256 `d801cd439904c659516107f55789bd91d5bf6f88e8ae5e7dcdccc8c2573e3691` |
```
**Команды проверки (живые файлы):**
```
grep -n '^#' analysis/orchestration-depth-spec.md | sed -n '/## 10\./p;/### 11\./p'
ls -la /home/hermes/.hermes/profiles/01-orchestrator/scripts/tests/test_kanban_place_mission_gates.py
sha256sum /home/hermes/.hermes/hermes-agent/agent/immutable_route_plugin.py
git -C /home/hermes/.hermes/hermes-agent check-ignore -v agent/immutable_route_plugin.py
git -C /home/hermes/.hermes/hermes-agent ls-files --error-unmatch agent/immutable_route_plugin.py
```
**Вывод:**
```
221:## 10. Простая ветка Qwen4 (отдельная миссия)
242:### 11.1. Техническая приёмка — таблица «действие → наблюдение»
255:### 11.2. Содержательная приёмка — таблица «действие → наблюдение»
-rw-rw-r-- 1 hermes hermes 7478 дек 27 06:38 /home/hermes/.hermes/profiles/01-orchestrator/scripts/tests/test_kanban_place_mission_gates.py
d801cd439904c659516107f55789bd91d5bf6f88e8ae5e7dcdccc8c2573e3691  /home/hermes/.hermes/hermes-agent/agent/immutable_route_plugin.py
.git/info/exclude:11:/agent/immutable_route_plugin.py	agent/immutable_route_plugin.py
error: pathspec 'agent/immutable_route_plugin.py' did not match any file(s) known to git
```
**Команда проверки (новая редакция спеки):**
```
sed -n '172p;173p;187p;49p' analysis/orchestration-depth-spec.md; grep -n 'test_kanban_place_mission_gates' analysis/orchestration-depth-spec.md
```
**Вывод:**
```
| Г-11 техническая приёмка | таблица §11.1 | все строки PASS |
| Г-12 содержательная приёмка | таблица §11.2 + `VERDICT-*.md` | все строки PASS, sha256 редакции зафиксирован |
| 6 | Приёмка смешивает машинную и смысловую проверки; смысловые разрывы проходят | Т-6/Т-7: два разных вердикта, три исхода, заморозка редакции | таблицы §11.1–11.2, `VERDICT-*.md` с sha256; вердикт «не доказано» запрещён |
| Модельный лок карточек по умолчанию ВЫКЛЮЧЕН (решение владельца 04.12.2026) | `agent/immutable_route_plugin.py:91`, `:133-139` — файл на диске вне git (`.git/info/exclude:11`), по редакции не проверяется; sha256 `d801cd439904c659516107f55789bd91d5bf6f88e8ae5e7dcdccc8c2573e3691` |
175:| Г-14 гейты на ручном пути постановки (t_098ea737) | … тест `/home/hermes/.hermes/profiles/01-orchestrator/scripts/tests/test_kanban_place_mission_gates.py` | … |
```

---

## Критерий 1 — grep-сводка по новой редакции (команда из карточки)

Команда:
```
grep -nE "reasoning|SKILL.md:4|kanban-place.py:2|§1[01]\.[12]" /home/hermes/.hermes/hermes-agent/.worktrees/t_6a1081b5/analysis/orchestration-depth-spec.md
```
Ключевые строки вывода (все 38 строк сохранены в `/tmp/c1.txt`, полный вывод в файле):
```
36:| Матрица покрытия и «исследование ≠ производство» | `kanban-card-creation/SKILL.md:430-433` («Исследование и производство — разные карточки»), `:451` («Матрица покрытия при делении и проверка критериев до записи») |
50:| Защита от «qwen4 на letovo» при постановке | `/home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban-place.py:228-235` (`qwen4-guard`) |
51:| Бюджет прогона карточки: `max(12600, est_min*3*60)` | `kanban-place.py:263`; расхождение с SOUL — `durable/orchestration-audit-20261226.md:32-33` |
54:| Флаги `kanban create` | `hermes_cli/kanban_parser.py:215` (`--model`), `:219` (`--provider`), `:237` (`--initial-status`), `:222` (`--reasoning`) |
155:- **С CLI и инструментами.** У `kanban create` есть `--reasoning` (`hermes_cli/kanban_parser.py:222`, коммит `a368977aad6` 27.12 00:08); …
172:| Г-11 техническая приёмка | таблица §11.1 | все строки PASS |
173:| Г-12 содержательная приёмка | таблица §11.2 + `VERDICT-*.md` | все строки PASS, sha256 редакции зафиксирован |
187:| 6 | Приёмка смешивает машинную и смысловую проверки; смысловые разрывы проходят | … | таблицы §11.1–11.2, `VERDICT-*.md` с sha256; вердикт «не доказано» запрещён |
201:(вне таблицы слотов; см. `qwen4-guard`, `kanban-place.py:228-235`; на доске 85 карточек
```
Проверки отсутствия дефектных формулировок:
```
grep -nF 'нет `--reasoning`' analysis/orchestration-depth-spec.md   → rc=1 (0 строк)
grep -nE '§10\.1|§10\.2|таблицы §10[^.]' analysis/orchestration-depth-spec.md → rc=1 (0 строк)
grep -nE 'SKILL\.md:(385|406)|kanban-place\.py:(163-170|198)' analysis/orchestration-depth-spec.md
```
Вывод последней команды (4 строки — вне адресов правки вердикта, не правились):
```
78: … (`kanban-card-creation/SKILL.md:406-440`) … (`kanban-card-creation/SKILL.md:701-717`) … (`kanban-card-creation/SKILL.md:442-470`) …
93: … защищён `qwen4-guard` (`kanban-place.py:163-170`).
142: … (`kanban-card-creation/SKILL.md:385-390`).
280: … живой `kanban-place.py:198` — `max(12600, 3×)` …
```
По адресам вердикта (36, 50, 51, 201) все смещённые локаторы заменены; перечисленные 4 строки в реестр дефектов вердикта не входили (Т-Д-2: «стр. 36»; Т-Д-3: «стр. 50, 51, 201») и по правилу карточки «правки только по адресам из вердикта» не менялись — см. «Ограничения».

## Ограничения и границы

- Правка только в worktree `wt/t_6a1081b5`; main (`analysis/orchestration-depth-spec.md` в основном дереве) остаётся на `aeb054ad…` до переноса оркестратором.
- Разделы вне реестра дефектов не тронуты (в т.ч. §2/§4/§8/§10/§11/§12).
- В строке 168 (Г-7) описание механизма дано дословно по вердикту; дополнительно зафиксирован порог приёмки через блок E `graph_preflight.py` и наблюдение о падении скрипта в блоке L на текущей доске (вне объёма правок).
- В строке 49 sha256 файла `agent/immutable_route_plugin.py` снят на срезе 27.12.2026 с живого диска (`d801cd43…`, 18797 Б).
- В строке 78 (Т-5) остался локатор `kanban-card-creation/SKILL.md:406-440` — он вне реестра дефектов вердикта (вердикт правил только стр. 36, 50–51, 201), правка не вносилась.

**пропущено:** правка локатора `SKILL.md:406-440` в строке 78 (Т-5) и других строк вне реестра дефектов, а также правка `graph_preflight.py` (падение в блоке L) — вне объёма 7 правок вердикта; **риск:** при повторной приёмке строку 78 могут перепроверить тем же способом и найти аналогичное несовпадение номера строки (406-440) — если приёмщик включит её в реестр, потребуется отдельный точечный раунд.
