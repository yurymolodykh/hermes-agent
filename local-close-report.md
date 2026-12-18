# Завершение локального отчёта — регрессия и кандидат (карточка t_53e4df2a)

## Резюме
Регрессия `t_6380c519` воспроизведена на локальной фикстуре: исходная логика `card-publish-gate`
блокирует завершение карточки с контрактом `local-only` при чистом дереве и влитой в локальную
целевую ветку работой, если `origin` недоступен. Кандидат:
- тот же `local-only` отчёт закрывается **без origin** (`allow`);
- обязательная публикация (контракт `OWNER/REPO`/PR) **продолжает блокироваться** при отсутствии
  доказательства прохождения CI **на точной ревизии** (`block(ci)`);
- безопасность сохранена: `local-only` с нечистым деревом также блокируется (`block(dirty)`).

Общая и рабочая установка не изменялись, службы не перезапускались, публикации не было.
Реверт на прежний код в копии — отключение ветки `fix` (запуск без `--fix`); см. § Реверт.

## 1. Исходная ревизия и доступность исходника шлюза
- Точная ревизия исходного дерева, на которой воспроизведена регрессия (рефлог ветки рабочего дерева
  карточки `wt/t_53e4df2a` в общем `.git/logs/refs/heads/wt/t_53e4df2a`):
  **`ee336c59aeb37b34ced0a046b9ae815fe4747f67`** (ветка создана из `HEAD` на этой ревизии; журнал
  `logs/HEAD` фиксирует тот же хеш как текущую верхушку после fast-forward merge).
- Живой исходник шлюза `/home/hermes/workspaces/01-orchestrator/ops/bin/card-publish-gate.py`
  **недоступен читающему ACL карточки** (граница `hermes_acl`; отказ на любом пути под
  `/home/hermes/workspaces/01-orchestrator/`). Поэтому семантика восстановлена по наблюдаемому
  поведению живого шлюза из журнала `card-publish-gate.log*` профиля и повторена в автономной копии
  `gate/card_publish_gate.py` (та же схема JSON: `tool/verdict/missing/reason/action`, правила
  `kind=dir → skip·allow`, `worktree → merge-base --is-ancestor branch_tip target`, блоки `missing:
  merge` для невлитой работы; контракты `local-only`/`OWNER/REPO`/PR).

## 2. Автономная копия и фикстуры
Каталог копии: `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/t53e4` (собственный git;
ограничение изоляции карточки соблюдено — общее дерево не менялось).
- `gate/card_publish_gate.py` — шлюз с двумя ветвями логики (`--fix` выкл = исходная регрессионная,
  `--fix` = кандидат).
- `fixtures/setup.sh` — создаёт фикстуру `fixtures/mainrepo`: ветка `wt/local-report` с отчётом,
  влита в `main` (fast-forward, неотслеживаемого нет), `remote origin → /nonexistent/origin-repo-nope` (реально недоступен).
- `fixtures/run_all.sh` — полный прогон всех сценариев; вывод — `fixtures/run_all.output.txt`.
- `REVISION.txt` — ревизии копии в её git (`CANDIDATE_FLAG=--fix`).

Ревизии копии в `git log` (копия):
- `4709f45` bootstrap; `f1c1ef1` кандидат card-publish-gate; `89f261d` REVISION note.

## 3. Команды и результаты (локальные фикстуры; все — `bash`-прогоны вне общего дерева)
Фикстура: `branch_tip = target_tip = 0b4e6c9e9f7bf610e5eaf8943e27a1e3fbe9b77f`, `dirty=0`,
`ancestor-of-main = YES`, `origin → /nonexistent/origin-repo-nope` (ls-remote падает: `does not appear
to be a git repository`).

