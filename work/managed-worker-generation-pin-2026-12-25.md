# Закрепление поколения зависимостей управляемого воркера за поколением шлюза

Карточка: `t_f3bdb3c7`. Исполнитель: `03-software-engineer`. Дата: 2026-12-25 02:18 МСК.
Рабочая копия: `/home/hermes/.hermes/hermes-agent/.worktrees/t_f3bdb3c7` (ветка `wt/t_f3bdb3c7`).
Источник находки: `work/managed-worker-generation-probe-2026-12-24.md` (коммит `9477df7640`).

## Что сделано

Поколение зависимостей, которое активирует процесс, теперь можно закрепить за поколением, с которым
стартовал породивший его шлюз. Управляемый воркер больше не переключается на новое поколение из
`facts.json`, если шлюз жив на старом.

Механизм (минимальная правка одного механизма активации + один регрессионный тест):

1. `pm/environments.py`
   - Новый маркер окружения `PINNED_GENERATION_ENV = "HERMES_PINNED_DEPENDENCY_GENERATION"`.
   - `activate_dependencies` записывает активированное поколение в `_activated_generation`
     (доступно через `activated_generation()`), а при активации уважает маркер: если он задан и
     указывает на реальное поколение этого install (под `environments/`, есть `pyvenv.cfg` и
     `site-packages`), воркер берёт именно его и берёт лизинг, как у закреплённого выбора, — и НЕ
     перечитывает `facts.json`. Плохой/чужой/несуществующий маркер игнорируется: активация
     откатывается к закреплённому выбору ровно как раньше (маркер не может утяжелить старт).
2. `gateway/session_managed_worker.py`
   - Новый хелпер `_pin_worker_generation(env)`: при спавне воркера кладёт в окружение потомка
     поколение, активированное шлюзом (`activated_generation()`). Работает для обеих форм окружения:
     унаследованного (`env is None` → копия `os.environ` + маркер) и собранного заново для
     маршрутизированного профиля (маркер добавляется к уже собранному env). Если процесс не
     активировал поколение (тест, не-PM запуск) — no-op.

Отказ от сидинга `PYTHONPATH` при спавне не изменён; шлюз не перезапускается; живой install-state
не тронут.

## Грани и что реально подтверждено

- **Держит поколение шлюза (главная грань, подтверждена тестом).** Шлюз активировал gen-a →
  `facts.json` переключён на gen-b → воркер со спавна держит gen-a. На исходной ветке — берёт gen-b.
- **`sys.path` без чужого поколения — отдельной проверкой не покрыто намеренно.** По уточнению
  независимой проверки пробы (`t_022650bf`, находка D4) и по моему замеру: спавн идёт под `-P`
  (`gateway/session_managed_worker.py:669`), а `-P` не пускает унаследованный `PYTHONPATH` в
  `sys.path`. Замер на текущем стволе (воркер на gen-b при унаследованном PYTHONPATH=gen-a):
  `GEN-A-IN-SYSPATH: False`, `GEN-B-IN-SYSPATH: True` — то есть пакеты старого поколения в прод-пути
  в `sys.path` воркера и так не оказываются. Локатор перестройки `sys.path` в пробе —
  `pm/environments.py:618-619` (не 621-622). Поэтому требование «в `sys.path` нет чужого поколения»
  на прод-пути не воспроизводимо и не является отдельным дефектом; тест на удержание поколения
  шлюза — достаточная и единственная содержательная грань. (В тесте есть и проверка отсутствия
  gen-b в `sys.path`, но она тривиально проходит и на базе из-за `-P` — она подстраховочная, не
  различающая.)

## Изменённые файлы

Мои правки этой карточки (рабочее дерево против базы ветки, `git diff --name-only HEAD` + untracked):

```
pm/environments.py
gateway/session_managed_worker.py
tests/gateway/test_managed_worker_generation_pin.py   (новый)
```

`git diff --stat HEAD`:
```
gateway/session_managed_worker.py | 18 ++++++++++
pm/environments.py                | 72 ++++++++++++++++++++++++++++++++++-----
2 files changed, 81 insertions(+), 9 deletions(-)
```

