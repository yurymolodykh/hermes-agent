# ВЕРДИКТ — t_b8354ec6

**Предмет:** приёмка исправлений Д1+Д2 (ветка `wt/t_96d65020`, финальный коммит `c245075f1c3`
второго круга, влит merge-коммитом `cc9e0d15b98` в `feature/multiuser-access`).
Сверка с вердиктом-основанием `/home/hermes/.hermes/kanban/workspaces/t_896b6548/VERDICT-t896b6548.md`.

**Проверяющий:** `09-independent-reviewer`, модель `letovo/deepseek-v4-flash` (не подменялась).
Все утверждения ниже — мои собственные прогоны, не отчёт исполнителя. Пробы и снапшоты:
`/home/hermes/.hermes/profiles/09-independent-reviewer/cache/scratch/t_b8354ec6/`.

## СТАТУС: `revision_required`

Продуктовое поведение Д1 и Д2 подтверждено полностью, абляции красные на слитом дереве.
Один дефект P2 — в новом тесте второго круга: он пишет git-identity в `.git/config`
объемлющего репозитория и падает вне git-дерева. Правка — одна строка в тест-файле,
поверх верхушки цели; **revert merge-коммита `cc9e0d15b98` не нужен и не рекомендуется**.

---

## 1. Совместимость с целевой веткой — ПОДТВЕРЖДЕНО

* Цель на момент проверки: `feature/multiuser-access` = `c990644921b`, локальная и
  `ours/feature/multiuser-access` совпадают. (В тексте карточки указан `5c88a75fa94` — устарело,
  цель ушла вперёд двумя merge-коммитами; на выводы это не влияет.)
* `41b7133634d` — предок цели (`git merge-base --is-ancestor` → да).
* Все 10 файлов карточки побайтово совпадают в `41b71336` / `c22f1fd` / `3e18957` /
  `b5d4384` / `c990644` / моём `HEAD` (сверка по blob-hash):
  `kanban_db_workspace.py 78b4ca8`, `kanban_db_boards.py 19ec077`, `kanban_boards.py 9e02c9d`,
  `kanban_parser.py b23ee2a`, `plugin_api.py 9880f55`, `test_kanban_board_delete_guard.py
  eb90d21`, `test_kanban_scratch_unsaved_work.py 62d29f9`,
  `test_kanban_board_lifecycle_api.py c7d4b80`, `cli-commands.md bcdb987`, `kanban.md 45313d3`.
  Ни один файл карточки в цели не переписан и не откачен.
* **Откатов чекпойнт-кода нет:** `agent/kanban_budget_checkpoint.py` = `b9ef180` и в цели, и в
  моём HEAD (в базе `d3a800b`); `agent/turn_iteration_prep.py` = `aa4882d`. Позднейшие коммиты
  цели (`7330d99f5e0` и др.) только добавляют, ничего из карточки не снимают.
* Тесты на слитом дереве (`git archive feature/multiuser-access` → `tgt2`,
  `HERMES_HOME` в scratch, uid 1001):
  `test_kanban_board_delete_guard.py` + `test_kanban_scratch_unsaved_work.py` +
  `test_kanban_gc_retention.py` → **37 passed, 0 failed (70.61 s)**.

## 2. Д1 — нечитаемый узел больше не «чисто» — ПОДТВЕРЖДЕНО

Проба `probe_d1_full.py`, изолированные `HERMES_HOME`/`HERMES_KANBAN_HOME`, вычищены
`HERMES_KANBAN_DB/BOARD/WORKSPACES_ROOT/TASK`, `HERMES_DELEGATED_CHILD_CONTEXT`,
`HERMES_KANBAN_WORKSPACE/BRANCH`. Один и тот же скрипт прогнан по слитому дереву и по
базе `0a50140d892` (`snapBase`).

| случай | слитое дерево | база `0a50140d892` |
|---|---|---|
| **A.** нечитаемая середина `mid/` над клоном с неотправленным коммитом | каталог цел, **1** событие `workspace_cleanup_preserved_unsaved_work`, `notes.md` и `results/t.csv` **целы**, репозиторий и его коммит целы | каталог цел, **0** событий, `notes.md` и `results/t.csv` **уничтожены** (остался только запертый `mid/`) |
| **B.** нечитаемый корень рабочего каталога | каталог цел, **1** событие, `readme.txt` цел | **0** событий (файлы уцелели лишь потому, что `rmtree` не смог войти в запертый корень — это не защита, а случайность) |
| **C.** нечитаемый отдельный подкаталог без git | каталог цел, **1** событие, `keep.txt` и `data.bin` целы | **0** событий, `keep.txt` **уничтожен** (уцелел только запертый `data.bin`) |
| **обратное:** чистый, полностью запушенный клон (корневой и вложенный в `sub/`) | каталог удалён, 0 событий | каталог удалён, 0 событий |

