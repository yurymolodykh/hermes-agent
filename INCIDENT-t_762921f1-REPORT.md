# t_762921f1 — инцидент памяти v6: отчёт

Срез данных: **2026-12-28, 16:30 MSK** (все числа сняты инструментом в этот прогон; живые проверки — на прод-БД в `mode=ro` и на копиях `sqlite3.backup`).

## 1. Что случилось (факт)

- Прод-БД `/home/hermes/.hermes/profiles/01-orchestrator/upgreat-memory/memory.db` — схема **v6**:
  `PRAGMA user_version=6`, `integrity_check=ok`, `journal_mode=wal`, `memory_items=632`,
  `last_recalled_at NOT NULL=436`, `audit_log=7974`, `audit_rollup=0` (вывод: `artifact/proofs/acceptance-protocol.txt` §§1–2;
  на 12:10 факт был тот же, но v6 жил ещё в WAL при main-файле v5 — свидетельство ревьюера `t_d356d839`, Д-1).
- Все **40** копий `store.py` (канон + 39 профильных) до публикации были `_SCHEMA_VERSION = 5`
  (`sha256 979365b40b4b…`) → любой новый процесс падал `RuntimeError: unsupported memory schema 6`.
- **Прод-БД на запись этой карточкой не открывалась** (только `mode=ro` и копии через `sqlite3.backup`).

## 2. Форензика: исполнитель миграции — установлен

**Виновник: E6-воркер карточки `t_f3cf5c99`, скрипт `/home/hermes/.hermes/kanban/workspaces/t_e6_memory/scripts/cos_probe.py`.**

Метод доказательства (целое, а не совпадение минут):
1. `cos_probe.py` создан 11:02:29 (`stat`), `sha256 204291f6aed3d253…`; в `sys.path` кладёт `WS/"plugin"`,
   где `store.py` — **v6** (`_SCHEMA_VERSION = 6`, `sha d8ef649fb8ac…`, mtime 10:35:42), и вызывает
   `UpGreatMemoryProvider(...).initialize(..., hermes_home=Path('/home/hermes/.hermes/profiles/01-orchestrator'))`
   — т.е. открывает **боевую** `profiles/01-orchestrator/upgreat-memory/memory.db`, не копию
   (`grep -n 'initialize|hermes_home|WS / \"plugin\"' scripts/cos_probe.py` → строки 8, 21).
2. В `state.db` профиля `03-software-engineer` (сессия `local-34518626ab9b940454`…, `messages`) зафиксировано:
   11:02:22 `write_file` cos_probe.py; 11:02:32 `terminal: cd /home/hermes/.hermes/kanban/workspaces/t_e6_memory; PYTHONDONTWRITEBYTECODE=1 python3 scripts/cos_probe.py`.
   Это в окне миграции 10:45:19 (последний recalled) – 11:15:26 (WAL mtime исходного снимка).
3. Механизм воспроизведён на копии raw-снимка (`repro_migration.py`): прогон v6-кода E6 против
   копии «main uv=5 + WAL» даёт ровно наблюдаемое состояние — `uv=6`, колонка `last_recalled_at`
   заполнена 436, таблица `audit_rollup`, `integrity_check=ok`.

Оговорка (граница доказательства): связка «скрипт → запись в state.db → окно → совпадающий эффект на копии»
принадлежит доказыванию инцидента; прямого журнала самого открытия прод-БД (SQLite не логирует DDL)
нет. Поэтому формулировка: **исполнитель установлен по совокупности доказательств, прямого следа DDL нет.**

## 3. Решение владельца (зафиксировано в комментарии 01-orchestrator, 13:48)

Выбран **вариант (A) — публикация совместимого v6-кода**, не откат к v5:
«публикуй и доводи до нормального работоспособного состояния карточками».
Ограничения владельца: сверить кандидата на копии с учётом WAL; сохранить восстановимый снимок;
проверить права публикации; не считать частичную синхронизацию завершением; активация шлюза —
отдельная карточка `t_92dd7d04` (reload не дублировать).

## 4. Что сделано

### 4.1 Снимок до изменений (восстановимый)
`/home/hermes/.hermes/durable/rgz/memory-upgrade/incident-t_762921f1/`
- `snapshot-20261228/` — raw main+WAL+SHM (как было в 11:15), `sqlite3.backup` (uv=6, integrity ok),
  `plugin-canon-v5/` (40 копий v5), `MANIFEST.json` со sha256 (проверено: файлы совпадают с MANIFEST).
- `pre-publish-20261228-154908/` — канон и прод-БД перед публикацией (`SHA256SUMS`: store 979365b4…,
  prod memory.db 36ec0c16…).

