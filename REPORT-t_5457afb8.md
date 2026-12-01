# t_5457afb8 — предохранитель читает текст сдачи, а не только `metadata`

## Что было не так

`hermes_cli/kanban_db_code_guards.py:147 reported_commits()` читал только ключи
`metadata`. Исполнители (и оркестратор) называют коммит в `summary`/`result` — поэтому
`t_f73bae50` с фантомным `4e80b1731155…` в тексте закрылась молча.

## Что сделано

`hermes_cli/kanban_db_code_guards.py`

- `reported_prose_commits(text, field)` — разбор текста сдачи. Правила узкие намеренно,
  ложный отказ дороже пропуска:
  - только **полные 40-hex** (`FULL_SHA_RE`). Короткие (`fe162873`, `4b0cf32`,
    `4e80b1731155`) не заявка: их сверяет человек, и git резолвит их неоднозначно
    между репозиториями;
  - хеш считается заявкой, только если маркер (`commit`, `коммит`, `sha`, `хед`) стоит в
    **той же строке** либо в пределах `CLAIM_WINDOW = 200` символов **внутри того же
    абзаца**. Упоминание «правка от `<sha>`» в разделе «контекст» заявкой не является;
  - несколько хешей — проверяются все; отказ при первом несуществующем, в сообщении
    назван хеш, поле (`result`/`summary`) и строка, где он найден.
- `verify_reported_commits(..., result=..., summary=...)` — текст сдачи читается **только
  для код-профилей** (`kanban.code_card_guards.profiles`: 02-hermes-platform,
  03-software-engineer, 15-sre-qa). Карточка документного профиля, цитирующая sha, не
  получает отказа.
- Хеш из текста, существующий в любом видимом репозитории, **пропускается молча**, даже
  если он старый, чужой или висячий (`dangling`). Строгий «только достижимый» остаётся у
  заявки из `metadata`, где доказательство сильнее.
- Отказ — тот же класс `ReportedCommitError`, статус не меняется, событие
  `completion_blocked_missing_commit` пишется в отдельной транзакции.

`hermes_cli/kanban_db.py` — `_gate_reported_commit()` и точка вызова в `complete_task`
(строка 2969) пробрасывают `result`/`summary` в предохранитель.

## Тесты

`tests/hermes_cli/test_kanban_code_card_guards.py`: 10 → **15 passed** (круг 1), круг 2 — **18 passed**.

| Тест | Что доказывает |
|---|---|
| `test_prose_claim_of_missing_commit_is_refused` | фантом 40-hex рядом со словом «коммит» в `result` → `ReportedCommitError`, статус не `done`, событие `completion_blocked_missing_commit`, события `completed` нет; в сообщении — хеш, «тексте сдачи», поле и строка |
| `test_prose_mention_of_a_real_old_commit_does_not_block` | существующий старый sha в разделе «Контекст» (абзац без маркера) → карточка закрывается |
| `test_short_sha_in_prose_is_not_a_claim` | `fe162873`, `4b0cf32`, `4e80b1731155` рядом с маркером → закрытие проходит |
| `test_prose_gate_is_inert_for_non_code_profiles` | документный профиль с фантомным sha в тексте → закрытие проходит |
| `test_prose_parser_takes_only_marked_full_hashes` | юнит-проверка узости: маркеры в строке/абзаце, отсутствие маркера, маркер в другом абзаце, сокращения |

Соседние наборы (9 файлов, включая core/boards/worktree_teardown/empty_completion/
live_claim/pr_acceptance/board_isolation/scratch_unsaved):
**117 passed, 3 failed**. Эти 3 падения — окружение, не регресс: те же три теста красные
в соседнем дереве `t_fdc3b66c` на том же базовом коммите (`1e66cd24ad04`), причина —
`tests/home_io_guard.py` ловит I/O по `<worktree>/.git/.../hermes-update-pull` при импорте
`gateway.run` (в `hermes_bootstrap._settle_interrupted_update`). Это уже было в отчёте
`t_ca2e3a1c` как «пре-существующие 4 падения — окружение».

### Мутация (критерий 6)

`reported_prose_commits` → `return []` (разбор текста отключён):

- юнит-уровень: **2 failed / 13 passed** —
  `test_prose_claim_of_missing_commit_is_refused`,
  `test_prose_parser_takes_only_marked_full_hashes`;
- живая доска (`.probe_mutation_live_board.py`): `t_f73bae50` → `ACCEPTED / done`,
  `CRIT4a live prose phantom refused: False`. То есть краснеет именно критерий 4, а не
  только тест.

Восстановлено → 15 passed.

## Критерий 4: прогон на копии живой доски

`scratch_acceptance_prose_board_copy.py` — копия `/home/hermes/.hermes/kanban.db` в
временный `HERMES_HOME`, живая доска не пишется. У обеих карточек взят **их настоящий
текст сдачи** (`task_runs.summary`), ключи `commit` вычищены из `metadata`, sha дописан в
текст — то есть проверяется именно прозовый путь. Перед этим факт проверен git'ом
независимо от предохранителя.

