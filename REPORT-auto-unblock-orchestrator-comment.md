# Отчёт: комментарий оркестратора после needs_input-блока больше не «новый вход» (t_0b656a7a)

Дата среза: 2026-12-28, 04:30 МСК. Живой хост, БД `/home/hermes/.hermes/kanban.db`
(открытие только `mode=ro`), реализация — профиль 01-orchestrator.

## Что было

`kanban_auto_unblock.py`, функция `has_new_input_since` (строка 147 до правки)
признавала новым входом любой комментарий автора из
`INPUT_COMMENT_AUTHORS = {"01-orchestrator", "owner", "user", "human", "владелец"}`
(строка 112), если он не машинный (префиксы `AUTO-ADJUDICATION`/`AUTO-UNBLOCK`,
автор с «cron») и не содержит фраз `NO_INPUT_PREFIXES` (строка 122–127).

Кейс t_7884d671 (живой журнал, `mode=ro`):
- 02:41 `blocked` @1798414875, `kind=needs_input` — «Рестарт шлюза Hermes — только
  по прямой санкции владельца…» (event 370963);
- 02:41 комментарий 7940 `01-orchestrator` @1798414881 — «Карточка переведена в
  blocked(needs_input) оркестратором 28.12 02:41: перезапуск шлюза Hermes
  выполняется ТОЛЬКО владельцем по прямой санкции…» (event 370964). Фраз
  `NO_INPUT_PREFIXES` в тексте нет → комментарий засчитан «новым входом»;
- 02:51 `unblocked` @1798415461 (event 371005), комментарий 7942
  `AUTO-UNBLOCK … [owner_auto_unblock]` — «режим владельца: новый вход после
  блокировки (комментарий 01-orchestrator @1798414881)»; карточка ушла в
  running у 15-sre-qa без санкции владельца.

Класс дефекта: список фраз (`NO_INPUT_PREFIXES`) лечил только одни формулировки;
любой служебный комментарий оркестратора о факте перевода в `blocked(needs_input)`
снова считался входом.

## Правка (файл:строка)

Файл: `/home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban_auto_unblock.py`
(реализация живёт в профиле 01-orchestrator; в дереве hermes-agent её нет —
здесь только верифицированный патч и тесты).

1. Строка 138–142: `is_no_input_comment` теперь опирается на предикат
   `is_owner_comment` (строка 141) вместо дублирующего условия.
2. Строка 147–150: выделен предикат `is_owner_comment(author)` — True только для
   владельца (`owner`/`user`/`human`/«владелец»); оркестратор в него не входит.
3. Строка 152–158: константа `OWNER_ONLY_COMMENT_KINDS = ("needs_input",)` —
   виды блоков, где вкладом считается только комментарий владельца.
4. Строка 161: `has_new_input_since(conn, task_id, since_ts, block_kind=None)` —
   новый необязательный параметр; строка 166 `owner_only = (block_kind or "").strip()
   in OWNER_ONLY_COMMENT_KINDS`; строки 177–178:
   `if owner_only and not is_owner_comment(row["author"]): continue`.
   События правки тела (`edited`, `body_updated`, `owner_reset`,
   `triage_resolved`, `block_counter_reset`) и вложения учтены как раньше.
5. Строка 898 (в `decide`, режим владельца):
   `has_new_input_since(conn, task_id, block_at, block_kind=kind)`.
6. Строка 1048–1049 (в `decide_triage`, режим владельца):
   `has_new_input_since(conn, task_id, ev_at, block_kind=kind or loop_kind)` —
   для triage `block_kind` у карточки обычно пуст, вид берётся из payload
   `block_loop_detected`.

Для прочих видов блоков (`capability`, `dependency`, `transient`, пустой kind)
поведение не изменилось: комментарий оркестратора — вклад, как раньше.
Константы `INPUT_COMMENT_AUTHORS`, `INPUT_EVENT_KINDS`, `MACHINE_COMMENT_PREFIXES`,
`NO_INPUT_PREFIXES`, `OWNER_ALLOW_ALL` не изменялись; белый список, предохранитель,
cron-расписание и тела карточек не трогались.

## Тесты

Файл `/home/hermes/.hermes/profiles/01-orchestrator/scripts/test_kanban_auto_unblock_whitelist.py`:
- обновлён существующий `test_orchestrator_substantive_comment_still_input` →
  `block_kind="capability"` (постановка карточки: «для kind=capability — даёт,
  как раньше»);