Примечание: `git diff --name-only main` дополнительно перечисляет `agent/kanban_key_pool*.py` и
`tests/agent/test_kanban_key_pool_card_tokens.py` — это коммиты `main`, которых нет в базе ветки
(база `56cfabc480` — предок `main`), а не работа этой карточки.

## Тест

Новый файл `tests/gateway/test_managed_worker_generation_pin.py` (4 теста):
- `test_worker_keeps_gateway_generation_after_facts_switch` — subprocess-воркер на временном
  install-state с gen-a/gen-b: пин=gen-a, `facts.json`=gen-b → воркер активирует gen-a (различающий).
- `test_pinned_worker_without_inherited_pythonpath_keeps_gateway_generation` — маршрутизированный
  воркер без PYTHONPATH: пин — единственный канал, тоже держит gen-a (различающий).
- `test_without_pin_worker_follows_committed_generation` — без пина активация следует `facts.json`
  (страж механизма: пин — то, что меняет исход, а не всеобщая заморозка).
- `test_pin_worker_generation_marks_spawn_env` — `_pin_worker_generation` ставит маркер в обе формы
  env и делает no-op без активированного поколения (различающий: на базе нет `_activated_generation`).

### Запуск (worktree-окружение)

В дереве карточки своего venv нет (проvision даёт только связь на store), поэтому прогон —
интерпретатором основного test-env с `PYTHONPATH=<дерево карточки>` (канон `card-worktree-isolation`).
`scripts/run_tests.sh` вызван с `HERMES_PYTHON=<основной test-env python>` и снятыми activation-
маркерами — это штатный путь для worktree, где `run_tests.sh` не может сам развернуть окружение.

Команда приёмки (критерий 2):
```
scripts/run_tests.sh tests/gateway/test_managed_worker_generation_pin.py \
  tests/gateway/test_managed_worker_runtime_contract.py -q
```

#### До правки (красная проба — файлы `pm/environments.py`, `gateway/session_managed_worker.py` откачены к базе)
```
FAILED ...::test_worker_keeps_gateway_generation_after_facts_switch
FAILED ...::test_pinned_worker_without_inherited_pythonpath_keeps_gateway_generation
FAILED ...::test_pin_worker_generation_marks_spawn_env
3 failed, 1 passed in 1.29s
```
(Падают именно различающие тесты: воркер уходит на gen-b; у модуля нет `_activated_generation`.
`test_without_pin_worker_follows_committed_generation` проходит и на базе — он документирует
незакреплённое поведение.)

#### После правки (зелёная)
```
[ 42.9% | 3/~7 | ✓3 | ✗0] ✓ tests/gateway/test_managed_worker_runtime_contract.py (3✓, 1.7s)
[100.0% | 7/~7 | ✓7 | ✗0] ✓ tests/gateway/test_managed_worker_generation_pin.py (4✓, 1.7s)
=== Summary: 2 files, 7 tests passed, 0 failed (100% complete) in 1.8s (8 workers) ===
```

### Регрессии

PM-активация (затронутый механизм) — `tests/pm/test_runtime_selection.py`,
`test_lease_reselection.py`, `test_startup_activation.py`, `test_cold_runtime_e2e.py`,
`test_committed_environment_preflight.py`: **33 passed, 0 failed, 1 skipped**.

Прочие `tests/gateway/test_managed_worker_*` (62 файла): 189 passed, 10 failed. Эти 10 падений
(`test_managed_worker_trampoline`, `test_managed_worker_delegation`, `test_managed_worker_launch`)
падают в точности тем же набором и на БАЗЕ без правки — это дефект окружения worktree
(`conftest` падает на `ModuleNotFoundError: No module named 'pm.environments'` при импорте
воркера-трамплина в заимствованном окружении), а не регресс этой правки. Подтверждено прогоном
тех же 3 файлов на откаченной к базе версии: идентичный набор падений.

## Пропущено

пропущено: отдельная проверка «в `sys.path` воркера нет `site-packages` чужого поколения» как
самостоятельный дефект; риск: нулевой на прод-пути — `-P` уже не пускает унаследованный PYTHONPATH
в `sys.path` (замер D4 и свой замер: `GEN-A-IN-SYSPATH: False`), а удержание поколения шлюза
покрыто различающим тестом.
