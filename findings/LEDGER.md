# LEDGER — наблюдения по хвосту t_55e5d260 (checkpoint_manager / cache/scratch)

Карточка: t_5462c4e6. Дата первого замера: 2026-12-14 17:11 MSK.
Слияние правки `tools/checkpoint_manager.py`: коммит `2c874d2a3e` (Merge branch 'wt/t_55e5d260'),
2026-12-14 16:46:58 +0300. Окно суток после слияния: `2026-12-14 16:46:58 → 2026-12-15 16:46:58 MSK`.

## 1. Профиль 02 — суточный счёт ошибок `ERROR tools.checkpoint_manager` класса `unable to stat ... hermes-acl-report`

Точка истины: `/home/hermes/.hermes/profiles/02-hermes-platform/logs/agent.log`.

Замер на 2026-12-14 17:11 MSK (прогресс окна после слияния ≈ 25 мин):
- Всех строк `ERROR tools.checkpoint_manager` с `unable to stat` и `hermes-acl-report`: **3**, все — **до слияния** (вне окна суток после 16:46:58):
  - `2026-12-14 12:41:29,710` — `fatal: unable to stat 'hermes-acl-report-1ythlhmj/report.json': Нет такого файла или каталога`
  - `2026-12-14 12:57:59,845` — `fatal: unable to stat 'hermes-acl-report-5v87d5y7/report.json': Нет такого файла или каталога`
  - `2026-12-14 12:59:04,294` — `fatal: unable to stat 'hermes-acl-report-j1raogfx/report.json': Нет такого файла или каталога`
- В окне **после слияния** (16:46:58 → 17:11): **0** строк класса `unable to stat ... hermes-acl-report`.
- Примечание: в 16:34–16:39 в этом же журнале есть другой класс ошибок checkpoint_manager
  (`Отказано в доступе` / permission denied по `relay-test-*/` и `.nstat.*`) — это НЕ класс задачи
  (`unable to stat ... hermes-acl-report`) и относится к тестовым триггерам родительской карточки.

> Ожидание критерия 1 (0 за полные сутки) требует полного окна `2026-12-14 16:46:58 → 2026-12-15 16:46:58`.

**ИТОГ (полный замер по истечении окна, 2026-12-15 16:48 MSK):**
Окно `2026-12-14 16:46:58 → 2026-12-15 16:46:58 MSK` охватывает два файла журнала:
`agent.log.1` (12/14 04:20 → 12/15 03:10) и `agent.log` (12/15 03:20 → 16:48).
Разбор построчно по временной метке всех строк `ERROR tools.checkpoint_manager` в окне:
- Всего строк `ERROR tools.checkpoint_manager` в окне: **24** — все 12/15 12:38–12:54, класс **НЕ** `unable to stat ... hermes-acl-report`
  (классы: `error: open(".nstat.u0"): Отказано в доступе`, `warning: не удалось открыть каталог «relay-test-*/»: Отказано в доступе`,
  `fatal: unable to stat 'cron/.db-shm'...`, `fatal: unable to stat 'cron/-/.'...`, `Не удалось создать <store>/indexes/*.lock`: Файл существует, `git timed out`).
- Строк класса `unable to stat 'hermes-acl-report-.../report.json'` в окне: **0**.
- `grep -c 'hermes-acl-report' agent.log` (12/15) = **0**; в `agent.log.1` все 3 вхождения этого класса — 12/14 12:41/12:57/12:59, **до слияния**.
- **Результат критерия 1: 0** — целевой класс ошибок полностью устранён за сутки после слияния.

## 2. Профили 03-software-engineer и 15-sre-qa — проект с workdir под `cache/`

Снято тем же штатным путём, что и в профили 02 (`_drop_excluded_project`: `git update-ref -d refs/hermes/<hash>` +
удаление `indexes/<hash>` и `projects/<hash>.json`; каталоги `cache/` не чистились).

### Профиль 03-software-engineer
Снятые проекты (store: `/home/hermes/.hermes/profiles/03-software-engineer/checkpoints/store`):
- `projects/196f892a6a00cf64.json` → workdir `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch`
- `projects/2f51338ad9b8df0e.json` → workdir `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/pwb/dl`

Замер объёма (до → после):
- `du -sm .../checkpoints`: **525 → 524 МБ** (физ. реклам объекта отложен до периодического gc, как в профили 02)
- `du -sm .../cache`: **34 → 34 МБ** (не чистился по границе; снята только регистрация в store)
- `du -sm .../cache/scratch`: **27 → 27 МБ** (не чистился)

После снятия: 0 записей cache/scratch в `projects/*.json`, 0 refs `196f892a6a00cf64`/`2f51338ad9b8df0e`
(loose и packed-refs очищены), 0 index.

### Профиль 15-sre-qa
Снятый проект (store: `/home/hermes/.hermes/profiles/15-sre-qa/checkpoints/store`):
- `projects/bce4afc63da67bff.json` → workdir `/home/hermes/.hermes/profiles/15-sre-qa/cache/scratch`

Замер объёма (до → после):
- `du -sm .../checkpoints`: **305 → 305 МБ** (объекты cache-проекта малы/разделяемы; реклам отложен до gc)
- `du -sm .../cache`: **102 → 102 МБ** (не чистился по границе)
- `du -sm .../cache/scratch`: **93 → 93 МБ** (не чистился)

После снятия: 0 записей cache/scratch в `projects/*.json`, 0 refs `bce4afc63da67bff`, 0 index.

## 3. Статус

- Крит.1 (профиль 02, счёт за сутки после слияния): **выполнено** — полное окно `2026-12-14 16:46:58 → 2026-12-15 16:46:58 MSK`
  истекло; счёт целевого класса `unable to stat ... hermes-acl-report` = **0** (см. ИТОГ в разделе 1).
- Крит.2 (профили 03/15): выполнено — оба профиля имели cache/scratch проект; сняты штатным путём, замеры выше.
  Повторная проверка 2026-12-15 16:48 MSK: `projects/*.json` обоих профилей — 0 записей с `workdir` под `cache/`;
  каталоги cache не чистились (03: cache 7МБ, checkpoints 167МБ; 15: cache 8МБ, checkpoints 243МБ — c тех пор
  прошёл прунинг scratch, цифры изменились от замера 17:11, но признаков рецидива cache-проектов нет).
- Крит.3 (строка в этом LEDGER с датой замера): выполнено — строки `2026-12-14 17:11 MSK` и итог `2026-12-15 16:48 MSK` в этом файле.
