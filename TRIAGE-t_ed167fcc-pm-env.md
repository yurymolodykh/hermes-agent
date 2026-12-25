# tests/pm @ linux-хост — триаж 22 env-зависимых падений (t_ed167fcc)

Срез: 2026-12-25, хост linux, дерево `/home/hermes/.hermes/hermes-agent/.worktrees/t_ed167fcc`,
ветка `wt/t_ed167fcc`, база `29c71e7767` (merge 253de0a351).

## Метод
Пер-файловый прогон всех 150 файлов `tests/pm` (по одному процессу на файл, как в CI),
до и после фикса. Логи в scratch 15-профиля:
`pm-perfile2.log` (до), `pm-postfix.log` (после), `pm-postfix-failures.log`.

## Итог классификации

### Устранено фиксом тестовой обвязки (12 падений, 5 файлов)
| Файл | Падений | Причина |
|---|---|---|
| test_http_npm_mirror.py | 6 | `_OPENER` (urllib и `pm.downloader._OPENER`) запекает `getproxies()` на импорте; фикстура удаляет переменные позже; 127.0.0.2 уходит на прокси → HTTP 500 |
| test_artifact_mirror.py | 2 | то же |
| test_network_retries.py | 2 | то же (digests: assert `request.host == "api.github.com"`) |
| test_source_update_launch.py | 1 | `HERMES_SUPERVISED_CHILD=1` из воркер-шелла → `venv_sync._supervised_child()` True → хвост обновления пропущен, `DID NOT RAISE RuntimeError` |
| test_pip_check.py (был rc=124 таймаут) | 0 фактических | 16 passed за 5:53 — просто медленный, дефект моего пер-файлового лимита 200 с |

Фикс (2 файла, +26 строк):
- `tests/conftest.py` — на импорте (до импорта тест-модулей) снимаются `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/NO_PROXY`
  и их lowercase. Это важно именно на импорте: опенер «запекает» прокси при первом использовании,
  а фикстура, удаляющая переменные позже, уже не может его разобрать.
- `tests/_fixtures/env_filter.py` — те же 8 proxy-переменных + `HERMES_SUPERVISED_CHILD`/`HERMES_S6_SUPERVISED_CHILD`
  добавлены в `_HERMES_BEHAVIORAL_VARS` (снимаются на каждый тест через monkeypatch).

Проверено: 4 файла через `scripts/run_card_tests.sh` (с прокси в окружении шелла) — 51 passed;
7 файлов, тестирующих прокси-поведение (update_proxy_env, doctor_live, doctor_no_proxy_ipv6,
auxiliary_client_proxy_env, browser_env_loopback_no_proxy, update_launch_completion,
kanban_test_board_isolation) — все passed.

Отвергнутая гипотеза: «добавить 127.0.0.0/8 в no_proxy». `urllib.request.proxy_bypass_environment`
не понимает CIDR: с `NO_PROXY='127.0.0.0/8,localhost'` `proxy_bypass('127.0.0.2') == False` (проверено).

### Принято как env-исключение хоста (1 падение)
- `test_environment_build.py::test_a_checkout_venv_built_on_an_external_python_is_not_a_pre_pm_install`.
  Посылка теста: «внешний python вне сторa PM». Здесь `sys.executable` сам из uv-стора
  (`~/.local/share/uv/python/cpython-3.14.9-linux-x86_64-gnu/bin/python3.14`), uv 0.13.5
  канонизирует `home` в `pyvenv.cfg` на путь стора (проверено: с настоящим `/usr/bin/python3.10`
  `home` = переданный путь; с симлинком на стор-python — путь стора). На CI тест-питон из
  `~/.hermes/tools/...`, не из uv-стора, поэтому зелёный.
  Не чинил кодом: тест-предпосылка верна только при не-uv-python; кандидат на гвардию
  `skipif` (см. «Что осталось»).

### НЕ окружение — регрессия кода 7a059bde7c (2 падения, подтверждено red-on-main)
`7a059bde7c` (23.12, 02-hermes-platform) добавил в `pm/workspace.py::_generate_pyproject`
вызов `_stamp_generation()` → `from hermes_cli.version_info import _git_version_info` +
git-подпроцессы (`rev-parse`, `branch`, `log`, `status`, `tag`, `rev-list`). Ломает:

1. `test_startup_recovery.py::test_bootstrap_repairs_before_dependency_activation[baseline]`
   — в минимальный `core` тест копирует фиксированный набор файлов `hermes_cli`
   (`__init__`, `runtime_state`, `_early_recovery`, `_parser`, `venv_sync`, `steward`);
   новый импорт `hermes_cli.version_info` падает → `dependency repair failed: No module named 'hermes_cli.version_info'`.
2. `test_workspace.py::test_staging_root_and_env_are_honored_without_live_mutation`
   — subprocess-spy ждёт `['lock','sync']`, видит `rev-parse`, `log`, `describe`, ... (git-вызовы штампа).

Доказательство: с отключённым `_stamp_generation` оба теста passed; по `git show main:...`
оба теста и вызов штампа присутствуют на main без изменений — база без моего диффа даёт то же.
Это не env-исключение: чинить должен владелец pm-кода (отдельная карточка).

## Что осталось
- Карточка 03-software-engineer (или 02-hermes-platform как автор 7a059bde7c): починить
  две регрессии — в тесте startup_recovery добавить копирование `version_info.py` (и его
  импортов) или сделать `_stamp_generation` устойчивым к отсутствию модуля; в test_workspace
  отфильтровать git-вызовы штампа из spy (или разрешить их).
- Гвардия для uv-стор-python в test_environment_build (skipif по `sys.base_prefix`,
  если он под uv-store).
- `test_long_paths_windows_live.py` — rc=5 (нет тестов на linux, `@pytest.mark.platforms("windows")`),
  не падение.

## Окружение хоста
- `HTTP_PROXY=HTTPS_PROXY=http://100.91.222.26:8888`, `NO_PROXY` без 127.0.0.0/8 (CIDR бесполезен).
- `HERMES_SUPERVISED_CHILD=1` унаследован от диспетчера.
- `sys.executable` = uv-store python 3.14.9; `uv` 0.13.5 в `~/.local/bin/uv`.
- git 2.34.1: `sparse-checkout set --cone --force` записал флаги литералами → worktree
  был без `tests/` (skip-worktree). Вылечено `git sparse-checkout add tests` в своём дереве
  (не связано с диффом карточки, но мешало сбору).