### 4.2 Кандидат v6 (объединение слоёв E4+E5+E6+E7)
`candidate/upgreat-memory/` в worktree карточки, 4 файла:
- `store.py` ← E7 `77b00311fd1d…` (v6 + E5 WAL + forget)
- `provider.py` ← E6 `6e451eab437d…`, `retrieval.py` ← E6 `d69d3dcd2ed1…`
- `memory_operator.py` ← E7 `0f5358c85c29…` + влит E4-патч `semantic_status()` (блок 36–89, парсер, ветка payload)
- `plugin.yaml` версия `0.2.7`; `RELEASE-MANIFEST.json` — 17 файлов, sha256+size пересчитаны и сверены (verify OK).

### 4.3 Проверка кандидата на копиях прод-БД (с учётом WAL)
`verify_candidate.py` — все прогоны rc=0, `FAILS: none` (`artifact/proofs/verify_candidate_out.txt`):
- A: `sqlite3.backup` копия прода → `list-review` rc=0, `wal-truncate` rc=0, dedup rc=0;
- B: копия «main+WAL» через `shutil.copy` → `list-review` rc=0, dedup rc=0;
- C: запись/чтение v6-store на копии → `items 632→633`, `audit_log 7974→7975`,
  `last_recalled_at` обновлён (`recalled`-события пишутся).

### 4.4 Публикация
`publish_v6.py` (этап 1 — канон) → `sync_upgreat_memory_plugin.py apply` (этап 2 — 39 профильных копий).
Итог: `check: 39 copies; CONVERGED - no changes needed` (rc=0), `_SCHEMA_VERSION=6: 40 copies`,
`all_equal_user_version=True`.

## 5. Критерии приёмки — фактические выводы

Протокол: `artifact/proofs/acceptance-protocol.txt` (сборка `acceptance_protocol.py`, все команды rc=0).

| Критерий | Факт |
|---|---|
| `PRAGMA user_version` прод-БД == `_SCHEMA_VERSION` всех 40 копий | `user_version=6`; `_SCHEMA_VERSION=6: 40 copies`; `all_equal_user_version=True` |
| `upgreat_memory_dedup.py --db <прод>` rc=0 | rc=0, `dry-run`, `total_records=555`, `merged_groups=0` |
| Новый процесс памяти на проде открывается | `memory_operator.py --db <прод> list-review` rc=0 (`[]`) |
| recalled пишутся | verify_candidate C: `last_recalled_at` обновлён, события `recalled` в audit_log |
| integrity | `integrity_check=ok`, `memory_items=632` (прод не деградировал) |

## 6. Метод доказательства целостности прода в WAL-режиме

**Не mtime main-файла.** Использованы: (1) `PRAGMA user_version` + `PRAGMA integrity_check` +
`PRAGMA journal_mode` на прод-БД `mode=ro`; (2) sha256 пары `memory.db`+`memory.db-wal` снимка
(`snapshot-20261228/MANIFEST.json`: raw/memory.db `3dd44c75…`, raw/memory.db-wal `c1d9a494…`);
(3) восстановимый `sqlite3.backup` с зафиксированным `uv=6`, `integrity=ok`, items=632.
На 16:13 v6 уже не в WAL: `memory.db-wal` = 0 байт (checkpoint выполнен), `memory.db` 5 558 272 Б.

## 7. Защита ночного дедупа

- Ночной контур `memory-gardener-nightly` (`memory_nightly_merged.sh`, 03:40) включает шаг
  `upgreat_memory_dedup_cron.py` → `upgreat_memory_dedup.py` — после публикации v6 он открывает
  прод-БД успешно (проверено: dedup на прод-БД rc=0, §5).
- Отдельный крон `upgreat-memory-dedup-nightly` (`12 1 * * *`) — `enabled: False` (в `cron/jobs.json`),
  т.е. сегодня не запускался; риск падения снят и для него фактом публикации v6.

## 8. Границы и что вне этой карточки

- **Активация шлюза** (перезагрузка, чтобы новый процесс подхватил v6) — карточка `t_92dd7d04`
  (02-hermes-platform), reload здесь не выполнялся. Факт на 16:28: гейтвей pid 3581971 стартовал
  14:12 (до публикации) и держит соединение, открытое при каноне v5; исправно ли он пишет recalled —
  проверка его зоны, не этой карточки. В логе гейтвея `unsupported memory schema` — 0 вхождений.
- Редакция 5 плана памяти (премисы E1/E3) — заводит оркестратор по вердикту `t_d356d839`.
- Артефакты и отчёт закоммичены в ветку `wt/t_762921f1` (коммит `5b69fcb83819`, 48 файлов)
  и влиты в `main` слоем эксплуатации через `ops-card-merge.py --task t_762921f1`
  (результат: `main @ e8c975709fe7`, публикация подтверждена чтением `ls-remote` обратно,
  расписка `ops/state/card-publish/t_762921f1.json`).

## 9. Пропущено / риск

- пропущено: независимая приёмка кандидата (`t_968b9cc8`, дочерняя к `t_92dd7d04`) в этом прогоне не запускалась;
  риск: вердикт по кандидату и по активации шлюза приходит отдельной карточкой, эта карточка его не заменяет.