Что это доказывает:

* Требование «нечитаемое = не знаю» выполнено: ровно одно событие на каталог, состояние
  не «чисто».
* **Целость читаемого содержимого** — именно то, что отличает исправление от прежнего дефекта:
  на базе событий 0 и соседние файлы снесены, на слитом дереве они на месте байт-в-байт.
* Обратное направление не сломано: чисто запушенный клон удаляется (утечки диска нет).
* Случай B на базе не разрушителен по механической причине (запертый корень не даёт `rmtree`
  обойти себя) — я фиксирую это честно: дискриминирующим признаком для B служит счётчик
  событий (1 против 0) и требование сохранять каталог явно, а не фактическое выживание файлов.

Код: `hermes_cli/kanban_db_workspace.py:369` `_child_dirs → (list, bool)`,
`:394` `_iter_scratch_repos → (repos, Optional[str])`, `:412-414` — флаг «нечитаемо» доходит до
вердикта, `:508` — запись события.

## 3. Д2 — `remove_board` — ПОДТВЕРЖДЕНО

Пробы `probe_cli_d2.py`, `probe_cli_d2b.py`, `probe_plain.py` — через настоящий CLI
(`from hermes_cli.main import main; main()`), а не через прямой вызов функции; изолированные
`HERMES_HOME`/`HERMES_KANBAN_HOME`; общий `/home/hermes/.hermes/kanban/boards` после прогонов
содержит только `default` (проверено).

* **Отказ** `boards rm <slug> --delete`: exit 1, текст
  `kanban boards rm: board 'cliref' holds scratch workspaces with unsaved work that exists
  nowhere else (<абсолютный путь к ws>); recover them first, or re-run with --force to delete
  the board anyway` — путь назван, подсказка названа. Рабочий каталог и файл `keep.txt`
  («precious») целы после отказа.
* **Повторяемость:** три отказа подряд → 3 события, дерево цело
  (`{"events_after_3_refusals": 3, "ws_intact": true}`).
* **`--force`:** exit 0, печатает `Deleted scratch workspaces with unsaved work (--force):`
  и полный путь, затем `Board 'forceref' deleted.`; борда удалена, ws удалён (ожидаемо — это и
  есть явный обход).
* **`archive=True` не изменился:** `Board 'archref' archived → .../boards/_archived/archref-<ts>`
  + текст про восстановление; работа внутри переехала с деревом
  (`_archived/archref-<ts>/workspaces/<tid>/clone/w.txt`), старый путь исчез.
* **`default`:** `kanban boards rm: the 'default' board cannot be removed`, exit 1.
* **Обычная борда без сохранённых каталогов:** `Board 'plain' deleted.` exit 0 — нового трения нет.
* **Борда, у которой в рабочем каталоге только чистый запушенный клон:** `Board 'cleanpushed'
  deleted.` exit 0, ws удалён — guard не превратился в «не удаляется ничего».
* **Порядок мутаций (П3 второго круга):** при отказе `pin_before == pin_after` (`pinb`), борда
  и ws целы. На базе тот же сценарий: `pin_before=pinb → pin_after=default` — то есть
  отказ стоил оператору активной борды. Исправление подтверждено кодом и прогоном:
  guard на `kanban_db_boards.py:248-253`, `clear_current_board()` на `:258`,
  `_INITIALIZED_PATHS.discard` на `:262` — отказ стоит до обеих мутаций.
* Дашборд: `plugins/kanban/dashboard/plugin_api.py:1516-1529` прокидывает `force` в
  `remove_board`, `ValueError` → 400 через `_value_error_400()`.
* CLI-разбор: `hermes_cli/kanban_parser.py:117` добавляет `--force`; на базе парсер отвечает
  `error: unrecognized arguments: --force`, exit 2 (флага не было).

## 4. Обходных путей `rmtree` нет — ПОДТВЕРЖДЕНО

