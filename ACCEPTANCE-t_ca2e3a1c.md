# Приёмка t_ca2e3a1c — два предохранителя против молчаливой потери работы

Ветка `wt/t_ca2e3a1c`, голова **329f3069b27fa5df69db50b12f204f30bb02e051**, опубликована
(`git rev-parse origin/wt/t_ca2e3a1c` = `329f3069b27fa5df69db50b12f204f30bb02e051`).

Диапазон работы: `1d20760a78d4..329f3069b27f` — ровно 7 путей, все этой карточки:
`hermes_cli/kanban_db_code_guards.py` (269+), `hermes_cli/kanban_db.py` (+35/−2),
`hermes_cli/config_defaults_kanban.py` (+17), `hermes_cli/config_defaults.py` (+6/−2),
`tests/hermes_cli/test_kanban_code_card_guards.py` (+220), плюс отчёт и демо-скрипт.
Код лег через чекпоинты `wip(auto)` слоя эксплуатации, содержательный коммит —
`4ffab30cd36b`; голова ветки держит и код, и отчёт.

## Критерий 1 — карточка с несуществующим коммитом не закрывается

Прогон `scratch_acceptance_board_copy.py` на **копии живой доски** (`kanban.db` → temp
`HERMES_HOME`), карточка `t_f73bae50`, заявленный коммит `4e80b1731155639821fde4bf51c39e7f3b1412f6`:

```
== t_f73bae50
    REFUSED
    ReportedCommitError
    заявленный коммит не найден в репозитории: 4e80b1731155639821fde4bf51c39e7f3b1412f6
    (объект не найден ни в одном репозитории: /home/hermes/.hermes/hermes-agent,
     /home/hermes/workspaces/01-orchestrator/ops) — карточка t_f73bae50 не закрыта
    running
CRIT1 phantom commit refused: True
```

Статус после отказа — `running` (карточка не изменена), событие
`completion_blocked_missing_commit` с `{commit, detail}` пишется отдельной транзакцией.

## Критерий 2 — законный коммит из ops закрывается

Та же копия, карточка `t_e7b45598`, коммит `a8617332f6a8cb02cc45fb195b02db802bd1aa42` (ops):

```
== t_e7b45598
    ACCEPTED
    True
    done
CRIT2 ops commit accepted  : True
```

Обе проверки в одном прогоне, exit 0.

## Критерий 3 — код-карточка без ветки не получает одноразовый каталог

`kanban_db.create_task`: при `workspace_kind is None` вызывается
`code_card_workspace_kind(conn, assignee=…, board=…, live_board=…)`; для профилей
`kanban.code_card_guards.profiles` (по умолчанию `02-hermes-platform`, `03-software-engineer`,
`15-sre-qa`) возвращается `worktree` (ветка `wt/<id>`, checkout
`<repo>/.worktrees/<id>`); если ни один репозиторий не может служить якорем — отказ
`код-карточке нужна ветка`. Заявленный `workspace_kind`/`branch_name` уважается как есть;
неф-профили остаются на `scratch`.

Тесты: `test_create_task_anchors_code_card_to_a_worktree` (проверяет `workspace_kind=worktree`,
`_resolve_worktree_workspace` → `wt/<id>` и `<repo>/.worktrees/<id>`) и
`test_create_task_refuses_code_card_when_no_repo_can_anchor_it`.

## Критерий 4 — мутация

Прогон `tests/hermes_cli/test_kanban_code_card_guards.py`.

| Мутация | Результат | Красные тесты |
|---|---|---|
| убран вызов `_gate_reported_commit(conn, task_id, metadata)` (kanban_db.py:2969) | 8 passed, **2 failed** | `test_completion_refuses_commit_missing_from_every_repo`, `test_commit_reachable_only_as_dangling_object_is_refused` |
| `workspace_kind` возвращён в `"scratch"` (обход `code_card_workspace_kind`) | 8 passed, **2 failed** | `test_create_task_anchors_code_card_to_a_worktree`, `test_create_task_refuses_code_card_when_no_repo_can_anchor_it` |
| восстановлено | **10 passed** | — |

`passed` по затронутому набору: **10**. Соседние наборы: **77 passed** (8 файлов:
`test_kanban_empty_completion`, `test_kanban_worktree_isolation`, `test_kanban_anonymous_card_fuse`,
`test_kanban_review_lifecycle_complete`, `test_kanban_live_board_probe_leak`,
`test_kanban_scratch_unsaved_work`, `test_kanban_test_board_isolation`, `test_kanban_project_link`).

4 падения в `test_kanban_boards` / `test_kanban_worktree_teardown` / `test_kanban_core_functionality`
(`rc=1` от `hermes pm repair`, `TEST BUG: file I/O against the REAL hermes home`,
corrupt-board) **воспроизводятся на базе без моих правок** (проверено `git stash` тех же трёх
файлов: те же 4 FAILED) — это дефекты окружения/базы, не регресс от этой карточки.

## Места в коде

- `hermes_cli/kanban_db_code_guards.py` — `ReportedCommitError`, `reported_commits()`,
  `candidate_repos()`, `_ops_root()`, `verify_reported_commits()`, `code_card_workspace_kind()`.
- `hermes_cli/kanban_db.py:2969` — вызов гейта в `complete_task`; `_gate_reported_commit()`;
  дефолт `workspace_kind` в `create_task`.
- `hermes_cli/config_defaults_kanban.py` / `config_defaults.py` — `kanban.code_card_guards`.
- `tests/hermes_cli/test_kanban_code_card_guards.py` — 10 тестов.

## Что решено намеренно иначе, чем в постановке

Постановка требовала «коммит принадлежит ветке карточки, ветка существует». Probe по 18 последним
хендоффам: 17 коммитов живы, `t_40d830b1` — ветка `wt/t_40d830b1` **законно удалена после мержа**,
коммит достижим. Требование живой ветки дало бы ложные отказы. Поэтому принимается коммит,
существующий как объект **и достижимый из какой-либо ссылки** (dangling отвергается — его съест
`git gc`), а состояние «ветка удалена, коммит достижим» — совещательное поле, не отказ.

## Не проверено вживую

Вливание в живое дерево и рестарт — по постановке общей волной, отдельным шагом оркестратора.
Эта карточка дала опубликованную ветку и доказанный код, служба не перезапускалась.