- добавлены тесты раздела 8 (строки 443–488):
  `test_orchestrator_needs_input_service_comment_not_input`,
  `test_owner_comment_after_needs_input_is_input`,
  `test_body_edit_after_needs_input_still_input`.

Копия того же набора в дереве ветки карточки (обёртка, подгружает тесты профиля
01-orchestrator и пропускается на хосте без профиля):
`tests/hermes_cli/test_kanban_auto_unblock_whitelist.py`.

### Прогон 1 — набор профиля (живой файл, который читает cron)

```
$ cd /home/hermes/.hermes/profiles/01-orchestrator/scripts \
  && /home/hermes/.hermes/hermes-agent/.worktrees/t_0b656a7a/scripts/hermes-python \
     -m pytest test_kanban_auto_unblock_whitelist.py -q
...............................                                          [100%]
31 passed in 0.27s
```

(было 28 до правки; +3 новых, 1 существующий переведён на capability).
Смежные наборы (регрессия):

```
$ ...scripts/hermes-python -m pytest test_kanban_auto_unblock_whitelist.py \
    test_kanban_auto_unblock_input.py test_kanban_auto_unblock_walls.py -q
.............................................................            [100%]
61 passed in 0.75s
```

### Прогон 2 — из дерева hermes-agent (критерий 2 карточки)

```
$ cd /home/hermes/.hermes/hermes-agent/.worktrees/t_0b656a7a \
  && scripts/run_card_tests.sh tests/hermes_cli/test_kanban_auto_unblock_whitelist.py -q
...............................                                          [100%]
31 passed
```

## Воспроизведение кейса t_7884d671 (mode=ro, живая БД)

Скрипт: `/home/hermes/.hermes/kanban/workspaces/t_0b656a7a/replay_t7884d671.py`.

```
$ ...scripts/hermes-python replay_t7884d671.py
task: {'id': 't_7884d671', 'status': 'done', 'assignee': '15-sre-qa', 'block_kind': None}
has_new_input_since(t_7884d671, 1798414875, без block_kind (как до правки)) -> fresh=True, ev=['комментарий 01-orchestrator @1798418956', 'комментарий 01-orchestrator @1798418773', 'комментарий 01-orchestrator @1798414881']
has_new_input_since(t_7884d671, 1798414875, block_kind=needs_input (после правки)) -> fresh=False, ev=[]
контроль (оркестратор+владелец, needs_input) -> True ['комментарий owner @1798425600']
контроль (только оркестратор, needs_input) -> False []
контроль (только оркестратор, capability) -> True ['комментарий 01-orchestrator @1798414881']
```

То есть строка воспроизведения: `has_new_input_since(conn, 't_7884d671',
1798414875 ≈ 28.12 02:41)` → **False** для комментария оркестратора 7940
(@1798414881) при `block_kind='needs_input'` (после правки), и **True** для
комментария владельца (`owner`, @1798425600, синтетический в памяти) — контроль
выполнен на копии строк в `:memory:`, живая БД не изменялась.
(`block_kind` у t_7884d671 в таблице `tasks` сейчас NULL — карточка уже done;
при реплее вид блока передан явно, он зафиксирован в событии `blocked` 370963.)

## Что осталось за границей карточки

- t_7884d671 уже закрыта (done, 03:49) — повторная ручная блокировка не ставилась
  (анти-цель: не править тела/статусы карточек). Правка механизма означает: если
  оркестратор снова переведёт карточку в `blocked(needs_input)` и оставит
  служебный комментарий, `decide()` вернёт `skip / owner_wait_new_input` до
  комментария владельца.
- Правка лежит в живом каталоге профиля (cron читает его) и продублирована в
  ветке `wt/t_0b656a7a` верифицированным патчем `t_0b656a7a-artifacts/kanban-auto-unblock.patch`
  (проверено: pre + patch == живой файл, `cmp` → совпадает).
- Коммит в git-репозитории `/home/hermes/.hermes/profiles/01-orchestrator/scripts`
  не делался: каталог содержит чужие незакоммиченные правки других карточек
  (`.gitignore`, `card-fit.py`, `card-sanity.py`, `kanban-cut.py`, …).

пропущено: коммит правки в git-репозитории профиля 01-orchestrator/scripts (там чужие незакоммиченные правки других карточек); риск: при восстановлении профиля из git-истории (не с диска) правка потеряется — в ветке карточки лежит верифицированный патч.
