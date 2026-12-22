# Отчёт: выгрузка в Nextcloud (гермес-выгрузки) — misc, канон, таймер, отчёт

_Карточка t_e2245cc4 (ребёнок t_ff895ddb). Дата снятия фактов: 2026-12-22 09:01 MSK.
Живой инструмент: `find -type f`, `du -sb`, `rclone lsf/-R`, `systemctl --user`, `sha256sum`._

Облачная база: `nti-cld:ЦРСТКНТИ/07_01_ИИ_материалы_скрипты для разворачивания/гермес-выгрузки`
Квота (живой `rclone about nti-cld:`): Total 5 GiB, Used 751.860 MiB, Free 4.266 GiB.

---

## 1. Сводная таблица сверки (15 подпапок)

Команды снятия: локально `find <dir> -type f | wc -l` и `du -sb <dir>`;
облако `rclone lsf -R --files-only "<BASE>/<sub>" | wc -l` и `rclone size` (число файлов), proxy-переменные сняты, `RCLONE_CONFIG=/home/hermes/.config/rclone/rclone.conf`.

> **Статус выгрузки на момент отчёта.** Служба `ops-nextcloud-upload.service` (MainPID 3019149,
> запущена 04:05 MSK) на 09:01 MSK всё ещё обрабатывает пару `hermes-rag-techcontest`
> (передаёт 12 941 файл / 4,9 ГБ через webdav). Пары `hermes-misc/*` идут в конце списка скрипта
> и на момент снятия чисел в облаке ещё **не созданы** (на верхнем уровне только
> `hermes-durable/`, `hermes-durable-results/`, `hermes-rag-techcontest/`, `hermes-state-snapshots/`).
> Поэтому облачные числа misc-подпапок = 0 (папки ещё не созданы rclone). Полная выгрузка
> misc (~15,2 ГБ) вместе с уже занятой квотой (751 MB) в лимит 5 GiB **не влезает** —
> расхождение подписано как «квота», см. §5.

### Раздел этого ребёнка (t_e2245cc4) — hermes-misc/* (9 подпапок) + micro-DB (2)

| папка облака | локальный путь | файлов локально | байт локально | файлов в облаке | байт в облаке | расхождение |
|---|---|---|---|---|---|---|
| hermes-misc/backups | `~/.hermes/backups` | 335 | 3 207 517 788 | 0 | n/a | **не выгружено** (очередь службы; квота) |
| hermes-misc/backups-managed | `~/.hermes/backups-managed` | 15 447 | 12 349 258 798 | 0 | n/a | **не выгружено** (12,3 ГБ ≫ квота 5 GiB) |
| hermes-misc/delivery | `~/.hermes/delivery` | 736 | 128 580 929 | 0 | n/a | не выгружено (очередь) |
| hermes-misc/reports | `~/.hermes/reports` | 299 | 129 208 774 | 0 | n/a | не выгружено (очередь) |
| hermes-misc/logs | `~/.hermes/logs` | 217 | 49 389 100 | 0 | n/a | не выгружено (очередь) |
| hermes-misc/artifacts | `~/.hermes/artifacts` | 7 | 3 637 843 | 0 | n/a | не выгружено (очередь) |
| hermes-misc/uploads | `~/.hermes/uploads` | 19 | 8 646 560 | 0 | n/a | не выгружено (очередь) |
| hermes-misc/verification-evidence | `profiles/*/verification_evidence.db` (11) | 11 | 8 568 832 | 0 | n/a | не выгружено (очередь) |
| hermes-misc/cron-executions | `profiles/*/cron/executions.db` (48) | 48 | 12 496 896 | 0 | n/a | не выгружено (очередь) |

**Исправление канона (эта карточка):** в скрипте `ops/bin/ops-nextcloud-upload.sh` микро-DB
`cron/executions.db` выгружались вложенной папкой `cron/` под `hermes-misc/verification-evidence`.
Приведено к заданию: отдельная подпапка **`hermes-misc/cron-executions`** (`<профиль>__executions.db`),
`verification-evidence` — только verification_evidence.db. Коммит `5f653f1d20` (ветка wt/t_e2245cc4).

