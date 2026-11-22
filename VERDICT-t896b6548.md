# ВЕРДИКТ — t_896b6548

**Предмет:** merge-коммит `fb31df558ba8` («Защита scratch-каталогов от удаления несохранённой работы») в `feature/multiuser-access`.
**Ревьюер:** `09-independent-reviewer`, независимо от автора коммита.
**Дата:** 2026-11-22.
**Статус по Р6 канона:** `revision_required`.

```
merge          fb31df558ba8
1-й родитель   3b7eda61838
2-й родитель   558b08fddf8b
merge-base     beeb962353921c2e5bc45cc19b682fb64649b3a4
HEAD worktree  65db1ee54… (+ wip(auto)-коммиты карточки)
```

Все прогоны — собственные. Ни один вывод не взят из handoff исполнителя или из
`REPORT-scratch-workspace-unsaved-work.md`. Каждая проба поднимает изолированные
`HERMES_HOME` + `HERMES_KANBAN_HOME` в scratch-каталоге ревьюера; все унаследованные
`HERMES_KANBAN_*` пины снимаются до импорта модулей.

---

## 1. Итоговая оценка

Механизм в основе **работает и в главном направлении корректен**: чистый и полностью
запушенный каталог удаляется, каталог с неотправленными коммитами, незакоммиченными
правками, stash, без remote — сохраняется, событие `workspace_cleanup_preserved_unsaved_work`
пишется, `gc` печатает счётчик сохранённых. Все три точки вызова существуют, тесты
действительно краснеют при снятии защиты, мерж чистый, гигиена чиста.

Но заявленный в карточке принцип — **«не нашли ≠ нет», при сомнении решение всегда в
сторону сохранения** — на деле **не выполняется на пути чтения каталогов**. Там, где
обход не может прочитать подкаталог, код молча считает поддерево пустым, объявляет
каталог чистым и **удаляет его содержимое**, причём без события и без предупреждения.
Это не гипотетический край: это ровно та категория отказа, ради которой фича написана.

Плюс два самостоятельных пути, уничтожающих уже сохранённый каталог
(`hermes kanban boards rm --delete` и retention/hard-delete событий), из-за чего
«оператор найдёт и заберёт» не обеспечено.

---

## 2. Что проверено и подтверждено (своими прогонами)

### 2.1 Места защиты — существуют, все три

`_preserve_scratch_workspace` определена в `hermes_cli/kanban_db_workspace.py:458`.
Три вызова на трёх путях удаления:

| Путь | Локатор | Подтверждение |
|---|---|---|
| завершение/архив задачи | `kanban_db_workspace.py:542` (`elif _preserve_scratch_workspace(conn, task_id, wp):`) | абляция A → 9 тестов краснеют |
| отложенная уборка родителя | `kanban_db_workspace.py:672` (`if _preserve_scratch_workspace(conn, parent_id, wp):`) | абляция B → краснеет ровно `test_deferred_parent_cleanup_preserves_unsaved_scratch_workspace` |
| `hermes kanban gc` | `kanban_ops.py:409` (`if kbw._preserve_scratch_workspace(conn, row["id"], path):`) | абляция C → краснеет ровно `test_gc_does_not_delete_a_preserved_workspace` |

Наборы падений **различны** (9 / 1 / 1, пересечение — только gc-тест между A и C), то есть
три теста действительно закрепляют три разных пути, а не дублируют один. Заявленное
«7 / deferred / gc» расходится в числе (у меня 9, не 7), но расхождение в сторону
**большего** покрытия, а не меньшего.

Все независимые `shutil.rmtree` по scratch-путям, найденные grep’ом по
`hermes_cli/`, `agent/`, `gateway/`, `tools/`, `hermes_constants*.py`:
`kanban_db_workspace.py:542-544, 675` (под защитой), `kanban_db_boards.py:194`
(**без защиты**, см. Д2), `kanban_ops.py` (под защитой). Больше путей нет.

### 2.2 Направление ошибки — в обе стороны, как заявлено

Сохранение (консервативно, верно):

