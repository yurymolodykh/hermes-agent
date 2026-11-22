# ВЕРДИКТ R3 — приёмка пересобранной ветки чекпойнт-замков (t_9be97024)

Ревьюер: 09-independent-reviewer. Дата: 2026-11-22, ~19:00 MSK.
Модель/провайдер этого прогона: deepseek-v4-flash / letovo.
Предмет: ветка `wt/t_61269209`, единственный коммит `a378b52101028a4ac1c94deee7ce2468f3bfe0f5`
поверх `beeb962353`, worktree `/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209`.
Эталон сверки: снимок первого круга
`/home/hermes/.hermes/profiles/01-orchestrator/durable/checkpoint-locks-recovery/`
(контрольные суммы в `recovery-manifest.md` сверены — 5/5 OK) и вердикт R2
`/home/hermes/.hermes/kanban/attachments/t_3e4b45f4/VERDICT-REVIEW-R2.md`.

## Вердикт: **approved_with_limitations**

Все пункты приёмки 1–5 подтверждены собственными прогонами и чтением кода. Найдены два
дефекта уровня P3 (ни один не блокирует приёмку и не воспроизводится на реальных состояниях
файловой системы), и одно ограничение вне полномочий этой карточки (merge/рестарт).

---

## 1. Сверка с прежним вердиктом R2 §1 — чек-лист пройден

Проверял своим пробником, написанным заново (`probe.py` в скрэтче этого прогона; старый
лежал в удалённом scratch-workspace), и чтением кода, а не по отчёту исполнителя.

| Требование R2 §1 | Локатор | Подтверждение |
|---|---|---|
| `_unstage_excluded` → `(ok, error)` | `tools/checkpoint_manager.py:296-330` | да, `return False, err or "git ls-files --cached failed"` / `"git rm --cached failed"` |
| `_drop_oversize_from_index` → `(ok, error)` | `tools/checkpoint_manager.py:1785-1832` | да, все три выхода возвращают пару |
| 5 стадий отказа → `_record_failure` → `_notify` | `checkpoint_manager.py:1630,1640,1662,1690,1701` | да, по одной записи на стадию |
| preflight `git add` под `if not self._last_failure` | `tools/checkpoint_locks.py:411-418` (`_record_stage_failure`) | да |
| `no changes` / `empty tree` молчат | `tools/checkpoint_locks.py:464-486` (`_nothing_to_snapshot`) | да, только `logger.debug` |

Мой прогон (`probe.json`, ключ `stages`) — по одной инъекции на стадию:

| инъекция | taken | notice_count | notice называет стадию | last_failure.stage |
|---|---|---|---|---|
| `unstage excluded` | false | 1 | да | `unstage excluded` |
| `oversize cleanup` | false | 1 | да | `oversize cleanup` |
| `git write-tree` | false | 1 | да | `git write-tree` |
| `git commit-tree` | false | 1 | да | `git commit-tree` |
| `git update-ref` | false | 1 | да | `git update-ref` |

Штатные пропуски (`probe.json` → `stages.benign`): `first_taken=true`, `second_taken=false`,
`notices=[]`, `last_failure=null`; отдельный пустой проект: `empty_tree.taken=false`,
`notices=[]`, `last_failure=null`. Retry-путь не затирается общим: `probe.json` →
`preflight = {"stage": "git add (index lock held)", "kept_specific": true}`.

**Уведомление реально оседает комментарием в карточке.** `probe_card.py` (отдельный процесс,
временный `HERMES_KANBAN_HOME`, запись читается обратно из `task_comments`):
`notice_rows_naming_stage=1`, `deduped_to_one=true`, автор `checkpoint-manager`, тело содержит
стадию и путь. То есть это не «callback сработал», а строка в БД карточки.

## 2. Сверка со снимком первого круга — расхождения перечислены

Контрольные суммы снимка сходятся (`sha256sum` 5/5 OK), сравнивать было с чем.

