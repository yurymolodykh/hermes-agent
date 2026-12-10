# t_8b3c7682 — Ретенция: старые беседы уходят в архив, а не удаляются (+ починка восстановления)

Выполнитель: 02-hermes-platform · прогон 2026-12-10 (MSK). Ветка карточки: `wt/t_8b3c7682`,
дерево: `/home/hermes/.hermes/hermes-agent/.worktrees/t_8b3c7682`. Коммиты: `febb9778cd` (фикс + тесты).

---

## 0. Что изменили (2 файла, +79/−1)

1. **`hermes_state_archive.py:451-473` — фикс восстановления** (`_ensure_session_row`):
   заглушка сессии получала фиксированный `title="Restored from message archive"`. Колонка
   `sessions.title` под частичным UNIQUE-индексом `idx_sessions_title_unique` (`hermes_state_schema.py:136-138`,
   `WHERE title IS NOT NULL`). Когда ретенция вычистила **более одной** родительской сессии, вторая и далее
   заглушки с тем же title молча съедались `INSERT OR IGNORE` → сессия не создавалась → вставка сообщения
   падала `sqlite3.IntegrityError: FOREIGN KEY constraint failed`. **Фикс:** в title встраивается `session_id`
   (это PK, поэтому заглушки гарантированно различны):
   `values["title"] = f"Restored from message archive ({session_id})"`.
   Полный локator: `hermes_state_archive.py:472`.

2. **`tests/hermes_cli/test_session_retention_archive.py`** — два новых регрессионных теста:
   - `test_restore_of_two_pruned_sessions_sharing_a_title_placeholder` (строка ~129) — две сессии
     (заголовки различны — живой UNIQUE(title) не даёт одинаковых) обе вычищены ретенцией, restore обоих
     подряд; до фикса = красный (`FOREIGN KEY constraint failed`), после = зелёный.
   - `test_archive_failure_never_deletes` (строка ~169) — удержание порядка ретенции: сбой записи архива
     (монки-патч `_append_block` → `OSError`) **не удаляет** строки рабочего хранилища.

## 1. Критерий 2 — восстановление работает; тест зелёный, число passed

Порядок «архивировать ДО удаления» уже в цепочке: `archive_messages_to_store` пишет архив
(блок + `archived_messages` + FTS + commit) и **только после** этого удаляет строки из `messages`
(`hermes_state_archive.py:274-313`); любое исключение на шаге записи архива распространяется вверх **до**
блока удаления → данные остаются на месте (fail-closed).

**Прогон тестового файла** (9 тестов, рабочий интерпретатор тестового окружения):
```
9 passed in 2.75s    (test_session_retention_archive.py: 9 тестов, включая 2 новых)
```
Красный-до-фикса подтверждён: с прежним фиксированным title тест двух вычищенных сессий падает
`sqlite3.IntegrityError: FOREIGN KEY constraint failed` (hermes_state_archive.py:409), затем с фиксом — зелёный.

> Примечание об окружении: в рабочем дереве `tests/hermes_cli/__init__.py` (пакет) затеняет настоящий пакет
> `hermes_cli` при преpend-вставке pytest'ом каталога `tests/`, поэтому полный прогон запущен с `--rootdir=<дерево>`
> и `PYTHONPATH=<дерево>`, где реальный пакет впереди. Это особенность харнесса данного ворк-три, не связана с
> правкой; те же 9 тестов, незатронутый влитый механизм.

## 2. Критерий 1 — синтетика 70 суток: архив, поиск [ARCHIVE], живость моложе 60 сут

Синтетическая база: 20 сессий (10 старых 70–79 сут × 4 реплики = 40 старых строк; 10 свежих <60 сут).
`archive_messages_to_store(older_than_s=60*86400)` → `archived: 40`;
старые строки в рабочем хранилище: **40 → 0**; живые сессии моложе 60 сут: **10 → 10** (не потеряны).

Поиск по архиву (CLI `_cmd_archive_search`, `hermes_cli/session_archive_cmd.py:77-97`):

| запрос | результат | метка |
|---|---|---|
| 5 известных фактов (Ксилон, протокол, отчёт v3, восточный коридор, справка №77) | 5/5 попаданий | `[ARCHIVE 2026-10]` + «these rows are in the archive, not the working store» |
| 5 несуществующих запросов | 5/5 пустых | «No matches in archive» |

## 3. Критерий 3 — порядок в коде доказан: при недоступном архиве удаление не выполняется

`test_archive_failure_never_deletes`: `_append_block` принудительно бросает `OSError` (симуляция отказа
архива) → `archive_messages_to_store` поднимает исключение **до** блока `DELETE FROM messages` → число строк
не изменилось, строка `ancient keeper` на месте. Пройден (зелёный).

## 4. Критерий 4 — боевой прогон на живых базах: 0 кандидатов, объём не растёт (честный факт)

Прямой RO-подсчёт по всем крупным живым базам (живые базы **не менялись**, только чтение):

| база | всего сообщений | старше 60 сут (кандидаты) | старейшее сообщение |
|---|---|---|---|
| 02-hermes-platform (`/home/hermes/.hermes/profiles/02-hermes-platform/state.db`) | 140 264 | **0** | 2026-11-18 |
| 01-orchestrator | 112 140 | **0** | 2026-11-18 |
| 03-software-engineer | 33 677 | **0** | 2026-12-02 |
| 09-independent-reviewer | 26 722 | **0** | 2026-12-02 |
| 04-web-researcher | 21 671 | **0** | 2026-12-03 |
| 01-novikov | 723 | **0** | 2026-11-21 |
| общая `~/.hermes/state.db` | 7 465 | **0** | 2026-11-15 |

CLI на живых профилях: `hermes sessions archive-messages --days 60 --dry-run` → **rc=0, «Would archive 0
message(s)»** (02-hermes-platform и 01-orchestrator проверены). На живых данных кандидатов нет (существующая
ретенция по возрасту уже вынесла всё старше ~60 сут); объём живых баз не растёт, 0%, ничего не удалено.

## 5. Локаторы (абсолютные)

- Фикс заглушки: `/home/hermes/.hermes/hermes-agent/.worktrees/t_8b3c7682/hermes_state_archive.py`
  (функция `_ensure_session_row`, строка `values["title"] = f"Restored from message archive ({session_id})"` — строка 472).
- 2 новых теста: `/home/hermes/.hermes/hermes-agent/.worktrees/t_8b3c7682/tests/hermes_cli/test_session_retention_archive.py`
  (`test_restore_of_two_pruned_sessions_sharing_a_title_placeholder` ~129, `test_archive_failure_never_deletes` ~169).
- Живые базы (только чтение): `/home/hermes/.hermes/profiles/<profile>/state.db`, `/home/hermes/.hermes/state.db`.
- Синтетика (scratch, одноразовая): `/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/synth70-run/state.db`.
- Прогон pytest: `9 passed in 2.75s` (интерпретатор тестового окружения; результат сохранён).

## 6. Пути отката на каждую ступень

- **Код (фикс)**: `git revert febb9778cd` в ветке `wt/t_8b3c7682` — вернёт фиксированный title заглушки
  (восстановление>1 вычищенной сессии снова упадёт с FK-ошибкой; это дефект, не состояние данных).
- **Синтетика/архив**: архив пишется в `<профиль>/messages-archive/` рядом с базой; откат переноса —
  `hermes sessions archive-restore` (возвращает строки в рабочее хранилище байт-в-байт, row_sha256 сверяется).
- **Живые базы**: ничего не переносилось и не удалялось (dry-run + RO-чтение); откат не требуется.
