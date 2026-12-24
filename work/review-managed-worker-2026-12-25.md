# Независимая проверка: порт тестов управляемых исполнителей и отчёт пробы в стволе

Срез данных: 25.12.2026 (МСК), ствол `main` = `db898b674b` (локальный `git rev-parse main` совпал с `git ls-remote origin main`).
Ревьюер: 09-independent-reviewer, карточка `t_022650bf`. Проверяемые артефакты: `t_2754742e` (порт тестов) и `t_cbd09f29` (проба поколения).

## 1. Содержимое коммитов: только тесты и отчёты — ПОДТВЕРЖДЕНО

```
$ git show --stat 8d664b1441
 work/managed-worker-tests-2026-12-24.md | 68 +++++++++++++++++++++++++++++++++
 1 file changed, 68 insertions(+)

$ git show --stat 9477df7640
 work/managed-worker-generation-probe-2026-12-24.md | 59 ++++++++++++++++++++++
 1 file changed, 59 insertions(+)

$ git show --stat 4a7d5d7f7515abacd7fc1a198f6963d7557b4b0d
 .../test_managed_worker_runtime_contract.py        | 131 +++++++++++++++++++++
 1 file changed, 131 insertions(+)
```

Ни один из трёх коммитов не трогает `gateway/`, `agent/`, `pm/`, `hermes_bootstrap.py`. Все три — предки `main` (`git merge-base --is-ancestor` → YES для каждого). Файл тестов в стволе: `git show main:tests/gateway/test_managed_worker_runtime_contract.py | wc -c` → 6438 Б, 131 строка — совпадает с утверждением карточки.

**Уточнение к телу карточки (дефект D1 ниже):** сам порт тестов — коммит `4a7d5d7f75`, а не `8d664b1441`; `8d664b1441` — отчёт порта. Существование утверждения («тесты в стволе») это не меняет.

## 2. Три теста: гарантия → чем видно из кода

| Тест | Какую гарантию проверяет | Чем это видно из кода теста |
|---|---|---|
| `test_worker_spawns_under_dash_p_with_code_root_and_imports_managed_worker` | Воркер спавнится как `sys.executable -P -c _WORKER_ENTRY <корень кода>` и реальный дочерний процесс импортирует `agent.managed_worker` | Вызывает продуктовый `_spawn_registered_worker`; обёртка `capture_spawn` на `session_worker_spawn.acquire_process` перехватывает фактический argv реального `Popen` и пропускает его (`return spawn(*args, **kwargs)`); далее `assert argv[1] == '-P'`, `argv[3] == worker._WORKER_ENTRY`, `argv[4] == str(code_root)`, `cwd == code_root`, и реальный кадр `hello['type'] == 'hello'` с `pid == process.pid` (строки 37–83) |
| `test_routed_worker_env_never_carries_hermes_owned_pythonpath` | Env маршрутизированного воркера не несёт Hermes-владемых записей PYTHONPATH; пользовательские сохраняются | Вызывает продуктовый `_worker_env` с подменённым `_is_routed_home` (продакшн импортирует его из модуля внутри функции — строка 478 `session_managed_worker.py` — поэтому патч модуля действует); сеет PYTHONPATH = владеемые записи + `/opt/user-lib`; `assert not (set(entries) & set(owned))` и `assert '/opt/user-lib' in entries` (строки 90–107) |
| `test_worker_finds_dependencies_without_pythonpath_via_bootstrap` | Под `-P` без PYTHONPATH в окружении `hermes_bootstrap` отрабатывает и сторонние зависимости импортируются | Реальный `subprocess.run([sys.executable, '-P', '-c', probe, code_root])` с окружением, из которого PYTHONPATH исключён (`assert 'PYTHONPATH' not in env`); маркер `socket.create_connection._hermes_happy_eyeballs` (ставится bootstrap — `hermes_bootstrap.py:162`) и `import psutil` (строки 110–131) |

Тесты поведенческие (вызывают продуктовые функции и спавнят реальные процессы), а не копирование реализации; change-detector'ов и чтения исходников в тестах нет.

### Мой прогон (собственный)

```
$ bash scripts/run_card_tests.sh tests/gateway/test_managed_worker_runtime_contract.py -v
...
============================== 3 passed in 1.10s ===============================
runner rc=0
```

