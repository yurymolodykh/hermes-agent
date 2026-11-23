# t_5a9ebed1 — влита ли пер-запросная обвязка + тесты и замеры

**Итог: вливать нечего — правка t_f8450188 уже в живом дереве** (merge-коммит `1456950ab7d3`
является предком `HEAD`). Проверено тестами и A/B-замером на одном стенде.

## 1. Состояние git

| Проверка | Результат |
|---|---|
| Ветка карточки | `wt/t_f8450188` (существует) |
| `git merge-base --is-ancestor 64fae75fad68 HEAD` (в worktree карточки) | `0` → **предок** |
| `git merge-base --is-ancestor 1456950ab7d3 HEAD` | `0` → **предок** |
| `git rev-list --count wt/t_f8450188 ^HEAD` | `0` — в ветке нет ни одного коммита, которого нет в `HEAD` |
| Merge-коммит вливания | `1456950ab7d3630bcd0d4a0f495ba13205c2a147` — `Merge commit '64fae75fad68...' into feature/multiuser-access` |
| Верхушка живого дерева | `509c46597307` (позднейший merge `t_eca8cb15`) — это НЕ коммит f845 |

Отступление от буквы приёмки: `git log --oneline -1` в `/home/hermes/.hermes/hermes-agent`
показывает `509c46597307` (merge более поздней карточки), а не коммит f845. Правка при этом
физически в дереве — она предок `HEAD`, ветка f845 слита целиком.

Своё дерево карточки: worktree `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1`,
ветка `wt/t_5a9ebed1` от `509c46597307`. Правок кода не делал.

## 2. Тесты

Композитный интерпретатор (в `.venv` чекаута нет pytest, в `t72venv` нет fastapi):
`durable/t_5a9ebed1/run_pytest.py` собирает `PYTHONPATH = worktree + .venv/lib/python3.14/site-packages`,
поднимает фейковый `HOME` вне реального `~/.hermes` (иначе `tests/home_io_guard.py` отказывает
на пробе `.git` самого worktree, который лежит внутри реального `~/.hermes`).

| Прогон | Файл лога | Результат |
|---|---|---|
| Пул + WAL, 15 целевых файлов (`test_read_handle_pool_wiring`, 13× `tests/hermes_state/*wal*`, `test_session_db_read_conn_pool`) | `tests-pool-wal.txt` | **158 passed, 8 skipped** in 166.14 s |
| Только обвязка + WAL-fallback (2 файла) | — | **32 passed** in 58.55 s |

Массовый `pytest tests/ -k "state or connect or wal or pool"` в этом окружении **не собирается**:
196 ошибок коллекции из-за отсутствующих опциональных зависимостей — `ModuleNotFoundError: keyring`
(`tests/hermes_cli/test_vault_key_cli.py`) и
`ImportError: cannot import name 'CreateMessageResultWithTools' from 'tools.mcp_tool'`
(MCP SDK в `t72venv` другой версии). Ошибки не связаны с диффом f845 (ни один из этих модулей
обвязку/bd не импортирует) — это ограничение тестового окружения стенда. Поэтому профильный набор
прогнан явным списком файлов.

## 3. Замеры (до/после на одном стенде, без перезапуска шлюза)

Стенд: реальное приложение `hermes_cli.web_server` (uvicorn в процессе), временный `HERMES_HOME`
со `state.db` на 120 сессий × 4 сообщения, `durable/t_5a9ebed1/bench_ab.py`.

* `nopool` — «до»: пул всегда мимо (`get_pool()` → объект с `acquire()=None`), каждое чтение
  открывает новое соединение, как до патча;
* `pool` — «после»: код в HEAD как есть.

| Метрика | nopool (до) | pool (после) |
|---|---|---|
| `/api/status` медиана, серия 15 | **4.68 мс** | **4.99 мс** |
| p90 серии | 5.23 мс | 6.52 мс |
| 8 одновременно, худший из 5 всплесков | **34.4 мс** | **32.6 мс** |
| запросов обслужено | 60 | 60 |
| ошибок соединения за окно | **0** (0.0 / мин) | **0** (0.0 / мин) |
| окно замера | 0.16 с | 0.18 с |

Отдельный прогон `bench_status_http.py` на HEAD: медиана **8.2 мс**, 8 одновременно — худший
**73 мс** (лимит 500), ошибок нет — файл `bench-status-http.txt`.

Честная оговорка: на этом стенде (тёплый локальный SSD, 120 сессий) разница пула в пределах шума,
выигрыш пула 60 % от открытия, заявленный ревьюером t_f8450188, здесь не воспроизводится как
снижение латентности /api/status; реиспользование соединения при этом подтверждается тестом
`test_pooled_reads_reuse_one_connection` (40 чтений → 1 connect) и `test_pool_*` из 158 passed.

## 4. Что не делалось

* Шлюз не перезапускался (отдельная карточка).
* Конфиги профилей не менялись, другие ветки волны не тронуты.
* Правок продуктового кода нет — только два скрипта запуска и замер в `durable/t_5a9ebed1/`.

## Локаторы

* `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1/durable/t_5a9ebed1/run_pytest.py`
* `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1/durable/t_5a9ebed1/run_bench.py`
* `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1/durable/t_5a9ebed1/bench_ab.py`
* `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1/durable/t_5a9ebed1/tests-pool-wal.txt`
* `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1/durable/t_5a9ebed1/ab-nopool.json`
* `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1/durable/t_5a9ebed1/ab-pool.json`
* `/home/hermes/.hermes/kanban/workspaces/t_5a9ebed1/durable/t_5a9ebed1/bench-status-http.txt`
