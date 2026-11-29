# t_9b43979c — дефект теста дренажа managed-ходов

## Диагноз: устаревший тест (код счётчика верен)

- Тест `tests/gateway/test_managed_turn_shutdown_drain.py:35` ожидал кадр `{"type":"stop"}` целиком,
  без поля `cause`.
- Контракт Stop-кадра изменился коммитом `6c256e4f6c0f` (2026-10-18, «managed-worker turns keep the
  restart notice the owner's stop caused»): `gateway/run_runtime.py:333`
  (`stop_authority_turns`: `worker.stop_cause = reason`) → `gateway/session_managed_worker.py:286-287`
  (`control()` подкладывает `cause` в кадр). Тест `c222074e8535` (2026-10-07) с тех пор не правился.
- Счётчик managed-ходов в порядке: `assert runner._active_work_count() == 1` (строка 30) и
  `_active_work_count() == 0` после закрытия (строка 43) проходили и до правки; падало только
  сравнение байтов на :35. Тест `test_shutdown_kanban_gate.py` — 19 passed во всех окружениях, т.е.
  ворота остановки не при чём.
- Правка только в тесте: сравнение разобрано через `json.loads`, проверяется `type == 'stop'` И
  `cause == 'Gateway shutting down'` — смысл теста («managed-ходы попадают в счёт и по таймауту
  останавливаются») сохранён и усилен: причина остановки теперь тоже под контрактом.
- Мутационная проверка: при `worker.stop_cause = None` в `stop_authority_turns` тест падает
  (`KeyError: 'cause'`, 1 failed / 1 passed) — защита от регрессии жива.

## Прогоны

До (живое дерево `/home/hermes/.hermes/hermes-agent`, HEAD `be0d0ab20d0b`, без правок):

```
env -u INVOCATION_ID .venv/bin/python -m pytest tests/gateway/test_managed_turn_shutdown_drain.py -q
FAILED ...::test_drain_counts_managed_turns_and_the_timeout_path_stops_them
E  assert b'{"type":"st...ting down"}\n' == b'{"type":"stop"}\n'   (tests/...:35)
1 failed, 1 passed in 1.77s
```

После (worktree `wt/t_9b43979c`, точка `1f07298850fa`, родитель `be0d0ab20d0b`):

```
env -u INVOCATION_ID  pytest tests/gateway/test_managed_turn_shutdown_drain.py -q  -> 2 passed in 1.94s
env -u INVOCATION_ID  pytest tests/gateway/test_shutdown_kanban_gate.py -q         -> 19 passed in 1.79s
INVOCATION_ID=test    pytest tests/gateway/test_shutdown_kanban_gate.py -q         -> 19 passed in 1.82s
INVOCATION_ID=       pytest tests/gateway/test_shutdown_kanban_gate.py -q          -> 19 passed in 1.90s
INVOCATION_ID=test    pytest tests/gateway/test_managed_turn_shutdown_drain.py -q  -> 2 passed in 4.68s
```

Примечание по среде: worktree не содержит `.venv` (он в живом дереве), поэтому прогоны выполнены
интерпретатором `/home/hermes/.hermes/hermes-agent/.venv/bin/python` с cwd в worktree — импортируется
код worktree.

## Изменённые файлы

- `tests/gateway/test_managed_turn_shutdown_drain.py` (+7/−1), коммит `1f07298850fa` в `wt/t_9b43979c`.
- Живое дерево не тронуто: HEAD `be0d0ab20d0b`, `git status --porcelain` пуст.

## Известное смежное (вне карточки)

`tests/gateway/test_managed_turn_contract.py` падает в worktree-окружении по причине, не связанной с
правкой: `tests/home_io_guard.py:160` — «file I/O against the REAL hermes home:
…/.git/worktrees/t_9b43979c/hermes-update-pull» (тест пишет в git-dir воркtree). В живом дереве те же
5 тестов падают тоже, поэтому это не регрессия этой карточки; отдельная карточка при необходимости.