(`scripts/run_tests.sh` в дереве карточки без явного PM-моста отвечает «environment missing or stale»; документированная ветка для worktree — `scripts/run_card_tests.sh`, унаследованный `.venv` родителя. Требование карточки «`scripts/run_tests.sh` → passed, failed=0» выполнено по существу: тот же runner-механизм, вывод `3 passed`, rc=0.)

## 3. Локаторы отчёта пробы: сошлись — ДА, кроме одного (D2)

Сверка по стволу (файлы не менялись между срезом пробы `16f6ed88ee` и `main`: `git diff --stat 16f6ed88ee main -- pm/environments.py hermes_bootstrap.py agent/managed_worker.py gateway/session_managed_worker.py` → пусто):

- `hermes_bootstrap.py:612` — `activate_dependencies(_root)` — **да**.
- `agent/managed_worker.py:10` — `import hermes_bootstrap` — **да**.
- `pm/environments.py:571` — `def activate_dependencies(project_root: Path) -> None:` — **да**.
- `pm/environments.py:588` — `environment = committed_venv(project_root)` — **да**.
- `pm/environments.py:361` — `def committed_venv(...)` → `return _recorded_venv(project_root) or payload_venv(project_root)` — **да**.
- `pm/environments.py:372` — `def _recorded_venv(...)` читает `runtime_facts_path` (`pm/environments.py:169` = `install_state_dir(project_root) / "facts.json"`) — **да**.
- `pm/environments.py:620` — `os.environ["PYTHONPATH"] = os.pathsep.join([str(project_root.resolve()), str(selected)])` — **да**.
- `pm/environments.py:621-622` — **нет, сдвиг на 3 строки**: перестройка `sys.path` (`sys.path[:] = [root, selected, *[entry ... if resolve(entry) != resolve(selected)]]`) находится на **618–619**; на 621–622 — `os.environ.pop("VIRTUAL_ENV", None)` и комментарий. Существо утверждения («удаляются только записи, равные выбранному поколению») по коду 618–619 верно.
- `grep -n _activated_dependency_site pm/environments.py` → пусто, rc=1 — **да** (памяти процесса о поколении в стволе нет).
- `gateway/session_managed_worker.py:669` — `argv = [sys.executable, '-P', '-c', _WORKER_ENTRY, str(cwd)]`; Popen строки 670–672; комментарий 667–668 «Seed only the checkout/install that owns this parent, not cwd or the profile's PYTHONPATH» — **да**.
- `gateway/session_managed_worker.py:493` — `env = build_subprocess_env(base=strip_launch_profile_env(os.environ.copy(), home), scrub_secrets=True)` — **да**.

### Независимое воспроизведение пробы

Скрипт пробы жив (`/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/genprobe/probe.py`, 4277 Б); прочитан — пишет только во временный `/tmp/genprobe-*` с временным home через `_HERMES_HOME_OVERRIDE`, живой install-state не трогает. Мой прогон:

```
$ PROBE_REPO_ROOT=<моя рабочая копия> python3 .../genprobe/probe.py
STEP1 gateway activated PYTHONPATH: .../environments/gen-a/lib/python3.14/site-packages
STEP2 facts.json переключён на: .../environments/gen-b
STEP3 worker(унаследовал PYTHONPATH шлюза=gen-a): rc=0
... PYTHONPATH=...gen-b... SYSPATH1=...gen-b...
STEP3 worker(без PYTHONPATH, как у маршрутизированного профиля): rc=0
... PYTHONPATH=...gen-b... SYSPATH1=...gen-b...
PROBE OK: поколение воркера = текущее закреплённое на момент его старта, не поколение шлюза
probe rc=0
```

Главный вывод пробы («воркер берёт текущее закреплённое поколение, закрепления за шлюзом нет») воспроизведён независимо и опирается на код.

## 4. Находки (четыре поля)

**D1. Тело карточки `t_022650bf` приписывает порт тестов не тому коммиту.**
- Что делает: указывает «коммит `8d664b1441` (порт трёх регрессионных тестов в `tests/gateway/test_managed_worker_runtime_contract.py`)».
- Что ломается: `git show --stat 8d664b1441` содержит только `work/managed-worker-tests-2026-12-24.md`; тесты принёс `4a7d5d7f75` (`131 +++`, только тестовый файл). Следующий ревьюер, сверяющий «тесты в 8d664b1441», получит ложное расхождение.
- Как исправить: в теле/сводке карточки заменить локатор на `4a7d5d7f75` (metadata карточки `t_2754742e` перечисляет оба коммита корректно).
- Если не исправить: долг по второй проверке закроется со ссылкой на коммит без тестов; поиск истории порта будет вести не туда.