| Сценарий | `_scratch_workspace_unsaved_reason` | Результат |
|---|---|---|
| локальный неотправленный коммит | `commits unreachable from any remote branch` | сохранён + событие |
| незакоммиченные правки | `uncommitted changes` | сохранён |
| репозиторий вообще без remote | `no remote-tracking refs (nothing pushed)` | сохранён |
| stash | причина stash | сохранён |
| вложенный репозиторий | найден обходом | сохранён |
| обход упёрся в лимит глубины | `workspace tree too deep to verify` | сохранён |
| `git` недоступен на PATH | `cannot read git status` | сохранён + событие |
| корень workspace нечитаем на момент cleanup | (см. Д1) | сохранён, но **ценой частичного удаления** |

Удаление (обратное направление тоже работает, утечки диска нет):

- чистый и полностью запушенный клон → каталога после завершения **нет**, файлы удалены
  (`probe_pinned.json` → `clean_pushed`: `workspace_exists: false`);
- проба автора `evidence/probe_scratch_guard.py` на моём прогоне: `unsaved_local_commit`
  → каталог и файл на месте, **ровно одно** событие с путём; `clean_pushed` → каталога нет;
  итог `verdict: pass` — воспроизведён, не принят на веру.

### 2.3 Цена защиты названа и работает

- `gc` печатает счётчик: `kanban_ops.py:423` — `; {preserved_ws} preserved for unsaved git work`;
  наблюдал живьём: `GC complete: 0 workspace(s), 0 event row(s), 0 log file(s) removed; 1 preserved for unsaved git work`.
- Документация честно говорит оператору убирать вручную — `website/docs/user-guide/features/kanban.md:135`
  («Clean up such a directory by hand after recovering the work»).
- Автоматического освобождения нет — это ограничение, а не дефект, но см. Д3: найти
  каталог через 30 дней будет **нечем**.

### 2.4 Тесты и красные доказательства

`PY_DEPS`-интерпретатор, `PYTHONPATH=/home/hermes/t72venv/lib/python3.14/site-packages`,
`-p no:cacheprovider`:

- `test_kanban_scratch_unsaved_work.py` + `test_kanban_gc_retention.py` вместе: **24 passed**.
- Без абляций (база): 24 passed — набор зелёный не «случайно».
- Абляции A/B/C воспроизводятся с восстановлением файлов по `sha1sum`
  (`kanban_db_workspace.py` = `53f260fa…`, `kanban_ops.py` = `f9528b18…`).

### 2.5 Проба автора не может писать в живую доску — подтверждено враждебно

Запустил `evidence/probe_scratch_guard.py`, **унаследовав все пины воркера**
(`HERMES_KANBAN_DB=~/.hermes/kanban.db`, `HERMES_KANBAN_BOARD=default`,
`HERMES_KANBAN_WORKSPACES_ROOT=~/.hermes/kanban/workspaces`, `HERMES_KANBAN_TASK=t_896b6548`),
то есть в худшем возможном окружении:

- листинг `/home/hermes/.hermes/kanban/workspaces` до/после — **побайтово идентичен** (diff пуст);
- живая доска: `tasks = 314`, карточек с `created_by='review-probe'` — **0**,
  `PRAGMA integrity_check` = `ok`.

Вывод: пина `HERMES_KANBAN_HOME` **достаточно**, но только потому, что проба выставляет
`HERMES_HOME`/`HERMES_KANBAN_HOME` и снимает остальные пины сама. Заявленный случай
исполнителя (`t_786ba75e`, `t_b0b29c42`) воспроизведён не был — на этом коммите проба
герметична. **Ограничение:** герметичность держится на самой пробе, а не на проверке
окружения; при копировании скрипта без блока снятия пинов утечка вернётся
(у меня в первом заходе `HERMES_KANBAN_WORKSPACES_ROOT` из окружения перебил корни борды
и увёл пробные каталоги в живой корень — 5 каталогов, убраны, борда проверена).

### 2.6 Целостность мержа

`git show --stat fb31df558ba8` — **9 файлов**, 830 вставок / 6 удалений, как заявлено.
Побайтовая сверка блобов merge vs 2-й родитель по всем затронутым файлам: 6 из 7
совпадают со 2-м родителем (`SAME_AS_2ND`), `kanban.md` отличается — и это **корректно**:

