# REPORT-relhome-status — t_340c5615 (C7 сверки t_57621b5d)

Срез: 2026-12-25, МСК. Задача: закрыть класс «относительный HERMES_HOME пишет скелет в cwd» на пути
`hermes status` — `setup_logging` создавал `<relative-home>/logs/` до гарда `ensure_hermes_home`.

## Ревизия
- Ветка: `wt/t_340c5615`
- sha кода: `6d3dcafbc1a5345d20317445c05abf98e3103bad` (правка + тест)
- база ветки: `d3d8b64e6fa` (`main` на 25.12.2026)
- верхушка ветки: коммит, содержащий эту правку (sha самоссылочен, брать `git rev-parse HEAD` в
  `wt/t_340c5615`; состав ветки от базы: код+тест, отчёт и уточнения отчёта — все документные)
- `git diff --name-only d3d8b64e6fa..HEAD`:
```
REPORT-relhome-status.md
hermes_cli/config.py
hermes_constants.py
hermes_logging.py
tests/hermes_cli/test_ensure_hermes_home_absolute.py
```
- PROGRESS.md — служебный, в дереве карточки, не коммитился.

## Где лежит этот отчёт (важно)
Карточка живёт в worktree, а страж деревьев (`card-tree-guard`, режим enforce) запрещает запись в
общее дерево `/home/hermes/.hermes/hermes-agent` вне своего worktree: попытка `write_file`/`cp` в
`/home/hermes/.hermes/hermes-agent/REPORT-relhome-status.md` заблокирована (перепроверено 26.12.2026,
вердикт block, журнал `/home/hermes/.hermes/logs/card-tree-guard.log`; тот же запрет — на `cp` из
своего дерева в общее). Поэтому отчёт лежит в трёх местах, доступных карточке:
1. `/home/hermes/.hermes/hermes-agent/.worktrees/t_340c5615/REPORT-relhome-status.md` — в своём дереве, ЗАКОММИЧЕН в ветке (коммит `872b660d40e` + два уточнения);
2. `/home/hermes/.hermes/profiles/03-software-engineer/durable/t_340c5615-evidence/REPORT-relhome-status.md` (durable-копия);
3. артефакт карточки (канбан-вложение через `kanban_complete(artifacts=...)`).
Критерий 4 карточки (`test -f /home/hermes/.hermes/hermes-agent/REPORT-relhome-status.md`) в этом
worktree-режиме выполняется оркестратором при слиянии (копия файла на корень общего дерева рядом с
остальными `REPORT-*.md`). Это ограничение среды, не кода.

## Что изменено и почему (выбор обоснован)
Выбран вариант «предикат + пропуск pre-guard писателей», а не перенос вызова гарда до
`setup_logging` в `main.py`: `setup_logging` вызывается на импорте модуля до разбора argv и до
`load_config()`; перенос гарда выше ломает порядок ранней настройки (конфиг-редукция, IPv4,
fast-path `--version`) и требует правки `main.py`, разделяемого с другими путями. Сделано:

1. `hermes_constants.relative_home_refused(home)` — один предикат: home относительный и
   (`not is_dir()` или `resolve()==Path.cwd().resolve()`). Раньше выражение жило прямо в
   `ensure_hermes_home()`, теперь один источник истины для гарда и pre-guard писателей.
2. `hermes_cli/config.py::ensure_hermes_home()` — использует предикат (поведение гарда то же).
3. `hermes_logging.py::setup_logging()` — при `relative_home_refused(home)` пропускает файловый лог
   вместе с `mkdir_under_hermes_home(home/"logs")` (консольный лог и `_line_buffer_piped_stdout`
   остаются). Это снимает первопричину: `is_dir()` больше не становится истинным до гарда.
4. `hermes_constants._hermes_root_of()` — для относительного home, который refused, возвращается
   native machine root; иначе `hermes_bootstrap`/pm писали `<cwd>/installs/` ДО гарда (найдено
   прогоном теста: после фикса п.3 в cwd оставался `installs/`). Существующий относительный home
   сохраняет свой корень — контракт webapp launcher URI / vault login reader не изменён.
5. `hermes_constants._root_memo_key()` — cwd входит в ключ мемоизации только для относительного
   home (для абсолютного `os.getcwd()` не вызывается).
6. Тесты: `tests/hermes_cli/test_ensure_hermes_home_absolute.py` +2 —
   `HERMES_HOME=p ... status` в пустом cwd и `HERMES_HOME=. ... status` → `ls -A` пусто.

Анти-цели соблюдены: контракт существующего относительного home не изменён (проверено отдельно:
`HERMES_HOME=root status` с существующим `root/` → rc=0, скелет внутри `root/`), `--version`
fast-path не тронут.

## Критерий 1 — относительный HERMES_HOME на hermes status
Команда (venv `/home/hermes/.hermes/hermes-agent/.venv/bin/python`, PYTHONPATH=дерево карточки,
HOME подменён на пустой, чтобы не писать в боевой `~/.hermes`):
```
D=$(mktemp -d); mkdir $D/work $D/home; cd $D/work
env -u HERMES_SCRATCH_DIR -u TMPDIR -u TMP -u TEMP HOME=$D/home HERMES_HOME=p \
  /home/hermes/.hermes/hermes-agent/.venv/bin/python -m hermes_cli.main status
```
Вывод (прогон 25.12.2026 20:49 МСК):
```
### HERMES_HOME=p
rc=1
ls -A: []
ValueError: HERMES_HOME must be an absolute path, got 'p'; refusing to create the Hermes home skeleton relative to the current working directory.
### HERMES_HOME=.
rc=1
ls -A: []
ValueError: HERMES_HOME must be an absolute path, got '.'; refusing to create the Hermes home skeleton relative to the current working directory.
```
До правки (проба `probe_status_home.sh` из t_57621b5d, воспроизведено в дереве): `HERMES_HOME=p
status` → rc=0, 18 файлов/каталогов скелета в cwd; `HERMES_HOME=.` → rc=1 и `logs/` в cwd.