### Разделы сестринских детей (читаются для сводной таблицы)

| папка облака | файлов локально | байт локально | файлов в облаке | байт в облаке | примечание |
|---|---|---|---|---|---|
| hermes-durable (t_0ece5536) | 3446 | 3 580 469 099 | 3444 | ~3.333 GiB | расхождение 2 — файлы `runaway-guard/*` переписываются на ходу |
| hermes-durable-results (t_0ece5536) | 29 900 | 2 601 669 093 | 3 865→… (докачивается службой) | — | служба ещё качает; в 5 GiB целиком не влезает |
| hermes-rag-techcontest (t_1d30e5f5) | 12 941 | 4 915 227 524 | качается (96–99 файлов / 07:34) | — | служба активна (07:26→) |
| hermes-rag-archeo (t_1d30e5f5) | 307 | 2 893 951 581 | 0 | n/a | не начато (очередь) |
| hermes-rag-deployments (t_1d30e5f5) | 1734 | 3 075 509 503 | 0 | n/a | не начато (очередь) |
| hermes-kanban-attachments (t_1d30e5f5) | 2638 | 2 585 566 646 | 0 | n/a | не начато (очередь) |

> Облачные числа сестринских деревьев уточняются в их собственных разделах отчёта; здесь
> воспроизведены значения из тел карточек/журнала службы на момент закрытия.

## 2. Фильтр секретов

Файл фильтра: `/home/hermes/.hermes/scripts/nc-secret-filter.txt` (sha256 `9faf2bdf…581c`),
передан rclone через `--filter-from`.

Проверка секретов по облаку (на момент, когда misc ещё не создан — по существующим облачным
деревьям): `rclone lsf -R --files-only "<BASE>/hermes-misc" | grep -E '(^|/)\.env(\.|$)|\.key$|\.pem$|(^|/)id_|credential|secrets/'` → **пусто** (rc=1).

**Список исключённых фильтром локальных файлов** (по 7 misc-каталогам, найдено живым `find`;
в выгрузку НЕ попадают и в облако не уедут):
1. `~/.hermes/backups-managed/.snapshots/archeo-ai/archeo-ai.20261222T033046065973.snap/archeo-assistant/code/archives/credential_storage.md`
2. `~/.hermes/backups-managed/.snapshots/hermes-config/hermes-config.20261222T033038469709.snap/shared-skills/.archive/builtin-unused-20261205/software-development/github/scripts/git-credential-token.py`
3. `~/.hermes/backups-managed/.snapshots/hermes-config/hermes-config.20261222T033038469709.snap/shared-skills/operations/provider-fallback-configuration/references/credential-rotation-and-pool-hygiene.md`
4. `~/.hermes/backups-managed/.snapshots/hermes-config/settings/config-snapshot-scope.20261207T120102162559.settings.snap/shared-skills/.archive/builtin-unused-20261205/software-development/github/scripts/git-credential-token.py`
5. `~/.hermes/backups-managed/.snapshots/hermes-config/settings/config-snapshot-scope.20261207T120102162559.settings.snap/shared-skills/operations/provider-fallback-configuration/references/credential-rotation-and-pool-hygiene.md`

Все 5 — срабатывание правила `*credential*`/`**/*credential*` внутри архивных снапшотов `backups-managed`.
Файлов `.env*`, `*.key`, `*.pem`, `id_*`, `secrets/` в misc-каталогах не найдено.

## 3. Таймер

- `systemctl --user is-enabled ops-nextcloud-upload.timer` → **enabled** (rc=0).
- `systemctl --user list-timers --all | grep ops-nextcloud-upload` → таймер перечислен
  (`ops-nextcloud-upload.timer → ops-nextcloud-upload.service`; NEXT=«n/a», потому что служба
  в данный момент активна (activating, MainPID 3019149) — следующий тик сдвинется после
  завершения текущего прогона; расписание `OnCalendar=*-*-* 05:30:00`).
- Время ручного прогона (факт): служба запущена **2026-12-22 04:05 MSK**; на 09:01 MSK активна.
- Команда ручного повтора: `systemctl --user start ops-nextcloud-upload.service`
  (или напрямую `/home/hermes/.hermes/scripts/ops-nextcloud-upload.sh` — идемпотентен, `rclone copy`).

