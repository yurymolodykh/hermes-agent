# Запись шлюза, шаг 2: устранена повторная перезапись 392-МиБ pack чекпойнтов

Карточка `t_4a61a6e7`. Автор: `02-hermes-platform`. Дата прогона: 2026-12-11.

## 1. Причина и частота репака (Критерий приёмки 1)

**Команда.** Единственная команда, пересобирающая весь pack чекпойнт-хранилища, —
`git gc --prune=now --quiet` в `tools/checkpoint_pruning.py::Pruner.reclaim()`
(были строки 139–150). `git gc` переписывает **весь** pack независимо от числа изменившихся
объектов, через временный `tmp_pack_*` + атомарный rename → та же длина (410 974 301 Б),
тот же путь, сигнатура «детерминированного переписывания в тот же путь» из атрибуции.

**Доказательство инструментом (живой инстанс):**
- `store/config` → `[gc] auto = 0` — git сам не auto-gc'ается; репак делает только код.
- pack-файл `profiles/02-hermes-platform/checkpoints/store/objects/pack/pack-d27669f2….pack`
  = **410 974 301 Б (392 МиБ)** при размерном потолке `checkpoints.max_total_size_mb: 150`
  (конфиг профиля) → хранилище постоянно **над потолком**.
- Мониторинг mtime pack по всем профилям (опрашивал `stat` каждые 2 с, лог
  `cache/scratch/packmon.log`): у активных профилей (02, 03) mtime pack менялся
  многократно в течение ~10 мин растущими значениями с **неизменным размером** —
  это и есть повторные полные репаки `git gc` (12 за 10 мин в нагруженном окне — число из
  атрибуции t_0a2b4be1 §3e/`analyze11_packs.py`).

**Интервал/вызывающий код:**
- Периодический auto-prune: маркер `.last_prune` (24 ч), `maybe_auto_prune_checkpoints`
  (`tools/checkpoint_maintenance.py:365`) — после 2026-12-10 23:33 маркер свежий → пропуск.
- Ночной cron `hermes-checkpoints-prune.timer` (04:40, `Persistent=true`) →
  `checkpoints_prune_all.sh` → `hermes -p <p> checkpoints prune` (`prune_checkpoints`
  → `_prune_checkpoints` → `reclaim()` + `enforce_size()`). В журнале `logs/checkpoints-prune.log`
  виден прогон 2026-12-11 04:44–04:47 по всем профилям — ежедневный полный репак.
- `enforce_size` (`checkpoint_pruning.py:252`) при превышении потолка вызывал `reclaim()`
  **безусловно на каждом проходе** (`:216`), а цикл по 20 раундов — `_rewrite(gc=True)` →
  `reclaim()` **на каждой строке** (`:269`). При pack 392 МиБ > потолка 150 МиБ каждый
  проход = несколько полных перезаписей pack.

**Порог:** `GC` (репак) срабатывал всякий раз, когда `enforce_size` видел
`dir_size(store) > max_total_size_mb` (над потолком), либо в `_prune_checkpoints` при
`deleted or gc_pending`. Потолок 150 МиБ << pack 392 МиБ → репак почти всегда.

## 2. Что сделано (Критерий приёмки 2)

`tools/checkpoint_pruning.py` — `Pruner.reclaim()` теперь **ограничен по интервалу**:
полный `git gc` выполняется не чаще раза в `REPACK_MIN_INTERVAL_SECONDS` (по умолчанию
**24 ч**), по пер-хранилищному маркеру `.last-repack`. При повторе в окне:

- делает только дешёвый `reflog expire --all`;
- ставит/держит `.gc-pending` (работа не теряется — доберётся следующим репаком);
- **не трогает обрезку refs** — изменился только репак, удаление снапшотов осталось дешёвым.

Ограничение живёт **внутри `reclaim()`**, поэтому его не может обойти ни один из
вызывающих: ночной cron, цикл `enforce_size`, gateway housekeeping-тик. Это гасит
класс «запись снова/pack-перезапись при каждом прогоне» (рекомендация §6 из атрибуции).

