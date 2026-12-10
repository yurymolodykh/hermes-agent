# Инвентарь: удержание копий, копий баз, служебных журналов

Карточка `t_a272908c`. Дата снятия: 2026-12-10 MSK.

Правила владельца (одноразовая уборка) из постановки:
- локальные/резервные копии: **все, кроме последней** (по каждому проекту);
- копии баз (`state-db-pre-maint-*`, класс `db-maintenance`): **2 последних поколения** на профиль;
- облачные копии (570 МБ): **только после подтверждения в карточке** — подтверждения нет → НЕ трогаем.

Целевые показатели после уборки: копии ≤ 2 ГБ, журналы ≤ 10 МБ на файл.

---

## Класс 1 — Локальные копии (инкрементальные снимки `.snapshots/`)

Корень: `/home/hermes/.hermes/backups-managed/.snapshots/`. Чей корень ведётся заданием
`ops-job@snapshot-incr` (bin/ops-snapshot-incr.py), конфиг `ops/snapshot-incr-projects.yaml`.

| Проект | Снимков | Занято (du, реальные блоки) | Последний (KEEP) | Правило удержания | Исполнитель правила | Команда проверки |
|---|---|---|---|---|---|---|
| hermes-config | 6 | 171.6 МБ | hermes-config.20261210T033015616838.snap | keep-N=7 (tree_snapshots) | ops-job@snapshot-incr.timer | `ls /home/hermes/.hermes/backups-managed/.snapshots/hermes-config/*.snap` |
| vleo-economics | 6 | 4028.1 МБ | vleo-economics.20261210T033018024518.snap | keep-N=7 | ops-job@snapshot-incr.timer | `ls /home/hermes/.hermes/backups-managed/.snapshots/vleo-economics/*.snap` |
| archeo-ai | 5 | 97.8 МБ | archeo-ai.20261210T033022713597.snap | keep-N=7 | ops-job@snapshot-incr.timer | `ls .../archeo-ai/*.snap` |
| early-medieval-town | 5 | 5.6 МБ | early-medieval-town.20261210T033023218033.snap | keep-N=7 | ops-job@snapshot-incr.timer | `ls .../early-medieval-town/*.snap` |
| orchestrator-workspace | 5 | 9.3 МБ | orchestrator-workspace.20261210T033023378146.snap | keep-N=7 | ops-job@snapshot-incr.timer | `ls .../orchestrator-workspace/*.snap` |
| systemd-user-units | 6 | 3.1 МБ | systemd-user-units.20261210T033026598015.snap | keep-N=7 | ops-job@snapshot-incr.timer | `ls .../systemd-user-units/*.snap` |

Итого класс 1: **4315.5 МБ реальных блоков** (35 снимков).

Одноразовая уборка (все, кроме последнего на проект):
- видимый (apparent) объём кандидатов на удаление: ~6201.8 МБ
- реально освобождаемые байты (уникальные блоки вне последнего): см. замер `du` до/после.

Возможность: применяется keep-N=7 → накопление сверх 1 не обязан расти до 7, но каждый проект уже у 5–6;
<<проверка повторяемости>> — число снимков на проект не должно расти от прогона к прогону.

---

## Класс 2 — Копии баз (`backups-managed/state-db-pre-maint-*`, `db-snapshots`)

Корень: `/home/hermes/.hermes/backups-managed/`. Класс в реестре `backups-managed/registry.json`.

Реестр: 76 записей, статус `active` — **76/76**, освобождено 0 (подтверждает проблему: исполнитель удержания не работал).

### 2a. `state-db-pre-maint-*` (класс db-maintenance) — 20 записей реестра, 13 каталогов на диске

