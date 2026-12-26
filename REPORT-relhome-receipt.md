# REPORT-relhome-receipt — Ремонт C7-утечки: догардовые писатели PM-реквейтов (круг 3)

Карточка: t_c6796221 · Профиль: 03-software-engineer · Дата среза: 2026-12-26 07:20 MSK
Ветка: `wt/t_c6796221` · Коммиты правки: `8932569fca32` (pm-receipt + environment root), `8becbde908c0` (update-receipt зеркало)
Влито в main: `674df669618a` (ops-card-merge.py, публикация ok, чтение обратно совпало; расписка `ops/state/card-publish/t_c6796221.json`)
Предок живого HEAD: `git merge-base --is-ancestor 8becbde908c0 HEAD` → YES (HEAD `674df669618`)

## Суть дефекта

Гард `relative_home_refused` (hermes_constants.py) отказывает при относительном `HERMES_HOME`,
но писатели, исполняемые ДО гарда, материализовали относительный home в cwd
(`mkdir("p/logs/update_receipts")` → `mkdir("p")=0`, strace PID 3504141 из
`c7-r3-evidence/strace-mkdir-p-excerpt.txt`). После этого `p` — существующий относительный
home — проходил гард, и в cwd разворачивался скелет Hermes-home (класс C7).

## Правка (минимальная, предикат переиспользован)

Все три писателя теперь переиспользуют тот же предикат `relative_home_refused`, что и гард:
при refused относительном home состояние обслуживает native root (правило `_hermes_root_of`,
hermes_constants.py:101-117). Семантика «существующий относительный home поддерживается»
(webapp launcher, vault reader) не изменена — ветвление только для refused случая.

| Файл | Место | Что изменено |
|---|---|---|
| `pm/receipt.py` | `_receipt_dir()` | refused relative home → `get_default_hermes_root()/logs/update_receipts` вместо `get_hermes_home()/...` |
| `pm/operations.py` | `_environment_root()` | то же правило для `ensure_environment` (mkdir :308); `hermes pm`-диспетч не вызывает `ensure_hermes_home`, путь догардовый |
| `hermes_cli/update_receipt.py` | `_receipt_dirs()` | refused → только native root (без профильного зеркала); на полном пути `hermes update` `begin_update_receipt` (:1817) исполняется до первого `load_config`/гарда (:1930) |

Тесты на ветвление: `tests/pm/test_receipt.py` (+3), `tests/pm/test_relative_home_writers.py` (+3, новый),
`tests/hermes_cli/test_update_receipt.py::test_receipt_dirs_refused_relative_home_serves_native_root` (+1).

## Пробы до/после

Команды проб (живое дерево `/home/hermes/.hermes/hermes-agent`, HOME вне cwd, cwd пустой tmp):
`env -u HERMES_SCRATCH_DIR -u TMPDIR -u TMP -u TEMP HOME=$H HERMES_HOME=<p|.> PYTHONPATH=<дерево> <дерево>/.venv/bin/python -m hermes_cli.main status`

| Проба | До | После |
|---|---|---|
| `HERMES_HOME=p status` | rc=1, в cwd `logs/` (утечка писателя; на живом main с долгом source-update — rc=0 и полный скелет в `cwd/p`, c7-r3-evidence/PROBE-RESULTS.md) | **rc=1, `ls -A` cwd пуст** |
| `HERMES_HOME=. status` | rc=1, `logs/update_receipts` утекал в cwd | **rc=1, `ls -A` cwd пуст** |
| `HERMES_HOME=p update --check` (до — live main `564855bc9353`) | rc=0, в cwd появился `p` | rc=0, `ls -A` cwd пуст (писатель bootstrap-sync реквейта более не создаёт `p`) |
| `begin_update_receipt()` при `HERMES_HOME=p` в пустом cwd (детерминированная проба писателя) | rc=0, в cwd `p` | **rc=0, `ls -A` cwd пуст** |

После-пробы выполнены на живом дереве после влития (`674df669618a`), 2026-12-26 07:1x MSK.

## Аудит догардовых писателей bootstrap/pm пути (шаг 3)

Критерий строки: вызов `mkdir`/запись под `get_hermes_home()` (или иной путь), достижимый до
`ensure_hermes_home`. Итог: «не течёт, потому что …» либо «починено».

