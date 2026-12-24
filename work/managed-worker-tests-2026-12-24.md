# Порт регрессионных тестов запуска управляемых исполнителей на ствол

Дата: 2026-12-24 (МСК). Рабочая копия карточки: `/home/hermes/.hermes/hermes-agent/.worktrees/t_2754742e` (ветка `wt/t_2754742e`, коммит порта `4a7d5d7f75`, база `main` = `33d0728099`).

## Итог

Создан `tests/gateway/test_managed_worker_runtime_contract.py` (3 теста), прогнан `scripts/run_tests.sh`: **3 passed, 0 failed**. Продуктовый код не менялся: `git diff --name-only main` → только новый тестовый файл.

## Три гарантии текущей реализации (локаторы по стволу 33d0728099)

1. **(а) Воркер запускается под `-P` с корнем кода аргументом и импортирует `agent.managed_worker`.**
   `gateway/session_managed_worker.py:669` — `argv = [sys.executable, '-P', '-c', _WORKER_ENTRY, str(cwd)]`; `_WORKER_ENTRY` (`gateway/session_managed_worker.py:36-44`) вставляет `sys.argv.pop(1)` в `sys.path[0]`, импортирует `agent.managed_worker` и при сбое печатает `managed_worker_import_failed`; воркер первым кадром шлёт `hello` (`agent/managed_worker.py:597`).
2. **(б) Маршрутизированный воркер не получает профильный PYTHONPATH.**
   `_worker_env` (`gateway/session_managed_worker.py:470-505`) строит env через `build_subprocess_env(scrub_secrets=True)` (`tools/environments/local.py:449-450`) → `_scrubbed_env` → `_finalize_child_env` (`tools/environments/local.py:345`) → `_strip_hermes_owned_pythonpath` (`tools/environments/local_pythonpath.py:140-161`): Hermes-владеваемые записи (корень репо + runtime site-packages) вырезаются, пользовательские сохраняются дословно (проверено зондом и тестом).
3. **(в) Воркер находит зависимости без PYTHONPATH через `hermes_bootstrap`.**
   `agent/managed_worker.py:10-13` — первый импорт `hermes_bootstrap`; он вызывает `harden_import_path` и `activate_dependencies(_root)` (`hermes_bootstrap.py:612`), то есть выбирает закоммиченное окружение PM сам, без PYTHONPATH; флаг `-P` при этом гарантирует, что унаследованный PYTHONPATH игнорируется интерпретатором.

## Что портировано и что нет

Из ветки `fix/managed-worker-path-trust` (`31442b2b79`) 5 тестов; их механизм (stdin-пин зависимости: `pm.environments.pin_worker_dependencies`, `_worker_pin_present`, `_activated_dependency_site`, кадр пина в `agent/managed_worker.__main__`) на ствол **не переносился** и в стволе отсутствует. Портированы проверяемые гарантии:
- `test_managed_worker_import_path.py` (реальный спавн + hello) → `test_worker_spawns_under_dash_p_with_code_root_and_imports_managed_worker` (усилен проверкой формы argv: `-P`, `-c`, `_WORKER_ENTRY`, корень кода, cwd);
- `test_managed_worker_dependency_runtime.py` (env захват спавна) → `test_routed_worker_env_never_carries_hermes_owned_pythonpath` (проверяет `_worker_env` маршрутизированного профиля: владеемые PYTHONPATH-записи вырезаны, пользовательская `/opt/user-lib` цела, `HERMES_HOME` = профиль);
- `test_worker_finds_dependencies_without_pythonpath_via_bootstrap` — новый: реальный дочерний процесс под `-P` с окружением **без PYTHONPATH** исполняет тот же контракт первых импортов, что и `agent.managed_worker`: `hermes_bootstrap` отработал (наблюдаемый маркер `socket.create_connection._hermes_happy_eyeballs`) и сторонняя зависимость (`psutil`, нужна самому `hello()`) импортируется.
- Тесты generation-pin (`test_managed_worker_generation_pin.py`, `test_runtime_selection.py`) — аналога на стволе нет: проверяемый механизм отсутствует.

## Прогон (полный вывод)

```
$ HERMES_PYTHON=/home/hermes/.hermes/installs/019d0d114d22b7e6/test-environment/gen-c395984cf625400e962da4dc29271bbb/venv/bin/python \
  scripts/run_tests.sh tests/gateway/test_managed_worker_runtime_contract.py -q
▶ not activated — using HERMES_PYTHON: /home/hermes/.hermes/installs/019d0d114d22b7e6/test-environment/gen-c395984cf625400e962da4dc29271bbb/venv/bin/python
▶ running per-file parallel test suite via run_tests_parallel.py
  (TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0; clean env)
▶ pre-compiling bytecode cache
▶ launching test runner
Discovered 1 test files (~3 tests) under ['tests/gateway/test_managed_worker_runtime_contract.py']; running with -j 8
[100.0% |     3/~3 | ✓3 | ✗0] ✓ tests/gateway/test_managed_worker_runtime_contract.py (3✓, 3.2s)

=== Summary: 1 files, 3 tests passed, 0 failed (100% complete) in 3.2s (8 workers) ===
```

Поимённо (pytest -v, тот же testenv):
```
test_worker_spawns_under_dash_p_with_code_root_and_imports_managed_worker PASSED [ 33%]
test_routed_worker_env_never_carries_hermes_owned_pythonpath              PASSED [ 66%]
test_worker_finds_dependencies_without_pythonpath_via_bootstrap           PASSED [100%]
3 passed in 2.32s
```

Падений, существовавших до правок, в прогоне нового файла нет (файл новый, 0 failed). Существующий `tests/gateway/test_managed_worker_trampoline.py` не трогался.

## Diff против main

```
$ git diff --name-only main
tests/gateway/test_managed_worker_runtime_contract.py
```

## Примечания по окружению прогона

- Worktree карточки не имел PM-моста; создан штатным `pm.environments.ensure_worktree_install_link` (симлинк `~/.hermes/installs/c72be165cae0aa8d` → состояние родителя `019d0d114d22b7e6`) — это мост диспетчера, идемпотентен.
- `scripts/run_tests.sh` в связанном worktree идёт по документированной ветке «не активировано — используется явный `HERMES_PYTHON`» (тестовое окружение родителя; `hermes_worktree_env` подтвердил побайтовую идентичность `uv.lock`/`pyproject.toml`/`pm/lock.json` worktree и родителя).

## Судьба трёх веток (для оркестратора)

Гарантии веток `fix/managed-worker-*` на стволе закрыты тестами без переноса продуктового кода веток. Сам stdin-пин (фиксация поколения зависимостей воркера пином владельца) на стволе отсутствует; если он нужен — это отдельное продуктовое решение, а не порт тестов.

пропущено: портирование тестов generation-pin (механизм stdin-пина отсутствует на стволе) и проверка в среде PM-install, где базовый интерпретатор реально не имеет зависимостей (в этой среде testenv их несёт сам); риск: низкий — код-путь `activate_dependencies` в тесте (в) исполняется и засвидетельствован маркером bootstrap, а расхождение проявилось бы только в PM-установке.