- 2-й родитель **не менял** пункт «Dispatcher» относительно merge-base
  (`git diff beeb9623 558b08fd -- …kanban.md | grep -c '^+.*reaps workers'` = 0);
- 1-й родитель уже содержал более новую редакцию (`retires the retained pid…`),
  привнесённую `43c5c0917b7`;
- мерж взял новую редакцию 1-го родителя и **сохранил** исключение про scratch-репозиторий
  (`grep -c "The one exception is a git repository inside the workspace"` = 1 в результате мержа).

Потерь кода или документации при разрешении `PROGRESS.md` нет: `PROGRESS.md` одинаков
(`b0fc43d5`) во всех трёх коммитах — конфликта в **этом** мерже не было вообще.
Конфликтных маркеров `^<<<<<<<` / `^>>>>>>>` в затронутых деревьях нет.
`worktree`/`dir` и retention чекпойнтов не тронуты: в дельте только 9 файлов из 2.6.

### 2.7 Гигиена

- `ruff check --config ruff.pre-commit.toml` по `kanban_db_workspace.py`, `kanban_ops.py`,
  `test_kanban_scratch_unsaved_work.py`, `evidence/probe_scratch_guard.py` — exit 0.
- `python -m scripts.code_health --base beeb9623539` — exit 0.
- `_iter_scratch_repos`/`_child_dirs` — **новый** код (`git show beeb9623:…` — 0 вхождений),
  то есть дефект не унаследован, а привнесён этой фичей.

---

## 3. Дефекты

### Д1 — БЛОКИРУЮЩИЙ. Fail-open на нечитаемом подкаталоге: молчаливое частичное удаление

**Локаторы:** `hermes_cli/kanban_db_workspace.py:369-379` (`_child_dirs`),
`hermes_cli/kanban_db_workspace.py:394-404` (`_iter_scratch_repos`),
следствие в `kanban_db_workspace.py:542-545`.

```python
def _child_dirs(path: Path) -> list[Path]:
    try:
        with os.scandir(path) as entries:
            ...
    except OSError:
        return []            # ← нечитаемый каталог выглядит как пустой
```

`_iter_scratch_repos` трактует `[]` как «подкаталогов нет», флаг `truncated` **не**
выставляется, `_scratch_workspace_unsaved_reason` возвращает `None` = «чисто»,
`_cleanup_workspace` вызывает `shutil.rmtree(wp, ignore_errors=True)`.

Это прямое нарушение контракта, заявленного в докстринге того же модуля
(`kanban_db_workspace.py:387-389`): *«when it stops the walk early the flag says the tree
was not fully searched, so the caller can treat "not found" as "cannot tell"»*.
Флаг выставляется только по глубине, но не по ошибке доступа.

**Воспроизведено (нечитаемая середина, `/home/hermes/.../t896/probe_unreadable.txt`):**

```
ws/project/work/  — git-репозиторий с неотправленным коммитом mine.txt
chmod 000 ws/project
_iter_scratch_repos(ws) -> ([], False)
_scratch_workspace_unsaved_reason(ws) -> None
событие workspace_cleanup_preserved_unsaved_work -> НЕТ (events = ['created','completed'])
```

**Последствие хуже, чем «каталог удалён»** — это частичное удаление
(`/home/hermes/.../t896/probe_partial.txt`):

```
RESULTS.md удалён?           True   (был на месте до cleanup)
analysis/table.csv удалён?   True
неотправленный коммит цел?   True   (только потому, что поддерево нечитаемо)
preserve-событие записано?   False
```

То есть `rmtree(ignore_errors=True)` успел снести всё читаемое, уткнулся в нечитаемый
каталог, промолчал — и **нет ни события, ни предупреждения**: оператор не знает ни что
потеряно, ни что осталось. Это ровно класс отказа, ради которого писалась карточка.