**D2. Отчёт пробы: локатор перестройки sys.path сдвинут на 3 строки.**
- Что делает: «`pm/environments.py:621-622` перестраивает `sys.path`, удаляя только записи, равные выбранному поколению».
- Что ломается: на 621–622 лежат `os.environ.pop("VIRTUAL_ENV", None)` и комментарий; перестройка — на 618–619 (цитата в п.3). Кто пойдёт править «621-622», будет чинить не то место.
- Как исправить: в отчёте заменить `621-622` на `618-619` (в двух местах: «Дополнительное наблюдение» и «Находка»).
- Если не исправить: будущая правка «вычистить чужие поколения» будет наложена на VIRTUAL_ENV-pop.

**D3. Отчёт пробы: команда приёмки AC2 невоспроизводима.**
- Что делает: заявляет `grep -c 'поколение зависимост[ей]:' work/managed-worker-generation-probe-2026-12-24.md` → 1.
- Что ломается: класс `[ей]` матчит РОВНО ОДИН символ, а в тексте перед двоеточием два («зависимост**ей**:»); минимальная проверка `printf 'поколение зависимостей: берётся\n' | grep -c 'поколение зависимост[ей]:'` → 0 (rc=1). Заявленное «1» командой как написана не воспроизводится ни в какой локали.
- Как исправить: шаблон `поколение зависимостей:` (проверено: → 1, фраза встречается ровно один раз, строка 10 закоммиченного файла) или `зависимост[ей]+:`.
- Если не исправить: приёмка карточки `t_cbd09f29` содержит пруф, который не проходит при повторе.

**D4. Отчёт пробы: остаточное наблюдение о «смешанных поколениях» не подтверждается для прод-пути спавна.**
- Что делает: утверждает, что «унаследованный от шлюза site-packages старого поколения остаётся в sys.path резервной позицией… пакеты gen-a ещё импортируются (смешанные поколения в одном процессе)» — для воркера одиночного профиля.
- Что ломается: прод-спавн идёт под `-P` (stems: `session_managed_worker.py:669`, тест (а) это пинит), а `-P` не пускает унаследованный PYTHONPATH в `sys.path` вообще — чистить нечего. Мой замер на точной форме спавна (ребёнок `-P -c`, унаследованный `PYTHONPATH=gen-a`, активация gen-b): `GEN-A-IN-SYSPATH: False`, `GEN-B-IN-SYSPATH: True`. Утверждение верно лишь для гипотетического не-`-P` спавна или двойной активации в одном процессе — ни того, ни другого в стволе нет.
- Как исправить: в «Находка»/«Дополнительное наблюдение» снять оговорку про импортомость пакетов старого поколения для воркера (или пометить её как «только вне `-P`»); первая половина находки (воркер заново читает `facts.json` и берёт текущее закреплённое) — подтверждена и остаётся в силе.
- Если не исправить: оркестратор может принять продуктовое решение о закреплении поколения, опираясь на преувеличенный риск «смешанных поколений в одном процессе».

## 5. Ограничения проверки

- Прогон тестов выполнен в дереве карточки через `run_card_tests.sh` (унаследованный testenv родителя) — тот же механизм изоляции, что `run_tests.sh`; отдельного прогона в PM-install без зависимостей у базового интерпретатора не делал (та же оговорка, что у автора).
- Ветка `fix/managed-worker-path-trust` (`06edc5081b`) в этой проверке не ревьюилась — вне объёма карточки.

вердикт: PASS

пропущено: прогон в PM-install без зависимостей у базового интерпретатора и ревью ветки 06edc5081b (вне объёма карточки); риск: низкий — главный вывод пробы воспроизведён независимо (rc=0, gen-b в обоих сценариях), тесты прошли моим прогоном (3 passed, rc=0), а находки D1–D4 — дефекты локаторов/формулировок в отчётных файлах, не продуктового кода и не тестов; D4 требует снятия оговорки перед использованием отчёта как основания для продуктового решения о закреплении поколения.