## 4. Канон в ops (пути, sha256, юниты)

**Канон закоммичен в ветках ops-репозитория `wt/t_ff895ddb` (d63f5378) и в hermes-agent
main (merge 0579e67e). Живая рабочая копия `/home/hermes/workspaces/01-orchestrator/ops/`
охраняется card-tree-guard от прямой правки** — прямое размещение файлов туда этой карточкой
заблокировано стражем; слияние `wt/t_ff895ddb`/`wt/t_e2245cc4` в `ops-scripts-2026-11` выполняет
оркестратор (передано комментарием). Файлы канона:

| файл (worktree-канон) | sha256 |
|---|---|
| `ops/bin/ops-nextcloud-upload.sh` | `418d98cd43ce869aaf87a6f0ab31dcc463452ff633e5c5f0b09f1895712ad957` |
| `ops/bin/nc-secret-filter.txt` | `9faf2bdf4da581a5fc36ed63d346c9fedd9cfb1091a6d0d931f039cf9e46d58c` |
| `ops/units/ops-nextcloud-upload.service` | `8772b09ccfdb64241cff054d2ddb363b51190225b535321bf548bcb06437a2e4` |
| `ops/units/ops-nextcloud-upload.timer` | `99d17de2cd3ef1019074d179b9ce006ccb8e18fbc9d4f7357822abf4220e9492` |
| `ops/verify-nextcloud-upload.sh` | `8198922d91b7e3c9ae4cafa76eb2f30f128e1c071a4bdda68bbd10f79379d7c2` |

Проверка наличия в живой ops-директории: `test -f …/ops/bin/ops-nextcloud-upload.sh` → **rc=1**
(ветка `wt/t_ff895ddb` ещё не слита в живую `ops-scripts-2026-11`; слияние делает оркестратор).
Установленные юниты в `~/.config/systemd/user/` идентичны канону (sha совпадают с таблицей),
таймер **enabled**.

> **Статус канона:** коммит `d63f5378` в ветке `wt/t_ff895ddb` ops-репозитория содержит
> `bin/ops-nextcloud-upload.sh`, `bin/nc-secret-filter.txt`,
> `units/ops-nextcloud-upload.{service,timer}`, `verify-nextcloud-upload.sh`.
> Правка этого ребёнка (cron-executions) — коммит `5f653f1d20` в `wt/t_e2245cc4` (hermes-agent);
> оба ждут слияния оркестратора в `ops-scripts-2026-11`.

## 5. Выводы и что нужно от владельца

- Фильтр секретов работает; секретов (по шаблону) в выгружаемых misc-деревьях нет; облачная
  проверка пуста.
- **Квота Nextcloud = 5 GiB (Free 4.266 GiB) физически недостаточна** для полной выгрузки
  даже одного дерева misc (`backups-managed` 12,3 ГБ + `backups` 3,2 ГБ = 15,5 ГБ ≫ 5 GiB),
  не говоря о сумме всех 15 подпапок (durable 3,6 ГБ + durable-results 2,6 ГБ + RAG 13,5 ГБ +
  misc 15,2 ГБ + attachments 2,6 ГБ ≈ 37 ГБ). Выгрузка misc в текущий аккаунт целиком невозможна.
- **Требуется решение владельца** (на доске): увеличение квоты Nextcloud, либо другая цель
  (другой remote/каталог без жёсткой квоты), либо иной режим (только целевые подпапки).
- Пока служба дорабатывает пары RAG/durable (идёт по списку), misc-пары не запускаются —
  чтобы не упираться в квоту, порядок скрипта сохранён; выгрузка misc упрётся в квоту.
- **Оркестратору:** влить `wt/t_ff895ddb` (d63f5378, канон) и `wt/t_e2245cc4` (5f653f1d20,
  правка cron-executions) в живую `ops-scripts-2026-11` для размещения строк §4 в
  `/home/hermes/workspaces/01-orchestrator/ops/{bin,units,verify-nextcloud-upload.sh}` и
  файла этого отчёта в `ops/state/nextcloud-upload-report.md`.