**Достижимость в эксплуатации.** Требуется каталог внутри workspace, который не читает
собственный uid воркера: `chmod 000/600` от самого воркера (в т.ч. неверный `chmod` от
агента), каталог, созданный под `sudo`/`docker --user=root`, сбойный FUSE/NFS-маунт,
корень workspace снят на момент cleanup (вариант 3). Не «каждый день», но и не
синтетика: фича защищает именно несохранённую работу, а сомнение обязана трактовать
в сторону сохранения.

**Минимальное исправление** (отдельной карточкой, здесь не вношу):

1. `_child_dirs` → возвращать признак нечитаемости, например
   `tuple[list[Path], bool]` (`False` в `except OSError`), либо отдельный sentinel;
2. в `_iter_scratch_repos` при нечитаемом узле ставить `truncated = True`
   (семантика уже есть и уже даёт нужный консервативный исход —
   `test_scan_that_stops_at_the_depth_cap_preserves` доказывает, что этот путь сохраняет);
3. тест: `chmod 000` на промежуточном каталоге над репозиторием с неотправленным
   коммитом → каталог сохранён, ровно одно событие, содержимое (в т.ч. `RESULTS.md`) цело.
   В текущем наборе такого теста нет (`grep chmod|PermissionError|unreadable` по
   `test_kanban_scratch_unsaved_work.py` — 0 совпадений).

### Д2 — Путь удаления без защиты: `hermes kanban boards rm --delete` сносит сохранённый workspace

**Локатор:** `hermes_cli/kanban_db_boards.py:194` (`shutil.rmtree(d)`),
точка входа `hermes_cli/kanban_boards.py:100`.

На не-default борде scratch-каталоги живут **внутри** каталога борды:
`boards/<slug>/workspaces/<id>/` (подтверждено: `workspaces_root(board=…).startswith(board_dir(board)) == True`).
`remove_board(..., archive=False)` делает `shutil.rmtree` каталога борды целиком —
без единой проверки `_preserve_scratch_workspace`.

**Воспроизведено** (`/home/hermes/.../t896/probe_board_removal.txt`):

```
preserved at completion: True            ← защита сработала, событие записано
remove_board(archive=False) -> {'slug': 'probeboard', 'action': 'deleted'}
ws exists after: False | UNSAVED file exists after: False
```

CLI при этом печатает только `Board 'probeboard' deleted.` — ни предупреждения, ни
счёта сохранённых каталогов, ни требования подтверждения.

Защищает частично: вариант по умолчанию (`archive`) делает `rename` — безопасно.
Опасен только явный `--delete`/`boards delete`. Но карточка требовала проверить,
что «обходных путей `shutil.rmtree` для scratch не осталось» — этот остался, и он
уничтожает именно то, что фича обязалась сохранить.

**Минимальное исправление:** перед `shutil.rmtree(d)` обойти `d/workspaces/*`,
вызвать `_preserve_scratch_workspace` по каждой задаче и при непустом списке сохранённых
либо отказать (`ValueError`, который CLI уже умеет показывать), либо требовать
`--force`, печатая список путей. Плюс тест.

### Д3 — Провенанс сохранённых каталогов уничтожается: retention событий и hard-delete карточки

**Локаторы:** `hermes_cli/kanban_db.py:4195` (`DELETE FROM task_events WHERE created_at < ? …`),
`hermes_cli/kanban_db.py:4008-4012` (`_delete_task_relations` → `DELETE FROM task_events`).

Событие `workspace_cleanup_preserved_unsaved_work` — **единственный** указатель на
сохранённый каталог. Оно живёт в `task_events` и удаляется штатной ретенцией (по умолчанию
30 дней) и при hard-delete архивной карточки, тогда как сам каталог остаётся на диске
навсегда.

**Воспроизведено** (`/home/hermes/.../t896/probe_review_b.json`):

```
retention: event_rows_removed=5, events_after=[], provenance_survives=False, dir_still_on_disk=True
hard_delete: card_deleted=True, events_left=0, dir_still_on_disk=True,
             orphaned_without_provenance=True
```

Итог: через месяц на диске лежит каталог, о котором в базе нет ни следа — найти его
можно только `du`-обходом. Это делает рекомендацию документации («уберите вручную»)
неисполнимой и превращает защиту в медленную утечку диска.