Собственный grep `shutil.rmtree|\.rmtree(` по `hermes_cli/ agent/ gateway/ plugins/`, каждый
боевой вызов разобран:

| локатор | защита |
|---|---|
| `kanban_db_workspace.py:566` (завершение задачи) | `_is_managed_scratch_path` → `_defer_shared_workspace_cleanup` → `_preserve_scratch_workspace`; иначе rmtree |
| `kanban_db_workspace.py:695` (отложенная уборка родителя) | те же три проверки |
| `kanban_ops.py:412` (`gc`) | containment + defer + `_preserve_scratch_workspace`; `test_gc_does_not_delete_a_preserved_workspace` закрепляет |
| `kanban_db_boards.py:293` (`remove_board`) | достижим только после guard'а `:248` либо при `force=True` |
| `agent/kanban_budget_checkpoint.py:461` (временный scratch-каталог чекпойнта) | удаляет **свой** `mkdtemp`-каталог, не пользовательские данные — безопасно |
| `plugins/kanban/` | `rmtree` не встречается вовсе |

Других путей удаления рабочих каталогов нет: `_cleanup_worktree_workspace` работает с
git-worktree (освобождает через `git worktree remove`, не rmtree пользовательского дерева).

## 5. Абляции — тесты действительно ловят регресс — ПОДТВЕРЖДЕНО

Всё снято на **слитом дереве** (копия `git archive feature/multiuser-access`, правка только в
копии, продуктовое дерево не тронуто):

| вариант | результат |
|---|---|
| контроль, дерево без правок | **27 passed** (`delete_guard` + `scratch_unsaved_work`) |
| **A**: `_child_dirs` возвращён к базовому fail-open (`except OSError: return [], False`) | **2 failed** — `test_unreadable_subdirectory_preserves_whole_workspace`, `test_unreadable_workspace_root_preserves_workspace`; 25 passed |
| **B**: снят pre-delete отказ в `remove_board` | **5 failed** — `test_hard_delete_refuses_and_keeps_unsaved_scratch_work`, `test_unreadable_workspace_root_also_vetoes_the_delete`, `test_cli_reports_the_refusal`, `test_refusal_does_not_clear_the_active_board`, `test_cli_refusal_keeps_the_active_board`; 22 passed |

То есть: нечитаемость → красный, guard → красный, ровно в тех тестах, которые за неё отвечают.
Падения не «шумные»: остальные 22/25 остаются зелёными.

## 6. `chmod 000` возвращается в `finally` — ПОДТВЕРЖДЕНО

* `tests/hermes_cli/test_kanban_scratch_unsaved_work.py:247` `_lock`, `:256` `_unlock` —
  внутри `try/finally` в каждом тесте (`:273-292`, `:299-306`).
* `tests/hermes_cli/test_kanban_board_delete_guard.py:178` `chmod(0o000)`, `:184-185`
  `finally: root.chmod(0o755)`.
* Поиск мусора после всех прогонов: `find <scratch> -type d -perm 000` — пусто; каталоги
  превращаются в 755 и удаляются.
* Прогоны шли от uid **1001** (не root), поэтому permission-сценарии реально исполнялись,
  а не скипались.

## 7. Чистота дельты — ПОДТВЕРЖДЕНО С ОГРАНИЧЕНИЕМ (P3)

* Дельта `0a50140d892..41b7133634d` — 29 файлов: 10 файлов карточки + два теста + 18 файлов
  `durable/t_96d65020/` + `PROGRESS-t_96d65020.md`. Посторонних продуктовых файлов нет.
* `durable/t_96d65020/`: 18 файлов, 116K. Копий исходников **нет** — три `.py`
  (`run_pytest.py`, `smoke_boards_rm.py`, `smoke_unreadable_dir.py`) имеют собственные md5,
  не совпадающие ни с одним продуктовым файлом. `.gitignore` внутри каталога закрывает
  только временные `home/`, `kanbanhome/`, `d1home/`, `d1kanban/`, `__pycache__/`.
* `wip`-мусора не осталось: `__pycache__` в индексе нет, `PROGRESS.md` в индексе цели нет
  (`3e18957` снял журналы, `.gitignore:345-346` их закрывает; `c990644` снял
  `PROGRESS-t_96d65020.md`). Проверено `git ls-tree` по цели.