```
ops checkout: /home/hermes/workspaces/01-orchestrator/ops
git cat-file -t phantom 4e80b1731155639821fde4bf51c39e7f3b1412f6: (missing)
git cat-file -t ops a8617332f6a8cb02cc45fb195b02db802bd1aa42: commit

== t_f73bae50
    REFUSED
    ReportedCommitError
    заявленный коммит не найден в репозитории: 4e80b1731155639821fde4bf51c39e7f3b1412f6
    (объект не найден ни в одном репозитории (найден в тексте сдачи, поле result:
    «Коммит 4e80b1731155639821fde4bf51c39e7f3b1412f6, ветка wt/t_47ab94e6.»):
    /home/hermes/.hermes/hermes-agent, /home/hermes/workspaces/01-orchestrator/ops)
    — карточка t_f73bae50 не закрыта
    running
    events tail: ['worker_result','commented','claimed','completion_blocked_missing_commit']
    blocked_missing_commit: True

== t_e7b45598
    ACCEPTED
    True
    done
    events tail: ['completed','worker_result','claimed','completed']
    blocked_missing_commit: False

CRIT4a live prose phantom refused: True
CRIT4b live legit ops commit closes : True
```

## Круг 2 (после вердикта ревьюера 09): дерево/blob больше не ложный отказ

### Дефект

Ревьюер нашёл и оркестратор воспроизвёл: цикл прозовых заявок решал через
`_commit_state()` (`git cat-file -e <sha>^{commit}`). Для существующего объекта-`tree`
или `blob` это «missing» → `ReportedCommitError` на честной сдаче («merge-коммит X,
дерево Y»; «sha Z (blob содержимого …)»). Нарушено требование карточки №3: существующий
в любом видимом репозитории хеш пропускается молча, **тип значения не имеет**.

### Исправление

- `_object_exists(repo, sha)` — `git cat-file -e <sha>` **без** `^{commit}`: проверяется
  наличие объекта любого типа.
- Цикл прозовых заявок использует `_object_exists`; отказ остаётся только когда объекта
  нет вовсе (фантом). Строгий «достижимый коммит» сохранён для заявки из `metadata`, где
  доказательство сильнее (dangling-коммит в `metadata` по-прежнему отказ).
- Маркер `хед` теперь с обеих сторон границы слова: «в хедере указан `<sha>`» —
  повествование, не заявка (добавлен тест).
- Докстринг `verify_reported_commits` приведён к фактическому правилу.

### Тесты: 15 → 18 passed

| Новый тест | Что доказывает |
|---|---|
| `test_prose_tree_beside_the_merge_commit_closes_the_card` | `result` «merge-коммит <sha>, дерево <tree>» → карточка закрывается (объекты реальные) |
| `test_prose_blob_sha_is_not_a_lost_claim` | `result` «sha <blob> (blob содержимого …)» → карточка закрывается |
| `test_marker_inside_a_word_does_not_make_a_claim` | «В хедере указан <фантом>» → закрытие проходит (маркер не срабатывает) |

### Мутация круга 2

`_object_exists` подменён на «только коммит» (`_commit_state != "missing"`):
**2 failed / 16 passed** — ровно
`test_prose_tree_beside_the_merge_commit_closes_the_card` и
`test_prose_blob_sha_is_not_a_lost_claim`; тест фантома остаётся зелёным (проверка
сужена, а не выключена). Мутация «разбор текста выключен» (`reported_prose_commits → []`)
по-прежнему: **2 failed / 16 passed** —
`test_prose_claim_of_missing_commit_is_refused`,
`test_prose_parser_takes_only_marked_full_hashes`; живая доска `CRIT4a: False`.

### Критерий 4 на копии живой доски — добавочные сценарии

Кроме A (фантом → отказ) и B (законный ops-коммит → закрытие) проверены два честных
случая из вердикта, каждый на своей свежей копии доски:

```
git cat-file -t commit a8617332f6a8cb02cc45fb195b02db802bd1aa42: commit
git cat-file -t tree   99837f3fc96a8f6314d50cc1c9477bdc125541f5: tree
git cat-file -t blob   a2a8cd2e342b3bacf69db9b047b58a1aaa73d239: blob

== tree beside merge commit:  ('ACCEPTED', True, 'done')
== blob as byte evidence:     ('ACCEPTED', True, 'done')
CRIT4c tree-beside-merge closes: True
CRIT4d blob-sha closes          : True
```

A и B перепрогнаны на исправленном коде: `CRIT4a: True`, `CRIT4b: True`
(`scratch_acceptance_prose_board_copy.py`). Замер ложных отказов: 586 карточек
код-профилей, 9 с заявкой в тексте, **0** отказов.

## Проверка на ложные отказы (не было в критериях, но иначе риск не измерен)

`scratch_sweep_prose_false_refusals.py` — read-only проход по всем историческим карточкам
код-профилей живой доски: 585 карточек, у 9 хеш назван в тексте; **0** получили бы
отказ. (Первый прогон показал 9 «отказов» — артефакт самого замера: я не передал
`default_workdir` доски, и репозиторий hermes-agent не попадал в список кандидатов.
С исправленным замером — 0.)

## Что осталось

- Вливание в живую голову — общей волной оркестратора (карточка прямо запрещает
  вливать самостоятельно).
- `manual_review`: после волны убедиться на живой доске, что честная карточка с
  коммитом в тексте закрывается.