**Минимальное исправление** (одно из): (а) не удалять ретенцией события этого вида
(добавить в исключение рядом с `kind != 'decomposed'`); (б) при удалении события
дописывать строку в отдельный durable-реестр сохранённых каталогов (файл/таблица),
который `gc` печатает; (в) в `delete_archived_task` отказывать, если у задачи есть
сохранённый каталог.

### Д4 — НЕ блокирующий. Результаты в `.gitignore`-путях теряются

**Локатор:** `hermes_cli/kanban_db_workspace.py` (`_scratch_workspace_unsaved_reason`, ветка
`git status`), докстринг-контракт в `kanban.md:135` («Other scratch files are removed»).

Сценарий (`/home/hermes/.../t896/probe_gaps.txt`, GAP 1): клон чист и полностью запушен,
воркер пишет `out/report.csv`, а `out/` в `.gitignore` → `git status --porcelain` пуст →
причина `None` → каталог удалён, `report.csv` исчез. Для аналитических задач, где
результат по соглашению не коммитится, это реальная потеря. Формально соответствует
документации, поэтому не блокирую, но фиксирую как остаточное ограничение: **защита
покрывает только git-видимое состояние, а не файлы вне индекса**.

### Д5 — НЕ блокирующий. Репозиторий под именем из `_SCRATCH_REPO_SCAN_SKIP` не находится

**Локатор:** `hermes_cli/kanban_db_workspace.py:362-365` (`_SCRATCH_REPO_SCAN_SKIP`).

Репозиторий, вложенный в `.venv`/`node_modules`/`site-packages`, обходом не виден
(`probe_gaps.txt`, GAP 2: `_iter_scratch_repos -> ([], False)`, `w.txt` удалён).
Оправдано как защита от дорогого обхода, но при вендоринге через `git clone` в `.venv`
работа потеряется. Назвать в документации.

### Д6 — НЕ блокирующий. Ложное сохранение на глубоком не-repo дереве

**Локатор:** `hermes_cli/kanban_db_workspace.py:400-402`.

Дерево глубже 8 уровней без единого репозитория сохраняется с причиной
`workspace tree too deep to verify`, хотя несохранённого там нет
(`probe_gaps.txt`, GAP 4: `workspace kept although nothing unsaved: True`).
Направление консервативное и потому приемлемое; вместе с Д3 это и есть механизм
накопления мусора. Фиксирую как ограничение, не как дефект.

### Д7 — Косметика. Дублирование события при каждом `gc`

**Локатор:** `kanban_ops.py:409` + запись события.

Каждый прогон `gc` по уже сохранённой карточке пишет **новое** событие:
после complete+archive — 2, после трёх прогонов `gc` — 5 (`probe_gaps.txt` GAP 5
и повторная проба `dup events`: 2 → 3 → 4 → 5). `task_events` растёт линейно по
прогонам `gc`. Идемпотентности нет; на корректность не влияет.

---

## 4. Остаточные ограничения (принять или назвать)

1. **Автоматического освобождения нет** — сохранённые каталоги убирает только оператор;
   при Д3 найти их через 30 дней нечем. Цена: медленная утечка диска.
2. **Защита видит только git-состояние** — `.gitignore`-результаты, артефакты вне
   индекса и нечитаемые поддеревья вне её области (Д1, Д4).
3. **Герметичность пробы держится на самой пробе**, а не на валидации окружения:
   `HERMES_KANBAN_WORKSPACES_ROOT` из окружения перебивает корни борды. Для скрипта в
   `evidence/` это приемлемо, для повторного использования — нет.
4. **`worktree`-режим не затронут** — `_defer_shared_worktree_cleanup` и
   `_cleanup_worktree_workspace` в дельте не менялись; сохранение worktree-каталогов
   обеспечивается отдельным механизмом, здесь не проверялся по существу.
5. Частота срабатывания Д1 в проде **не измерена**: дефект доказан на публичном API
   (create → set_workspace_path → complete), но статистики по живым каталогам нет.

---

## 5. По пунктам карточки