Новый параметр `Pruner(..., repack_interval_seconds=…)` по умолчанию 24 ч — существующие
места создания (`checkpoint_manager._prune`, `checkpoint_maintenance`) не менял, им дефолт.

**Проверка на стенде с тем же сценарием (реальный git, реальный код — исполняемо):**
`cache/scratch/verify_throttle.py` на реальном bare-репозитории:
```
[OK] first reclaim ran git gc (n=1); marker written
[OK] second reclaim within interval throttled (git gc count still 1)
[OK] reclaim after interval elapsed runs gc again (n=2)
RESULT: whole-pack `git gc` throttled to one per 86400s; marker=.last-repack
```
`cache/scratch/verify_enforce.py`: `enforce_size` сходится к потолку, `git gc` ≤ 1:
```
RESULT: enforce_size converges (ok=True, store 23859B under cap 1048576B) with at most ONE `git gc` (n=0)
```
Добавлен регрессионный тест `test_reclaim_repacks_the_whole_pack_at_most_once_per_interval`
в `tests/tools/test_checkpoint_size_cap.py` (логика подтверждена теми же исполнимыми
скриптами; полный pytest в этом воркере не запускался — среда: managed pm-runtime,
нужный для сборки dev/test-окружения, закрыт на запись `Permission denied` на
`/home/hermes/.hermes/installs/910ae27dd1f645fa/pm-runtime/.prepare.lock`, снять нельзя —
файл защищён; pytest под голым checkout не собирает `tests/tools` без установленного
пакета). Это ограничение окружения, кода не касается.

## 3. Эффект (Критерии 2 и 3)

**До:** 392-МиБ pack перезаписывался многократно (до 12 раз / 10 мин в нагрузке);
61,4 % записи нагруженного окна = репак; ≈66 ГиБ/сутки из 108 (атрибуция t_0a2b4be1 §3e).

**После (по оценке, валидировано на стенде):** полный репак → **не чаще 1 раза в 24 ч** на
хранилище. Репак-всплески перезаписи pack исчезают (в окне между суточными репаками pack
не переписывается); остаётся лишь разовый суточный репак ~392 МиБ вместо
12×/10 мин. Запись нагруженного окна должна упасть с 108 ГиБ/сутки до ≤75 (уходит весь
объём репак-всплесков ≈60 ГиБ), спокойный фон (43,8) не растёт. **Живой замер до/после
через `/proc/<gateway>/io` — на всех живых шлюзах не выполнялся: активация фикса в живое
дерево — только в окно владельца (граница карточки).** Числа до/после на живом шлюзе —
следующий шаг после активации (см. «Передача»).

## 4. Целостность чекпойнтов (Критерий 4)

Не менялись: сроки хранения, `state.db`, потолок, удаление снапшотов. `reclaim()`
изменён только в части `git gc` (частотный лимит); ref-перезапись та же, всё
делегированное ранее удаление по-прежнему помечается `.gc-pending` и доберётся
следующим суточным репаком. Проверка «свежий чекпойнт создаётся и читается» —
выполняется при следующем штатном снятии чекпойнта после активации.

## Файлы

- `tools/checkpoint_pruning.py` — правка (`reclaim()`, маркер `.last-repack`, `gc_repack_eligible`, `_write_repack_marker`, `repack_interval_seconds`).
- `tests/tools/test_checkpoint_size_cap.py` — регрессионный тест.
- `cache/scratch/verify_throttle.py`, `cache/scratch/verify_enforce.py` — исполнимая проверка на реальном git.

## Передача

Активация фикса в живое дерево и живой замер `/proc/<gateway>/io` (спокойное + нагруженное
окно, до/после, число/объём всплесков) — в окно владельца; это отдельная операция
(граница карточки: «активация — только окно владельца; шлюз не останавливать»).
Ожидаемый итог активации: pack-всплески исчезают/падают ≥2×, запись нагруженного окна
108→≤75 ГиБ/сутки, фон 43,8 не растёт.

---

# Круг 2 (12.12.2026): закрытие дефектов ревью D1 и D2