| файл | sha256 снимка | sha256 ветки | изменённых строк |
|---|---|---|---|
| `tools/checkpoint_manager.py` | `cf42e938e992` | `ba9661d72452` | 202 |
| `tools/checkpoint_locks.py` | `3bcb8c0a4b7c` | `79d3fe7d918d` | 226 |
| `tools/checkpoint_notice.py` | `33cbcc8c4542` | `ba450998cf80` | 17 |
| `hermes_cli/checkpoints.py` | `ff1f74aa2125` | `ff1f74aa2125` | **0 — идентичен снимку** |
| `agent/agent_init.py` | `cb51fa2281f5` | `df8287e24e4d` | 17 |

Состав дельты — ровно две заявленные вещи и ничего сверх:

**(а) Дельта второго круга** — `(ok, error)` у двух функций, `_record_failure` на пяти стадиях,
`_record_stage_failure` с защитой `if not self._last_failure`, вынос `_nothing_to_snapshot`
из `_take` (сложностной лимит ветки), `journal and result.scanned and not dry_run` (dry-run
больше не пишет журнал — это исправление, а не регресс; подтверждено тестом
`test_dry_run_reports_without_removing`, 26 passed).

**(б) Переработка структуры** — `LockHygiene` + `build_manager` в `tools/checkpoint_locks.py`,
`CheckpointManager(LockHygiene)`, `index_lock_contention` переехал из менеджера в
`checkpoint_locks.py` (там же и используется), `agent_init` переведён на `build_manager`.
Сверка перенесённых функций по AST (`compare_moved.py`): `lock_report` — 0 строк отличий,
`_failure_message` — 0 строк, `_record_failure` — только добавленный локальный `import time`,
`_notify` — 12 строк (только форма `except`/логирования), `_sweep_index_locks_once` — 9 строк,
`_stage_with_lock_retry` — 9 строк. `_stage_with_oversize_preflight` и `_drop_oversize_from_index`
не менялись по существу (только пара `(ok, err)`). Семантика sweep/журнала не сдвинута:
`LockDecision` и `SweepResult` побайтово те же, `_append_journal` тот же, добавлено лишь поле
`holder` в запись «kept» (R2 этого и требовал: «журнал должен назвать процесс-держателя»).

**Единственное расхождение, которое я не отношу ни к (а), ни к (б)** — сужение обработки
исключений (см. §6, находка P3-1). Оно молчаливое и затрагивает именно «логику sweep», которую
карточка просила считать находкой при любом изменении.

## 3. Тесты — прогнаны мной, с настоящим кодом возврата

Прогон из распакованного `git archive` ветки (`/var/tmp/revbranch2`), чтобы не загрязнять
worktree исполнителя и не упираться в страж деревьев:

- `tests/tools/test_checkpoint_index_locks.py` → **26 passed** rc=0 (требование карточки ≥26).
- широкий набор (`index_locks`, `manager`, `size_cap`, `gitlinks`, `path_roundtrip`,
  `store_self_exclusion`) → **181 passed, 2 skipped**, rc=0, 74.5 s.
- Два «известных пре-существующих падения» из R2 в этом окружении **проходят на обеих
  сторонах**: на ветке `2 passed`, на неразбавленной базе `beeb962353` (`/var/tmp/revbase`)
  тоже `2 passed`. Регрессии нет; прошлые падения были артефактом окружения R2
  (`home_io_guard` ругался на путь worktree), а не свойством кода.
- `ruff check` (конфиг репозитория, `select = PLW1514, ASYNC210, …`) на 6 файлах →
  `All checks passed!`, rc=0.
- `python -m py_compile` пяти модулей → OK.
- `scripts/code_health --base beeb962353` в чистом worktree `/var/tmp/wt-review` →
  `code health: 6 files vs beeb96235392: 0 blocking, 0 advisory`, rc=0.

## 4. Живые свойства — все четыре подтверждены

- **Аварийная смерть с удержанным замком.** `probe.json` → `crash`: `victim_rc=-9`,
  `lock_existed_before_kill=true`, `lock_survived_kill=true`, следующий запуск →
  `checkpoint_taken_after_crash=true`, `lock_after_next_run=false`, `checkpoint_count=2`,
  и ровно одно уведомление «released an abandoned index lock … the checkpoint is being retried»
  с путём журнала.
- **Живой держатель не снимается.** `probe.json` → `live_holder`: реальный
  `git update-index --index-info` держал замок; `sweep_removed=[]`,
  `sweep_kept_reason=["owner possible: pid 2608567 (git update-index --index-info)"]`,
  `release_dead_lock_returned=false`, `lock_still_present=true`.