## Критерий 2 — `--version` не сломан
```
D=$(mktemp -d); mkdir $D/work $D/home; cd $D/work
env -u HERMES_SCRATCH_DIR -u TMPDIR -u TMP -u TEMP HOME=$D/home HERMES_HOME=p \
  /home/hermes/.hermes/hermes-agent/.venv/bin/python -m hermes_cli.main --version
```
Вывод: `rc=0`, `ls -A: []`, первая строка:
`Hermes Agent v0.23.1+2182.g6d3dcafb (2026.9.24) · upstream 73ebcd94 · local 6d3dcafb (+1 carried commit)`

## Критерий 3 — наборы тестов
1. `scripts/run_card_tests.sh tests/hermes_cli/test_ensure_hermes_home_absolute.py tests/hermes_cli/test_webapp_private_launch.py tests/agent/test_vault_backend_browser.py`
   → rc=0, **37 passed** (с двумя новыми тестами; было 35).
2. `scripts/run_card_tests.sh tests/hermes_cli/test_ensure_hermes_home_memo.py tests/hermes_cli/test_ensure_hermes_home_uid.py tests/hermes_cli/test_deleted_profile_tombstone.py tests/hermes_cli/test_config.py tests/hermes_cli/test_env_load_cache.py tests/hermes_cli/test_setup_reconfigure.py`
   → rc=0, **203 passed, 5 skipped**.
3. Дополнительно (не в критериях, зона правки `_hermes_root_of`):
   `tests/pm/test_custom_root_union.py tests/pm/test_plugins_state.py tests/pm/test_runtime.py tests/pm/test_uv_cache.py tests/pm/test_uv_cache_publication.py tests/pm/test_uv_cache_seed.py`
   → rc=0, 51 passed, 1 skipped.
4. Логирование: `test_profile_delete_log_handlers.py test_logs.py test_redact_config_bridge.py tests/gateway/test_multiplex_log_routing.py tests/agent/test_setup_logging_profile_scope.py`
   → 25 passed.

### Подтверждение каноническим раннером (`scripts/run_tests.sh`)
Оба набора из критерия 3 прогнаны также через `scripts/run_tests.sh` с `HERMES_PYTHON`, указывающим
на venv родительского чекаута (без него playwright не находит тестовый env worktree):
- набор 1: `=== Summary: 3 files, 37 tests passed, 0 failed (100% complete) in 15.5s ===`
- набор 2: `=== Summary: 6 files, 203 tests passed, 0 failed, 5 skipped (100% complete) in 17.7s ===`

### Перепроверка 26.12.2026 (ветка `955b5d94607e38d8e54440827243b8ccffb5fb2a`, чистое дерево)
То же подтверждено заново после разблокировки карточки:
- критерий 1 (проба `bash probe_relhome.sh`, venv-head чекаута, `PYTHONPATH` = дерево карточки,
  HOME — пустой tmp, cwd — пустой tmp): `HERMES_HOME=p status` → rc=1, `ls -A: []`,
  `ValueError: HERMES_HOME must be an absolute path, got 'p'; refusing to create the Hermes home
  skeleton relative to the current working directory.`; `HERMES_HOME=. status` → rc=1, `ls -A: []`,
  то же ValueError с `got '.'`;
- критерий 2: `HERMES_HOME=p --version` → rc=0, `ls -A: []`;
- критерий 3, набор 1 через `scripts/run_tests.sh ... -q`: rc=0,
  `=== Summary: 3 files, 37 tests passed, 0 failed (100% complete) in 10.1s (8 workers) ===`;
- критерий 3, набор 2: rc=0,
  `=== Summary: 6 files, 203 tests passed, 0 failed, 5 skipped (100% complete) in 12.1s (8 workers) ===`;

## Критерий 4
`test -f /home/hermes/.hermes/hermes-agent/REPORT-relhome-status.md` — см. раздел «Где лежит этот
отчёт»: путь в общем дереве закрыт стражем для worktree-карточки; файл положен оркестратору для
копирования при слиянии (полная копия — в worktree и durable-папке).

## Ограничения
- Проверка выполнена в дереве карточки; слияние в общую ветку — шаг оркестратора.
- Наблюдение вне рамок карточки: `pm`-корень для refused-относительного home теперь native
  `~/.hermes` — на «боевом» хосте такой процесс может писать `~/.hermes/installs/…/bootstrap/*.json`
  (в домашний корень, не в cwd). Осознанный выбор: альтернатива — отказ на уровне
  `hermes_bootstrap` (шире blast radius).
- `ruff` в venv не установлен; `scripts/check` целиком не гонялся (вне критериев).

пропущено: прогон полного `scripts/check`/`just check` и `ruff` (нет в venv), правка
`hermes_bootstrap` для отказа до записи bootstrap-записи в native root, а также копирование отчёта
на корень общего дерева (закрыто стражем деревьев — делает оркестратор); риск: линтер-ратчеты
(CC/размер) на изменённых файлах не проверены CI-инструментом, refused-относительный home может
создать запись bootstrap в `~/.hermes/installs/` (не в cwd), а criterion 4 сам по себе остаётся
невыполненным до слияния.