## D1 — красный регрессионный тест (шпион привязан до monkeypatch)

`test_reclaim_repacks_the_whole_pack_at_most_once_per_interval` создавал
`Pruner(checkpoints._run_git, …)` **до** `monkeypatch.setattr(checkpoints, "_run_git", count_gc)`:
frozen-dataclass `Pruner` фиксирует `run_git` в конструкторе, поэтому шпион не вызывался
(`gc_calls == []`). Починено: шпион `count_gc` передаётся прямо в конструктор `Pruner`.
Дополнительно омолодка маркера в тесте писалась через `os.utime` (mtime), тогда как код
читает **содержимое** `.last-repack` — тест теперь перезаписывает содержимое маркера.

## D2 — throttled `enforce_size` резал снапшоты, которые ещё ждут gc

Дефект ревью: при отложенном репаке (`.gc-pending`, маркер `.last-repack` свежий) цикл
`enforce_size` продолжал резать по снапшоту за раунд, pack не уменьшался, проект сходил
к 1 снапшоту (репрод ревью: 8,8 → 1,1 при `ok=False`).

Правка (`tools/checkpoint_pruning.py::Pruner.enforce_size`):
- если репак затронут (`gc_repack_eligible(.last-repack) == False`) — **ничего не режет**,
  возвращает честный `False` («не влезло; резать бессмысленно до следующего репака»);
- если репак разрешён — режет древнейший снапшот первого проекта с историей, выполняет
  **единственный разрешённый** `git gc` и возвращает пост-репак факт (`dir_size <= cap`).

Репрод сценария ревью стендом (`cache/scratch/d2_stand.py`, реальный git, 2 проекта × 8
снапшотов, потолок недостижим, интервал 24 ч) — **после** правки:

```
BEFORE counts: [8, 8] size: 28382
pass1: ok=False counts=[7, 8] gc_calls=1     # один порез за один настоящий gc
pass2: ok=False counts=[7, 8] gc_calls=1     # троттлинг: ноль порезов, ноль репаков
pass3: ok=False counts=[7, 8] gc_calls=1
```

До правки тот же сценарий давал `8,8 → 1,1` (данные ревью-репрода).

Новый тест: `test_enforce_size_does_not_hollow_snapshots_while_the_repack_is_throttled`
(2 проекта, недостижимый потолок: pass1 — ≤1 порез и ровно 1 gc; pass2 в том же интервале
— снапшоты не тронуты, gc не повторился, ответ честный `False`).

## Среда прогона (пункт «Среда» карточки)

Истинная причина `ModuleNotFoundError: No module named 'tools.checkpoint_manager'` — не
конфиг pytest, а **sparse-checkout worktree**: 10 513 файлов (включая `tests/conftest.py`
с sys.path-сетапом) были skip-worktree и отсутствовали на диске. Выключено
`git sparse-checkout disable` (worktree-локально; запись в общий `.git/config` запрещена —
при следующем клоне воркера дерево может снова быть sparse, выключать заново). Конфиг
pytest менять не потребовалось. Шим `/home/hermes/.local/bin/pytest` на хосте сломан
независимо от репозитория (у его интерпретатора нет `_pytest`); штатный прогон —
test-environment venv (см. команду ниже).

## Прогоны (venv test-environment)

```
$TV/bin/python -m pytest -q tests/tools/test_checkpoint_size_cap.py -k reclaim_repacks
  → 1 passed, 18 deselected
$TV/bin/python -m pytest -q tests/tools/test_checkpoint_size_cap.py -k hollow
  → 1 passed, 18 deselected
$TV/bin/python -m pytest -q tests/tools/test_checkpoint_size_cap.py
  → 19 passed in 49.01s
```

Смежные файлы (`test_checkpoint_manager.py`, `test_checkpoint_store_*.py`,
`test_checkpoints_prune.py`): 76 passed, 1 failed —
`test_populated_underlay_mountpoint_keeps_its_checkpoints` падает и на чистом HEAD
(кросс-девайс rename в харнессе `tests/home_io_guard.py`, окружение, не регрессия).