- **`hermes checkpoints locks --all-profiles` на реальном флоте.** `probe.json` → `fleet`:
  rc=0, `Total: removable=0 kept=0`, журналы четырёх профилей не изменились
  (`journal_sizes_unchanged=true`), stderr пуст. Read-only подтверждён.
- **`--clean` журналирует по строке на профиль.** `probe.json` → `clean`: на синтетическом
  two-profile root `Total: removable=2 kept=0`, у каждого профиля `lock_gone=true`,
  `journal_lines=1`, `action="removed"`.
- **Границы реального флота не тронуты.** Журналы живой системы: 02 — 2 записи, 03 — 2,
  05 — 1, 15 — 2; все записи `removed`, `zero bytes, no live holder`, метки времени
  07:42/08:10/15:28 UTC — ни одна не создана моими прогонами. Ref-ы сторов на месте
  (02 — 41, 03 — 24).

## 5. Границы изменения

`git diff --name-only beeb962353..HEAD` → ровно 6 файлов:
`agent/agent_init.py`, `hermes_cli/checkpoints.py`, `tests/tools/test_checkpoint_index_locks.py`,
`tools/checkpoint_locks.py`, `tools/checkpoint_manager.py`, `tools/checkpoint_notice.py`.
`+1309 / −58`. Файлов `config|*.yaml|*.json|*.toml` в диффе нет. В диффе нет ни одного
изменения `retention`/`_prune`/`max_snapshots`/`max_total_size_mb`/`_MAX_FILES` — блок `_prune`
побайтово совпадает со снимком (`PRUNE IDENTICAL`). Дерево worktree исполнителя чистое
(`git status --porcelain` → 0 строк). Чекпойнты не удалялись: sweep трогает только
`indexes/*.lock` нулевого размера без доказанного держателя, каждый случай журналируется
(тест `test_sweep_ignores_locks_outside_the_indexes_directory`).

---

## 6. Найденные дефекты

### P3-1. Сужение `except` делает контракт «ensure_checkpoint never raises» условным

Локаторы:
- `tools/checkpoint_locks.py:156` — `except ImportError` вместо `except Exception`
  (снимок ловил всё);
- `tools/checkpoint_locks.py:161` — `except OSError` вокруг `_held_open` (снимок: `except Exception`);
- `tools/checkpoint_locks.py:375` — `except OSError` вокруг `sweep_index_locks`
  в `_sweep_index_locks_once` (снимок: `except Exception`);
- `tools/checkpoint_manager.py:1086` — `self._sweep_index_locks_once()` стоит **до** `try`
  в `ensure_checkpoint` (:1052), докстринг которого обещает «Never raises»;
- `tools/checkpoint_locks.py:342` — `from tools.checkpoint_notice import post_worker_notice`
  вынесен **над** `try` внутри `_notify` (:335); в снимке импорт был внутри `try`.

Доказательство (`probe_escape.py`, `probe_notice_guard.py`):
- `{'raised': 'RuntimeError: boom from probe', 'lock_still_present': True, 'notices': []}` —
  не-`OSError` из пробы держателя вылетает из `_sweep_index_locks_once()` и из
  `ensure_checkpoint`, минуя и его `try`, и запись об отказе;
- `{'notify_direct': "ImportError: cannot import name 'post_worker_notice'", 'ensure_checkpoint':
  "ImportError: …", 'last_failure': 'store'}` — если модуль уведомлений не отдаёт символ,
  `_notify` падает, `ensure_checkpoint` ловит это как стадию `store` и падает **снова** на
  повторном `_notify` в собственном обработчике.

Почему это не блокирует приёмку:
- Досягаемость в реальной эксплуатации не подтверждена. `probe_edges.py` прогнал пять
  правдоподобных состояний ФС (битая симлинк-ссылка `.lock`, каталог с именем `*.lock`,
  имя с пробелом и «ёлочками», FIFO, каталог `indexes/` без права чтения) — все пять
  `{'ok': True}`, ни одного исключения; битая ссылка и нечитаемый каталог корректно дают
  `scanned=0`, каталог-замок — `kept: not empty`, FIFO — `kept: younger than age gate`.
