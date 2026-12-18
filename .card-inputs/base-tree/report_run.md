# Отчёт прогона — t_f3475ae2 «Подписка на карточку не должна доставаться чужой беседе»

Карточка: `t_f3475ae2` · профиль `02-hermes-platform` · ветка `wt/t_f3475ae2`
Дерево: `/home/hermes/.hermes/hermes-agent/.worktrees/t_f3475ae2`

## 1. Что сделано

Регрессия закреплена тестом на оба сценария приёмки, на **всех трёх поверхностях**
создания/просмотра подписок (tools / gateway `/kanban` / CLI), на изолированной
временной доске (`HERMES_HOME`/`HERMES_KANBAN_DB` указывают на tmp, живая база не
тронута). Шлюз не перезапускался, второй экземпляр не поднимался, ветка не сливалась,
существующие подписки не удалялись.

Новый файл:
- `tests/gateway/test_kanban_subscription_creator_conversation.py` — 3 регрессионных теста.

Утилита отчёта по накопленным дублям + правило главной (без удаления):
- `report_duplicate_subs.py` — считает карточки с несколькими подписками, PRIMARY =
  самая ранняя (created_at) строка = беседа-создатель; прочие — дубли чужой беседы.

## 2. Вывод анализа (первоисточник — чтение кода трёх файлов ВЫХОД)

Механизм, описанный в карточке, в текущем коде уже удовлетворён структурно:
подписка пишется **только в момент создания карточки**, на всех трёх поверхностях,
и **идемпотентна** по (карточка + чат):
- `tools/kanban_tools.py::_maybe_auto_subscribe` — вызывается только из `_handle_create`
  (`kanban_create`); читает `HERMES_SESSION_PLATFORM/CHAT_ID/THREAD_ID` вызывающей сессии;
  fast-path «уже подписан» + `add_notify_sub` = `INSERT OR IGNORE`.
- `gateway/slash_commands.py::_kanban_auto_subscribe` — только при `action=="create"`
  (строка 383); `kanban_tools/kanban_db.add_notify_sub` идемпотентен.
- `hermes_cli/kanban.py::_cmd_create` → `_cli_notify_target` → `add_notify_sub`.
- Просмотр/показ/упоминание: `_handle_show`, `_handle_list` (tools) и `_cmd_show` (CLI)
  подписку НЕ создают — показано построчно.

Поэтому правка выразилась в **доказательном регрессионном тесте**, а не в мёртвых
защитных ветках (правило «no defensive clutter»). Накопленные дубли в живой базе —
исторический результат старых путей создания из разных бесед; чистка — отдельная карточка.

## 3. Команда запуска и вывод (критерий 3)

Команда (интерпретатор основного репозитория, каталог = дерево карточки, канонические
переменные как в `scripts/run_tests.sh`):

```
cd /home/hermes/.hermes/hermes-agent/.worktrees/t_f3475ae2
TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0 \
  /home/hermes/.hermes/hermes-agent/.venv/bin/python -m pytest \
  tests/gateway/test_kanban_subscription_creator_conversation.py -v
```

Вывод (свежий прогон этого дерева, exit 0):
```
tests/gateway/test_kanban_subscription_creator_conversation.py::test_gateway_show_from_foreign_chat_does_not_add_subscription PASSED
tests/gateway/test_kanban_subscription_creator_conversation.py::test_tools_show_from_foreign_chat_does_not_add_subscription PASSED
tests/gateway/test_kanban_subscription_creator_conversation.py::test_cli_show_from_foreign_chat_does_not_add_subscription PASSED
============================== 3 passed in 1.96s ===============================
```

Соседние подписки не сломаны (свежий прогон, exit 0):
```
tests/gateway/test_kanban_subscription_creator_conversation.py (новый 3)
tests/gateway/test_kanban_route_anchor_capture.py
tests/gateway/test_kanban_notifier.py
tests/gateway/test_kanban_wake_dedupe.py
  -> 27 passed in 16.66s
```

Линт (ruff, `ruff check --config ruff.pre-commit.toml`): `All checks passed!` — правка ревью
(F541: `text=f"/kanban list"` → `text="/kanban list"`, строка 115) устранена и подтверждена
чистым линтом и прохождением теста.

## 4. Доказательства по критериям приёмки

**Критерий 1 (просмотр из чужой беседы B не добавляет строку)** — каждый тест снимает
`kanban_notify_subs` по карточке ДО просмотра из B и ПОСЛЕ и сравнивает кортежи
(platform, chat_id, thread_id):
- gateway: `/kanban show <id>` и `/kanban list` из B → `after == before == [("telegram","chatA","")]`;
- tools: `kanban_show`×2 и `kanban_list` из сессии B → без новой строки;
- CLI: `kanban show <id> --json` и `kanban list` из сессии B → без новой строки.

**Критерий 2 (создание в A → ровно одна подписка на A)**: после создания в беседе A
ровно одна строка `(platform=telegram, chat_id=chatA, delivery_mode=notify+wake)`.

**Критерий 3 (исключён)** — дубли не удаляются; сообщается перечнем утилитой
`report_duplicate_subs.py` (PRIMARY = создатель, ДУБЛЬ = чужая беседа), вывод:
```
Всего подписок: 2
Карточек с НЕСКОЛЬКИМИ подписками: 1
  t_demo_dup:
    PRIMARY (создатель): telegram:A [mode=notify+wake, ...]
    ДУБЛЬ (чужая беседа): telegram:B [mode=notify+wake, ...]
Идемпотентность (повторная подписка на тот же chat B): 2 -> 2 (не выросла)
```

## 5. Ограничение к живой базе

Живую `kanban.db` (`/home/hermes/.hermes/kanban.db`) эта среда открыть не может
(ОС разрешает stat, но не open/lock — sqlite: unable to open database file). Список
реальных дублей по живой базе прикладывается как воспроизводимый SQL
(`report_duplicate_subs.py <путь к kanban.db>`) для исполнителя чистки (отдельная карточка).

## 6. Файлы и публикация
- `tests/gateway/test_kanban_subscription_creator_conversation.py` (новый, регрессия)
- `report_duplicate_subs.py` (новый, отчёт по дублям + правило главной, без удаления)
- `PROGRESS.md` (заметки прогресса)

Три файла лежат в рабочем дереве карточки `wt/t_f3475ae2` (незакоммичены). Коммит в СВОЮ ветку
из среды исполнителя физически невозможен: `git add` -> `Не удалось создать
/home/hermes/.hermes/hermes-agent/.git/worktrees/t_f3475ae2/index.lock: Отказано в доступе`
(ACL: `.git` вне разрешённых путей — это тот самый A3/A4-блокер). Публикация/коммит/слияние
за оркестратором отдельным шагом после приёмки (карточка: «Ветку не сливать»).