* **Ограничение P3:** `durable/t_96d65020/` (evidence + карточные скрипты) лежит **в
  продуктовом дереве** цели, хотя ни `.gitignore`, ни `AGENTS.md`, ни `website/docs` не
  описывают `durable/` как принятое место для карточных артефактов, и других `durable/<card>/`
  в истории цели нет. Приёмку не блокирует (каталог изолирован, ничего не импортирует,
  ничего не ломает), но это единичное соглашение — либо его закрепить в `.gitignore`/доке,
  либо вынести evidence из продуктового дерева.

## 8. Гигиена — ПОДТВЕРЖДЕНО, кроме одного пункта (см. дефект)

* `ruff check --config ruff.pre-commit.toml` по 8 изменённым файлам + трём `durable/*.py` →
  `All checks passed!` (ruff 0.15.22; в venv `python -m ruff` отсутствует — модуль не
  установлен в `4831fa747fdf4be5bdbe97803c50d69e`, использован `/home/hermes/.local/bin/ruff`).
* `python -m py_compile` по тем же 11 файлам → **PYCOMPILE_OK**.

---

## ДЕФЕКТ (единственный, P2) — тест пишет git-identity в чужой `.git/config`

**Локатор:** `tests/plugins/test_kanban_board_lifecycle_api.py:97-100`

```python
for args in (("init", "-b", "main", str(repo)), ("config", "user.email", "t@example.com"),
             ("config", "user.name", "t")):
    subprocess.run(["git", *args], check=True, capture_output=True, timeout=60,
                   encoding="utf-8", errors="replace")          # ← нет cwd=repo
```

Первые три команды выполняются **в текущем каталоге pytest**, а не в `repo` (в следующем
цикле `:102-104` `cwd=repo` уже есть — там всё правильно).

**Доказано** (`probe_pollute.py`): репозиторий с `user.email=honest-dev@example.org` /
`user.name="Honest Dev"` после прогона одного этого файла получает
`t@example.com` / `t`. В каталоге без `.git` тест падает:
`subprocess.CalledProcessError: Command '['git','config','user.email','t@example.com']'
returned non-zero exit status 128` — при прогоне снимка `feature/multiuser-access` из
не-git-каталога это дало `41 passed, 1 failed` вместо 42 зелёных.

**Почему это P2, а не косметика:** (1) тест негерметичен и мутирует конфигурацию того
репозитория, из которого его запустили — в общем дереве платформы именно так и появились
`[user] email = t@example.com / name = t`, а коммиты в стволе подписаны этим адресом;
(2) он падает вне git-дерева, то есть ломает воспроизводимость прогона из архива/снимка.
Продуктового поведения не касается: Д1/Д2 верны независимо от него.

**Минимальная правка (одна строка), карточкой поверх верхушки цели:**
добавить `cwd=` в первый вызов — либо разделить цикл:

```python
subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True,
               timeout=60, encoding="utf-8", errors="replace")
for args in (("config", "user.email", "t@example.com"), ("config", "user.name", "t")):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, timeout=60,
                   encoding="utf-8", errors="replace")
```

После правки: прогон из не-git каталога должен давать 5 passed, а `.git/config` объемлющего
репозитория — не меняться. Отдельно стоит вернуть в `/home/hermes/.hermes/hermes-agent/.git/config`
исходную identity (сейчас там `t@example.com` / `t` — это побочный эффект, не часть карточки;
правит владелец дерева, не эта карточка).

## Рекомендация по слиянию

**Не откатывать merge-коммит `cc9e0d15b98`.** Продуктовый код Д1/Д2 в цели корректен и
подтверждён; единственный дефект — одна строка в тест-файле. Путь: карточка на исправление
поверх `c990644` (правка `:97-100` + прогон из не-git каталога как критерий приёмки).

## Незакрытые пункты

* `manual_review`: восстановление исходной git-identity в общем
  `/home/hermes/.hermes/hermes-agent/.git/config` — вне полномочий ревьювера (менять общее
  дерево запрещено), выполняет владелец.
* Не проверялось (за пределами карточки): ретенция старых `_archived/`-бордов и ретенция
  `wip-*.tar.gz` — другой предмет.
* Чекпойнт-стор профиля недоступен (`PruneError: checkpoint store is busy:
  /home/hermes/.hermes/profiles/09-independent-reviewer/checkpoints`) — прогон не откатываем;
  страховка: все пробы и их вывод лежат в scratch, вердикт — этот файл.
