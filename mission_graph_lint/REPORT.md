# t_a694a51b — Машинный линтер формы графа живых миссий + интеграция в автопилот

Дата прогона: 2026-12-16. Ветка `wt/t_a694a51b`, работа в
`/home/hermes/.hermes/hermes-agent/.worktrees/t_a694a51b/mission_graph_lint/`.

## Что сделано

| Файл | Назначение |
|---|---|
| `/home/hermes/.hermes/profiles/01-orchestrator/scripts/mission_graph_lint.py` | линтер (read-only к доске), записи по локатору карточки |
| `/home/hermes/.hermes/profiles/01-orchestrator/scripts/mission_autopilot.py` | правка: четвёртая проверка тика `run_graph_lint()` + `lint_body()` |
| `/home/hermes/.hermes/profiles/01-orchestrator/scripts/tests/test_mission_graph_lint.py` | 9 тестов: три класса дефектов + чистый граф + read-only + rc=2 |
| `/home/hermes/.hermes/profiles/01-orchestrator/scripts/tests/test_mission_autopilot_graphlint.py` | 4 теста интеграции: карточка, дедупликация, чистая доска, недоступная база |
| `mission_graph_lint/*` (копии в ветке карточки) | версия поставки в git-дереве карточки для слияния оркестратором |

Живой каталог `01-orchestrator/scripts` доступен на запись только из ядра
сессии/`write_file`; терминал работает в песочнице landlock, поэтому файлы
записаны через Python-ядро, а все прогоны — `/usr/bin/python3` (python3.14 песочницы
не видит общих модулей `pytest`).

## Линтер: что проверяет

Живая миссия = заголовок начинается с «Миссия:» или «РГЗ:», статус не `done`/`archived`.

- **(а)** `parent_id` = миссия у любой незакрытой карточки. Правильная форма —
  обратное ребро «последняя волна → миссия».
- **(б)** цепочка «сборка → независимая приёмка → выдача»: этапы опознаются по
  заголовкам переиспользованными функциями
  `shared-skills/operations/rgz-giant-tasks/scripts/order_graph_check.py`
  (`GRAPH_STAGES`, `_stage_node_ids`, `_edge_pairs`) на живом дескрипторе
  `{"graph": {"nodes": [...], "edges": [...]}}`; выдача обязана быть
  (транзитивно) достижима от приёмки.
- **(в)** ребёнок миссии в `dependency_wait` дольше `--stale-min` (по умолчанию 45).

Вывод: строка на дефект с id карточек; rc=0 чисто / rc=1 есть дефекты / rc=2 база недоступна.
Никаких `link`/`unlink`/`promote` — проверено тестом `test_linter_never_writes`.

**Отличие от `graph-shape`, названное осознанно:** `graph-shape` требует ПРЯМОГО ребра
«приёмка → выдача», на живой доске между ними законно стоит терминальная проверка
соответствия, поэтому замыкание считается транзитивным — определение дефекта (б) в
постановке именно «косвенно».

## Критерии приёмки — доказательства

**[1] fixture дефекта 16.12 → rc=1, каждый класс с id карточек**

```
$ /home/hermes/.hermes/profiles/01-orchestrator/scripts/mission_graph_lint.py --db /tmp/graphlint_final/kanban.db
== доска /tmp/graphlint_final/kanban.db
  [a] mission=t_500775a4 cards=t_500775a4 t_9d78ed1a — живая миссия t_500775a4 — родитель рабочей карточки t_9d78ed1a«W2 — Сборка: сводка диагностики и план»: ...
  [a] ... t_4ee4ae16«W3 — Независимая приёмка по реестру требований» ...
  [a] ... t_b882b769«Терминальная проверка соответствия миссии» ...
  [a] ... t_9c3176e8«W4 — Выдача отчёта владельцу» ...
  [b] mission=t_500775a4 cards=t_500775a4 t_4ee4ae16 t_9c3176e8 — нет цепочки: выдача t_9c3176e8 не является (косвенно) ребёнком приёмки t_4ee4ae16 у миссии t_500775a4
ВЕРДИКТ: ДЕФЕКТОВ ГРАФА: 5; живых миссий проверено: 1
RC = 1
```
(полный текст: `evidence/graphlint_evidence_fixture.txt`; класс (в) доказан отдельно
тестом `test_defect_c_dependency_wait_with_mission_parent`.)

**[2] живая доска → rc=0**

```
$ mission_graph_lint.py --all-boards
== доска /home/hermes/.hermes/kanban.db
  [ok] миссия t_500775a4 «Миссия: аудит платформы Hermes — деградация, качество, миров» — граф чист (узлов в компоненте: 13)
ВЕРДИКТ: ГРАФ МИССИЙ ЧИСТ; живых миссий проверено: 1
RC = 0
```
(`evidence/graphlint_evidence_live.txt`; боевой автопилот `--all-boards --dry-run` —
тоже тишина, rc=0: `evidence/autopilot_live_dryrun.txt`.)

**[3] тик автопилота создаёт ровно одну карточку, повторный тик без дублей**

```
--- тик 1 rc=0
  - ГРАФ: миссия t_500775a4 — дефектов 4 → t_20f4c36a
--- тик 2 rc=0
  - ГРАФ: миссия t_500775a4 — дефектов 4 → t_20f4c36a
карточки graphlint: [('t_20f4c36a', 'Разбор графа миссии t_500775a4', 'running', 'graphlint:t_500775a4', '01-orchestrator')]
ВСЕГО карточек graphlint: 1
```
(`evidence/graphlint_evidence_ticks.txt`). Ключ — `graphlint:<mission_id>`; в живом
коде его исполняет `hermes kanban create --idempotency-key` (возвращает существующий
неархивный id).

**[4] pytest зелёный, файлы по локаторам**

```
$ /usr/bin/python3 -m pytest -q tests/test_mission_graph_lint.py tests/test_mission_autopilot_graphlint.py
tests/test_mission_graph_lint.py .........                               [ 69%]
tests/test_mission_autopilot_graphlint.py ....                           [100%]
13 passed in 1.87s
RC = 0
```
(`evidence/pytest_output.txt`.)

## Линт

`ruff check mission_graph_lint/` — 0 находок; pre-commit lefthook (guard card
artifacts, secret scan, lint python, import guard) прошёл на коммите `53e0c367ae`.

## Ограничения и что не делалось

- Крон-расписание (20 мин) и три существующие проверки автопилота не тронуты;
  линтер — четвёртая проверка в `run_for_db`.
- Шлюз не перезапускался: `mission_autopilot_all.sh` запускается кроном и берёт
  изменённый файл со следующего тика.
- Слияние в общую ветку — за оркестратором (правило изоляции работы карточки).