| Профиль | Каталог | Размер | mtime | Решение уборки |
|---|---|---|---|---|
| root | state-db-pre-maint-root-20261209 | 8.5 МБ | 12-09 | KEEP (последний; ≤2 все) |
| 01-orchestrator | state-db-pre-maint-01-orchestrator-20261209 | 304.6 МБ | 12-09 | KEEP |
| 02-hermes-platform | state-db-pre-maint-02-hermes-platform-20261209 | 307.3 МБ | 12-09 | KEEP |
| 03-software-engineer | ...-03-software-engineer-20261209 | 155.2 МБ | 12-09 | KEEP |
| 04-web-researcher | ...-04-web-researcher-20261207 | 21.0 МБ | 12-07 | KEEP |
| 05-rag-knowledge-engineer | ...-05-rag-...-20261208 | 41.7 МБ | 12-08 | KEEP |
| 06-contest-methodologist | ...-06-...-20261210 | 4.3 МБ | 12-10 | KEEP |
| 07-document-producer | ...-07-...-20261209 | 9.6 МБ | 12-09 | KEEP |
| 08-visual-media-designer | ...-08-...-20261207 | 10.1 МБ | 12-07 | KEEP |
| 09-independent-reviewer | ...-09-...-20261209 | 120.4 МБ | 12-09 | KEEP |
| 10-skill-librarian | ...-10-...-20261209 | 39.9 МБ | 12-09 | KEEP |
| 11-fast-answers | ...-11-...-20261210 | 1.2 МБ | 12-10 | KEEP |
| 15-sre-qa | ...-15-sre-qa-20261209 | 72.7 МБ | 12-09 | KEEP |

Вывод по 2a: **на каждый профиль уже ровно 1 каталог** → по правилу «2 последних поколения» удалять НЕЧЕГО.
7 записей реестра `db-maintenance` имеют `exists=False` (каталога нет) — расхождение реестр↔диск (мёртвые ссылки),
снимаются при reconcile (запись без каталога — снять строку). Итог: освобождение по классу 2 = 0 на дату снятия.

Правило удержания (db-policy.yaml): `snapshots_keep: 3` (db-snapshots), `max_per_profile: 2` (pre-maint, keep-2-per-profile).
Исполнитель: `bin/ops-db.py` (VACUUM/снапшот) + уборка `purge_expired.py` (ночное окно 04:40 `hermes-checkpoints-prune.timer`).
Команда проверки: `python3 bin/ops-db.py --check` / `ls /home/hermes/.hermes/backups-managed/state-db-pre-maint-*`.

### 2b. `ops/state/db-snapshots` — 143 КБ. Правило `snapshots_keep: 3`. Исполнитель `ops-db.py`.

---

## Класс 3 — Служебные журналы

### 3a. `ops/logs/` (журналы собственного контура эксплуатации) — 136.6 МБ, 255 файлов

| Файл | Размер | mtime | Норма | Превышение |
|---|---|---|---|---|
| kanban-watch.jsonl | 36.68 МБ | 12-10 | ≤10 МБ | **превышает** |
| health.jsonl | 22.29 МБ | 12-10 | ≤10 МБ | **превышает** |
| gitpush.jsonl | 16.64 МБ | 12-10 | ≤10 МБ | **превышает** |
| gateway-watch.jsonl | 14.62 МБ | 12-10 | ≤10 МБ | **превышает** |
| tailscale.jsonl | 5.00 МБ | 12-10 | ≤10 МБ | ок |
| (остальные) | ≤ 4 МБ | — | ≤10 МБ | ок |

Исполнитель удержания журналов ops: **битый/отсутствует** (один из корней накопления).
Правило (из постановки): ротация 5 МБ + gzip; системный журнал 200 МБ (SystemMaxUse).

### 3b. `/home/hermes/.hermes/logs` — 101.8 МБ. Исполнитель: `ops-logrotate.py` (ops-job@logrotate).

---

## Сводка занятого (до уборки)

| Класс | Занято реальных блоков |
|---|---|
| 1. Локальные копии `.snapshots` | 4315.5 МБ |
| 2. Копии баз (pre-maint) | 1096.6 МБ |
| 3. Журналы `ops/logs` | 136.6 МБ |
| 3b. Журналы `.hermes/logs` | 101.8 МБ |

## Решения/ограничения
- Облачные копии (570 МБ): **не удаляем** — подтверждение в карточке отсутствует (out of scope).
- Расхождение реестра (7 мёртвых `db-maintenance` записей): снять строки без каталога (правка описания, не данных).