| Пункт | Вердикт |
|---|---|
| 1. Наличие и места защиты; обходных `rmtree` не осталось | **частично**: три вызова есть и абляции подтверждают; **остался** путь `kanban_db_boards.py:194` (Д2) |
| 2. Направление ошибки: сомнение → сохранение; чистый+запушенный → удаление | **не подтверждено** для нечитаемых каталогов (Д1); в остальных ветвях подтверждено в обе стороны |
| 3. Цена защиты: как освобождать, печатает ли `gc`, что с накопленными без remote | **подтверждено с ограничениями** — счётчик печатается, документация честна; провенанс недолговечен (Д3) |
| 4. Тесты и красные доказательства (7 / deferred / gc, разные) | **подтверждено** (9 / 1 / 1, наборы различны); покрытия permission-denied нет |
| 5. Живая проба, герметичность относительно живой доски | **подтверждено** враждебным прогоном с унаследованными пинами: живой корень и борда не тронуты |
| 6. Целостность мержа: 9 файлов, `PROGRESS.md`, worktree/dir/retention | **подтверждено**: 9 файлов, потерь нет, `PROGRESS.md` не конфликтовал |
| 7. Гигиена: ruff, code_health | **подтверждено**: exit 0 / exit 0 |

---

## 6. Что нужно для перевода в `approved*`

Минимум (Д1) — без него фича не соответствует собственному заявленному принципу:

1. `_child_dirs` / `_iter_scratch_repos`: нечитаемый узел ⇒ `truncated = True`
   (консервативный исход уже реализован и протестирован глубиной);
2. тест на `chmod 000` над репозиторием с неотправленным коммитом: каталог сохранён,
   ровно одно событие, **читаемое содержимое цело** (это отличает исправление от
   «просто оставить каталог, снести файлы»);
3. Д2 — защита в `remove_board` перед `rmtree` (отказ либо `--force` со списком путей);
4. Д3 — сохранить провенанс: исключение в ретенции либо durable-реестр.

Д4–Д7 — по желанию, отдельными пунктами документации/карточки.

---

## 7. Артефакты

Все — `/home/hermes/.hermes/profiles/09-independent-reviewer/cache/scratch/t896/`:

| Файл | Содержание |
|---|---|
| `probe_unreadable.txt` | Д1: нечитаемая середина и нечитаемый корень |
| `probe_partial.txt` | Д1: частичное удаление, читаемые файлы уничтожены, события нет |
| `probe_board_removal.txt` | Д2: `remove_board(archive=False)` уничтожает сохранённый workspace |
| `probe_review_b.json` | Д3: retention и hard-delete стирают провенанс |
| `probe_gaps.txt` | Д4/Д5/Д6/Д7 |
| `probe_pinned.json` | пункт 5: проба автора с унаследованными пинами |
| `probe_nogit.txt` | `git` недоступен ⇒ сохранение (fail-closed) |
| `live_ws_before.txt` / `live_ws_after.txt` | живой корень до/после: идентичен |
| `probes/probe_review_t896.py`, `probes/probe_review_t896b.py` | скрипты проб |
| `ablate.py`, `kanban_db_workspace.py.orig`, `kanban_ops.py.orig` | абляции и эталоны для восстановления |

Абляции выполнялись в снапшоте `git archive HEAD` (`snap/`), не в worktree и не в живом
дереве; файлы восстанавливались с проверкой `sha1sum`
(`kanban_db_workspace.py` = `53f260fa…`, `kanban_ops.py` = `f9528b18…`).

Живая доска `~/.hermes/kanban.db` моими прогонами не изменялась: карточек
`created_by='review-probe'` — **0**, карточек с заголовками моих проб — **0**,
`PRAGMA integrity_check` = `ok`. Счётчик задач за время ревью изменился (314 → 319)
исключительно за счёт живого шлюза: все 16 карточек, созданных за последние 2 часа, —
оркестраторские (`[ДИСК]`, `[БЭКЕНД]`, `[RAG]`, `КРОНЫ`), ни одной пробной.
Живой корень workspace — 49–50 каталогов, пробных нет.
