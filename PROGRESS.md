# PROGRESS — t_896b6548 (пост-фактум приёмка fb31df558ba8)

## Состояние: ЗАВЕРШЕНО. Вердикт вынесен и записан.

* Вердикт: `/home/hermes/.hermes/hermes-agent/.worktrees/t_896b6548/VERDICT-t896b6548.md`
  (sha256 `b181b012f0f53f49…`).
* Форма по Р6: **`revision_required`** — 1 блокирующий дефект (Д1) + 2 неблокирующих
  потери данных (Д2, Д3) + 4 ограничения.
* Проверяемый merge: `fb31df558ba8`; 1-й родитель `3b7eda61838`; 2-й `558b08fddf8b`;
  merge-base `beeb962353921c2e5bc45cc19b682fb64649b3a4`.

Замечание: предыдущее содержимое этого файла относилось к другой карточке
(t_4cb8f83b, перенос двух апстрим-фиксов) — заменено, т.к. не описывает текущую работу.

## Сделано (всё своими прогонами, не по отчёту исполнителя)

1. Места защиты: три вызова подтверждены (`kanban_db_workspace.py:542`, `:672`,
   `kanban_ops.py:409`). Абляции A/B/C на снапшоте `git archive HEAD`: падения
   9 / 1 / 1, наборы тестов различны.
2. Направление ошибки: сохранение подтверждено для commit/uncommitted/stash/no-remote/
   nested/depth/git-missing; удаление чистого+запушенного подтверждено.
3. Тесты: 24 passed (14 + 10) в снапшоте и на HEAD; ruff exit 0; code_health exit 0.
4. Проба автора прогнана с УНАСЛЕДОВАННЫМИ пинами воркера — живой корень и живая борда
   не тронуты (`live_ws_before/after` идентичны, `created_by='review-probe'` = 0).
5. Мерж: 9 файлов; блобы merge vs 2-й родитель — 6/7 SAME_AS_2ND, `kanban.md`
   отличается корректно (2-й родитель не менял пункт Dispatcher; 1-й имел более новую
   редакцию); `PROGRESS.md` одинаков во всех трёх коммитах — конфликта не было.

## Найденные дефекты (локаторы)

* **Д1 блокирующий** `kanban_db_workspace.py:369-379` + `:394-404` → `except OSError: return []`
  не ставит `truncated` ⇒ нечитаемый подкаталог = «чисто» ⇒ `rmtree` частично удаляет
  читаемое, без события. Пробы `probe_unreadable.txt`, `probe_partial.txt`.
* **Д2** `kanban_db_boards.py:194` `shutil.rmtree(d)` в `remove_board(archive=False)`
  уничтожает сохранённый workspace на не-default борде. `probe_board_removal.txt`.
* **Д3** `kanban_db.py:4195` (retention) и `:4008-4012` (hard-delete) стирают событие —
  единственный провенанс каталога. `probe_review_b.json`.
* **Д4** `.gitignore`-результаты теряются; **Д5** репо под `_SCRATCH_REPO_SCAN_SKIP`;
  **Д6** ложное сохранение на дереве глубже 8; **Д7** дублирование события каждый gc.

## Артефакты

`/home/hermes/.hermes/profiles/09-independent-reviewer/cache/scratch/t896/`:
`probe_unreadable.txt`, `probe_partial.txt`, `probe_board_removal.txt`,
`probe_review_b.json`, `probe_gaps.txt`, `probe_pinned.json`, `probe_nogit.txt`,
`live_ws_before.txt`, `live_ws_after.txt`, `probes/*.py`, `ablate.py`,
`kanban_db_workspace.py.orig`, `kanban_ops.py.orig`, `snap/`.

## Следующий шаг

Карточка сдаётся с вердиктом `revision_required`. Исправление Д1–Д3 — отдельной карточкой
на профиль-исполнитель (в приёмке код не правился). Д4–Д7 — в тело той же карточки или
в документацию.
