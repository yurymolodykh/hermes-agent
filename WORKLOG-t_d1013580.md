# t_d1013580 — WORKLOG (ручной отчёт, не авто-след)

## Что сделано

### 1. Модель подписки: одна DM-подписка на (задача, платформа, человек)

`hermes_cli/kanban_db_notify.py`
- `_IS_DM_SQL` / `_is_dm()`: DM = `COALESCE(chat_type,'dm')='dm' AND COALESCE(thread_id,'')=''`
  (догоняет дефолт самого `add_notify_sub`, который исторические строки без `chat_type` писал как DM).
- `add_notify_sub()`: после вставки/апдейта читает фактический `chat_type`/`user_id` строки обратно
  (вызов с `chat_type=None` = «не менять записанное») и, если это DM, удаляет прочие DM-строки того же
  человека на той же задаче/платформе. Перед удалением `MAX(last_event_id)`/`MAX(last_ping_event_id)`
  расширяется на выжившую строку — событие не переигрывается и не теряется.
- Групповые/канальные/тредовые подписки не трогаются: там чат и есть аудитория.
- `list_duplicate_dm_notify_subs()` — read-only список групп дублей (для dry-run/бэкапа).
- `collapse_duplicate_dm_notify_subs()` — разовая идемпотентная уборка истории.

### 2. Шов доставки: не более одного сообщения на человека в тике

`gateway/kanban_watchers_notifier.py` — `_Collector._dedupe_dm_deliveries()`, вызывается из `collect()`.
Из DM-доставок одного `(task, platform, user_id)` остаётся самая свежая по `created_at`. Каждая строка
сама двигает свой курсор, поэтому отбросить лишнюю безопасно. Подавление пишется в лог.

### 3. CLI

`hermes kanban notify-dedupe [--dry-run] [--json]` — `kanban_parser.py`, `kanban.py`,
в `_DELEGATED_CHILD_DENIED_ACTIONS` (как notify-subscribe/unsubscribe: воркер не правит доску).

## Тесты — 4 новых в tests/hermes_cli/test_kanban_notify.py, 4 passed

- `test_add_notify_sub_keeps_one_dm_row_per_person`
- `test_add_notify_sub_widens_cursor_when_collapsing_dm`
- `test_collapse_duplicate_dm_notify_subs_cleans_history_without_losing_anyone`
- `test_notifier_tick_delivers_one_message_per_person_even_with_stale_duplicate_rows` — **тест-сторож**:
  мутация (убрать вызов `_dedupe_dm_deliveries` в `collect()`) → краснеет, две доставки вместо одной.

Запуск: venv `~/.hermes/installs/019d0d114d22b7e6/environments/d9940702999c4ee780f1faaf56b4641e/venv/bin/python`,
`PYTHONPATH=$HOME/.local/lib/python3.14/site-packages:$HOME/.cache/hermes-pylibs` (без второго нет
`pytest_asyncio`), `HERMES_HOME=/tmp/probe-home`.

8 падений в старых async/artifact-тестах notifier воспроизводятся и на дереве БЕЗ моей правки
(`git stash` → те же 8) — дефект тестового окружения (I/O guard против `.git/worktrees/.../hermes-update-pull`),
не регрессия карточки.

## Третий слой (из комментариев 01-orchestrator) — НЕ в этой карточке

Переотдача «незавершённого запроса» после сжатия контекста не связана с `kanban_notify_subs`:
после 20:50:08 в журнале шлюза нет ни одной побудки, а сообщения продолжали приходить. Это отдельный
механизм (повтор запроса из истории сессии), требует своей карточки. Правку `session_automation.py:837`
не делал и не смешивал.