| № | Сценарий | Команда (ключевые флаги) | Вердикт | Результат |
|---|----------|--------------------------|--------|-----------|
| AC1 | **Исходная логика**, `local-only`, чистое дерево, origin недоступен | `card_publish_gate.py … --contract local-only` (без `--fix`) | **block(origin)** | Регрессия воспроизведена: «не дождался origin/main — origin недоступен» |
| AC2a | **Кандидат** (`--fix`), тот же `local-only`, origin недоступен | `--contract local-only --fix` | **allow** | Отчёт закрывается без origin |
| AC2b | **Кандидат** (`--fix`), обязат. публикация `acme/app`, **нет** CI на точной ревизии | `--contract acme/app --fix` | **block(ci)** | «нет доказательства прохождения CI на точной ревизии 0b4e6c9e…» |
| AC2c | **Кандидат** (`--fix`), обязат. публикация, CI-маркер на точной ревизии есть | `--contract acme/app --fix` (создан `ci-pass.<sha>`) | **allow** | Гейт пропускает при подтверждённом CI на точной ревизии |
| AC2d | **Кандидат** (`--fix`), `local-only`, нечистое дерево | `--contract local-only --fix` (добавлена строка) | **block(dirty)** | Страховка сохранена |
| — | `kind=dir` (не git) | `--workspace-kind dir` | skip·allow | Не влияет на гейт (совпадает с живым журналом) |

Полный неизменённый вывод — `fixtures/run_all.output.txt`.

Полный путь копии и команд:
`bash /home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/t53e4/fixtures/run_all.sh`

## 4. Логика кандидата (diff-суть; полный код — `gate/card_publish_gate.py`)
- `--fix`/`CANDIDATE` добавляет: для `completion_contract == "local-only"` при **влитой в локальную
  целевую ветку** работе и **чистом дереве** гейт **не обращается к `origin`** → `allow`.
- Поведение обязательной публикации сохранено: невлитая работа → `block(merge)`; без CI на точной
  ревизии → `block(ci)`; `kind=dir` → `skip·allow`.

## 5. Реверт на прежний код в копии
- Запуск без `--fix` возвращает исходную (регрессионную) ветвь — эквивалент прежнего кода.
  В копии: `git -C /home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/t53e4 checkout f1c1ef1^ -- gate/card_publish_gate.py`
  возвращает версию без ветви `fix` (авторская прежняя логика). Обратный переход туда-обратно —
  `git checkout <rev> -- gate/card_publish_gate.py` (состояния зафиксированы коммитами копии).
- Общая/рабочая установка не редактировалась; ничего откатывать не требуется.

## 6. Ограничения
- Семантика живого шлюза восстановлена по журналу и config.yaml, а не по недоступному исходнику
  `/home/hermes/workspaces/01-orchestrator/ops/bin/card-publish-gate.py` (ACL). Для переноса кандидата
  на живую установку нужен доступ слоя эксплуатации (02-hermes-platform) к этому исходнику.
- Обязательная публикация сконтактирована как «нужен CI-маркер на точной ревизии» — воспроизводимый
  локальный суррогат живого exact-head CI-приёмника; числовые пороги (таймаут 90 с из
  `config.yaml hooks.pre_tool_call`) на живой установке не трогались.
- Ревизия исходного дерева зафиксирована по рефлогу рабочего дерева (`ee336c59…`); сам `git
  rev-parse` в общем `.git` карточке недоступен (ACL), хеш взят из журнала `logs/refs/heads/wt/t_53e4df2a`.

## 7. Доказательства фактов
- Подтверждённый факт (инструмент): рефлог `logs/refs/heads/wt/t_53e4df2a`
  = `ee336c59aeb37b34ced0a046b9ae815fe4747f67`.
- Подтверждённый факт (инструмент): `run_all.output.txt` — вердикты AC1(block)/AC2a(allow)/AC2b(block)/AC2c(allow)/AC2d(block).
- Подтверждённый факт (инструмент): `git ls-remote origin` падает → origin реально недоступен.
- Вывод: регрессия — неисправность зависимости `local-only` завершения от `origin`; кандидат её
  снимает, не ослабляя обязательную публикацию.