| Писатель | Вердикт |
|---|---|
| `pm/receipt.py` `_receipt_dir`/`_write_rotated` (`d.mkdir(parents=True)`) | **Тёк** (strace-доказательство выше). Починен: refused → native root |
| `pm/operations.py` `_environment_root` → `ensure_environment` mkdir (:308) | **Тёк**: `hermes pm environment`/`tool` (cli.py:931) диспатчится до любого гарда. Починен тем же правилом; тест `tests/pm/test_relative_home_writers.py` |
| `hermes_cli/update_receipt.py` `_receipt_dirs`/`_write_latest` | **Тёк** на полном пути `hermes update` (receipt открывается до гарда; детерминированная проба: `begin_update_receipt()` создал `p`). Починен |
| `hermes_cli/venv_sync.py` (`_prepare_borrowed_launch`, `_sync_source_dependencies`, :497/:577/:690) | Не течёт: пишет только через `install_state_dir`/`dependency_home_root` → `get_default_hermes_root` (native root при refused relative home); проба: `installs/` при `HERMES_HOME=p` попал под `$H/.hermes`, не в cwd |
| `hermes_cli/update_custody.py` | Не течёт: custody-отчёты пишутся через `tempfile.mkstemp` (OS temp), mkdir под home отсутствует (`grep mkdir` — 0 совпадений) |
| `hermes_cli/source_completion.py` | Не течёт: пишет stamp в checkout и маркеры в `install_state_dir` (root-scoped), mkdir под home отсутствует |
| `pm/environments.py` (`installs_root`, stamps, relink :92/:219/:225) | Не течёт: база `dependency_home_root()` = `get_default_hermes_root(home=override)` — при refused relative home отдаёт native root (правило `_hermes_root_of`) |
| `pm/paths.py` (`partials_root`, tools), `pm/download_state.py`, `pm/downloader.py`, `pm/native_build.py`, `pm/build_operations.py`, `pm/filesystem.py`, `pm/lock.py`, `pm/environment.py`, `pm/features.py` | Не текут: все базы резолвятся через `get_default_hermes_root`/`install_state_dir` (root-scoped), ни одна — через `get_hermes_home()` |
| `pm/index_config.py` `hermes_npmrc` (:119) | Не течёт: только чтение (`path.is_file()`), mkdir отсутствует |
| `pm/runtime.py` (:30) | Не течёт: `get_hermes_home()` передаётся только как `HERMES_HOME` в окружение дочернего процесса, mkdir нет |
| `hermes_bootstrap.py` | Не течёт: mkdir под home на import-пути отсутствует; scratch-dir защищён правкой t_340c5615 |

Проверено инструментом: `grep -n "get_hermes_home" pm/*.py` — полные потребители: `receipt.py` (починен),
`operations.py` (починен), `index_config.py` (чтение), `runtime.py` (env), `environments.py` (override→root).
`grep -n "mkdir" pm/*.py` — остальные базы: root-scoped (см. таблицу).

## Тесты

- Worktree (`scripts/run_card_tests.sh`): `test_relative_home_writers.py` + `test_receipt.py` + `test_environment_command.py` + `test_committed_environment_preflight.py` — 30 passed; широкая пачка (receipt/worker_receipts/bootstrap_closure/ensure_hermes_home_absolute/update_receipt_*/borrowed_home_launch/venv_sync) — 67 passed.
- Живое дерево после влития (`scripts/run_tests.sh`, 11 файлов: pm/test_receipt, pm/test_relative_home_writers, pm/test_worker_receipts, pm/test_bootstrap_import_closure, hermes_cli/test_ensure_hermes_home_absolute, test_update_receipt, test_update_receipt_pm_embed, test_update_receipt_profile_store, test_borrowed_home_launch, pm/test_environment_command, pm/test_committed_environment_preflight): **89 passed, 0 failed, rc=0**.
- Артефакт среды карточного раннера (`test_cmd_update_boundary_finalizes_on_early_exit` падал в worktree при внешнем venv — импорт резолвился на общее дерево и попадал под home-io guard; воспроизводится на базе без правки) на живом дереве проходит.

## Критерии приёмки — статус

1. Отчёт существует (этот файл в live-дереве) — выполнен; таблица аудита без пустых строк, пробы до/после выше.
2. `HERMES_HOME=p status` → rc=1, `ls -A` cwd пуст — подтверждено пробой на живом дереве.
3. `HERMES_HOME=.` → rc=1, cwd пуст — подтверждено; sha правки `8becbde908c0` — предок живого HEAD (YES); `scripts/run_tests.sh` → rc=0 (89/0).

пропущено: полный прогон `hermes update` с refused relative home до конца пайплайна (деструктивно — тянет upstream; вместо него детерминированная проба `begin_update_receipt()` и статический порядок :1817 < :1930); риск: на полном update-пути после receipt могут найтись иные догардовые писатели home-пути — не обнаружены аудитом grep по `get_hermes_home`/mkdir в охвате шага 3.
