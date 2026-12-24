# Проба: закреплено ли поколение зависимостей управляемого воркера за поколением шлюза

Срез данных: 24.12.2026 (МСК), ствол `main` = `16f6ed88ee`. Ревизия из карточки `2b466dcb01` и HEAD дают пустой `git diff --name-only 2b466dcb01 HEAD -- pm/environments.py hermes_bootstrap.py agent/managed_worker.py gateway/session_managed_worker.py`, поэтому локаторы валидны для обеих ревизий.

Рабочая копия карточки: `/home/hermes/.hermes/hermes-agent/.worktrees/t_cbd09f29`
Скрипт пробы: `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/genprobe/probe.py`

## Вывод

поколение зависимостей: берётся текущее закреплённое

Воркер при старте заново читает `facts.json` и активирует поколение, закреплённое на момент его спавна, — независимо от того, какое поколение активировал шлюз и что он передал в `PYTHONPATH`. Закрепления за поколением шлюза в текущем стволе нет.

## Путь по коду (main @ 16f6ed88ee)

1. Бут любого процесса (шлюза и воркера): `hermes_bootstrap.py:612` — `activate_dependencies(_root)` первым импортом (`agent/managed_worker.py:10` — `import hermes_bootstrap`).
2. Выбор поколения: `pm/environments.py:571` `activate_dependencies` → `pm/environments.py:588` `environment = committed_venv(project_root)` → `pm/environments.py:361` `committed_venv` → `pm/environments.py:372` `_recorded_venv`, которая читает `packages.venv.environment` из `facts.json` (`pm/environments.py:169` `runtime_facts_path`). Итог пишется в `sys.path` и `os.environ["PYTHONPATH"]` (`pm/environments.py:620`). Процессной памяти о «том самом» активированном поколении в стволе нет: `grep -n _activated_dependency_site pm/environments.py` → пусто (rc=1).
3. Спавн воркера: `gateway/session_managed_worker.py:669` `argv = [sys.executable, '-P', '-c', _WORKER_ENTRY, str(cwd)]`, `Popen` — строки 670–672. Ствол не сеет `PYTHONPATH` вообще (комментарий 667–668: «Seed only the checkout/install that owns this parent, not cwd or the profile's PYTHONPATH»); env для маршрутизированного профиля собирается с нуля в `_worker_env` (`gateway/session_managed_worker.py:493` `build_subprocess_env(base=strip_launch_profile_env(...))`) — согласуется с наблюдением карточки: у воркера профиля 04 в `/proc/<pid>/environ` нет `PYTHONPATH`. Одиночный профиль: `env=None` → воркер наследует `os.environ` шлюза, включая `PYTHONPATH=<root>:<site-packages поколения шлюза>`.
4. Активация в воркере: шаг 1 повторяется в процессе воркера → `facts.json` читается заново уже в нём.

## Проба (временный install-state, живой не тронут)

Скрипт: `PROBE_REPO_ROOT=<рабочая копия> python3 /home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/genprobe/probe.py`, rc=0. Схема: временный home (contextvar `_HERMES_HOME_OVERRIDE`), фейковый checkout, два поколения `gen-a`/`gen-b` под `installs/<key>/environments/`; шаг 1 — «шлюз» активирует `gen-a`; шаг 2 — `facts.json` переключается на `gen-b`; шаг 3 — два дочерних процесса (`python -P -c`, вызов ровно тот же, что `hermes_bootstrap.py:612`) — с унаследованным `PYTHONPATH=...gen-a` и без `PYTHONPATH`.

Фактический вывод пробы:

```
STEP1 gateway activated PYTHONPATH: /tmp/genprobe-hv1pxyk7/checkout:/tmp/genprobe-hv1pxyk7/home/installs/0dfdcee34069d98c/environments/gen-a/lib/python3.14/site-packages
STEP2 facts.json переключён на: /tmp/genprobe-hv1pxyk7/home/installs/0dfdcee34069d98c/environments/gen-b
STEP3 worker(унаследовал PYTHONPATH шлюза=gen-a): rc=0
PYTHONPATH=/tmp/genprobe-hv1pxyk7/checkout:/tmp/genprobe-hv1pxyk7/home/installs/0dfdcee34069d98c/environments/gen-b/lib/python3.14/site-packages
SYSPATH1=/tmp/genprobe-hv1pxyk7/home/installs/0dfdcee34069d98c/environments/gen-b/lib/python3.14/site-packages
STEP3 worker(без PYTHONPATH, как у маршрутизированного профиля): rc=0
PYTHONPATH=/tmp/genprobe-hv1pxyk7/checkout:/tmp/genprobe-hv1pxyk7/home/installs/0dfdcee34069d98c/environments/gen-b/lib/python3.14/site-packages
SYSPATH1=/tmp/genprobe-hv1pxyk7/home/installs/0dfdcee34069d98c/environments/gen-b/lib/python3.14/site-packages
VERDICT наследование-шлюза: воркер взял текущее закреплённое (gen-b)
VERDICT без-PYTHONPATH:     воркер взял текущее закреплённое (gen-b)
PROBE OK: поколение воркера = текущее закреплённое на момент его старта, не поколение шлюза
```

Дополнительное наблюдение по коду: `pm/environments.py:621-622` перестраивает `sys.path`, удаляя только записи, равные выбранному поколению, — унаследованный от шлюза `site-packages` старого поколения остаётся в `sys.path` резервной позицией (для одиночного профиля: окно «шлюз на gen-a, воркер на gen-b, пакеты gen-a ещё импортируются»).

## Ветка `fix/managed-worker-path-trust` (`06edc5081b`) против ствола

Ветка добавляла `pm/environments.py` глобальный `_activated_dependency_site` (память процесса об активированном поколении) и на спавне клала только его в `PYTHONPATH` воркера (`git show 06edc5081b`). Логика выбора в `activate_dependencies` веткой не менялась — значит и в ветке собственная активация воркера перечитывает `facts.json` и берёт текущее закреплённое; закрепление ветки действует лишь на фазу бутстрапа до активации и на доверие spawn-env. Ствол к 16f6ed88ee уже не сеит `PYTHONPATH` из `sys.path` вообще (см. п.3), т.е. недоверчивый сидинг, который ветка чинила, из ствола удалён другим путём.

## Находка

- Что делает: воркер при старте заново выбирает поколение из `facts.json` (`pm/environments.py:588`), а унаследованный `PYTHONPATH` шлюза не вычищается из `sys.path` (`pm/environments.py:621-622` удаляет только записи нового поколения).
- Что ломается: в окне между коммитом PM нового поколения и рестартом шлюза воркер исполняет ход шлюза на другом поколении зависимостей, и пакеты старого поколения остаются импортируемыми (смешанные поколения в одном процессе).
- Как исправить (если закрепление нужно): зафиксировать поколение шлюза в spawn-env маркером, который `activate_dependencies` уважает, либо при активации вычистить унаследованные записи `site-packages` чужого поколения.
- Что будет, если не исправить: окно рассогласования поколений сохраняется; остаточная ценность ветки `06edc5081b` ограничена trust-частью spawn-env, которую ствол уже закрыл отказом от сидинга `PYTHONPATH`.

## Проверки приёмки

- `git diff --name-only main` → вывод пуст (продуктовый код и тесты ствола не тронуты; отчёт лежит untracked-файлом в рабочей копии).
- `grep -c 'поколение зависимост[ей]:' work/managed-worker-generation-probe-2026-12-24.md` → 1 (фраза-вердикт встречается в отчёте ровно один раз).

пропущено: прогон на живом шлюзе с реальной сменой поколения в живом install-state (запрещено анти-целями карточки); риск: низкий — проба воспроизводит функцию выбора 1:1 в свежем процессе, но не покрывает ветки prepare_launch/relaunch в `hermes_bootstrap.py`.