- Оба вызывающих места `ensure_checkpoint` (`agent/tool_executor.py:115` и `:1045`) лежат под
  `contextlib.suppress(Exception)` на строке `:1035`, то есть в рабочем пути агента исключение
  не доходит до турна. Других вызывающих во всём дереве нет (проверено grep'ом по
  `gateway/`, `hermes_cli/`, `agent/`, `tools/`, `tui_gateway/` — совпадают только эти две
  строки и определение метода).
- `ImportError` из `tools.checkpoint_notice` возможен только при частичной/битой установке,
  когда весь чекпойнт-модуль недоступен.

Минимальное исправление (одна строка к каждому месту): в `_notify` вернуть импорт внутрь
`try`; в `_holder` и `_sweep_index_locks_once` расширить до `except Exception` (как в снимке)
либо, если сужение намеренное, перенести вызов `self._sweep_index_locks_once()` внутрь `try`
в `ensure_checkpoint` — последнее даже чище: обещание докстринга перестаёт зависеть от того,
какие исключения умеет бросать проба.

### P3-2. Неиспользуемый импорт `index_lock_contention` в менеджере

Локатор: `tools/checkpoint_manager.py:68` — `from tools.checkpoint_locks import LockHygiene,
index_lock_contention`; второго использования в файле нет (символ живёт и вызывается только
в `tools/checkpoint_locks.py:440`). `ruff --select F401` это видит; в конфиге репозитория
`F401` не входит в `select`, поэтому CI не краснеет. Для сравнения: на базе в этих же двух
файлах 11 неиспользуемых импортов, на ветке 12 — новый ровно один, этот.
Исправление: убрать имя из импорта.

### Наблюдение (не дефект): отчёт исполнителя и R2 упоминали «два пре-существующих падения»

На моём окружении оба теста проходят и на базе, и на ветке (§3). Это не расхождение с кодом —
это расхождение с условиями прогона R2. Фиксирую, чтобы будущий приёмщик не искал регресс там,
где его нет.

## 7. Остаточные ограничения приёмки

1. **Исправление ещё не в работающем коде.** В общем дереве
   `/home/hermes/.hermes/hermes-agent/` `tools/checkpoint_locks.py` отсутствует, а в
   `tools/checkpoint_manager.py` ноль совпадений по `_sweep_index_locks_once|LockHygiene|
   release_dead_lock`. Merge `wt/t_61269209` в общую ветку и рестарт шлюзов — за
   оркестратором, после этого вердикта. До merge новый сбой в работе флота по-прежнему может
   оставить замок; он будет снят при первом запуске уже слитого кода, не раньше.
2. **Визуальный рендер уведомления в живом клиенте** (как выглядит комментарий на карточке в
   Telegram/веб-ленте у подписчика) — `manual_review`. Я подтвердил строку в `task_comments`
   и в event stream (`commented`), но не внешний вид в интерфейсе.
3. **Глубина живых проб соразмерна цене ошибки** (Р-растяжка 3.8): пять состояний ФС, реальный
   SIGKILL, реальный живой держатель, реальный флот — этого достаточно для решения о merge.
   Полный перебор экзотических ФС (NFS, hidepid-ядро с другим uid) не проводился и не нужен:
   в этих случаях проба возвращает `None` («не знаю»), а `_holder` трактует `None` как
   «не трогать» — консервативное поведение by design и покрыто тестом
   `test_a_live_holder_keeps_its_lock`.

## 8. Что проверено каким способом (отделение факта от суждения)

- **Инструментом/первоисточником:** всё в §1–§5 — мои прогоны, чтение кода, sha256, pytest,
  ruff, code_health, py_compile, JSON-артефакты проб, строки БД карточки и журналов флота.
- **Экспертное суждение (моё, в границах роли):** отнесение P3-1 и P3-2 к неблокирующим.
  Основание — недосягаемость на проверенных состояниях ФС плюс `contextlib.suppress` на обоих
  вызывающих местах плюс отсутствие `F401` в lint-конфиге. Если оркестратор считает контракт
  «never raises» жёстким требованием релиза, P3-1 повышается до `revision_required`
  ценой правки в одну строку — я это решение не принимаю за него.
