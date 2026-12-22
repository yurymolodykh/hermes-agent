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
| hermes-rag-techcontest (t_1d30e5f5) | 12 938 | 4 915 227 408 | 667 | 4 496 375 525 | идёт выгрузка (09:12 MSK), см. раздел ниже |
| hermes-rag-archeo (t_1d30e5f5) | 302 | 2 893 950 770 | 0 | 0 | не начато (directory not found) |
| hermes-rag-deployments (t_1d30e5f5) | 1 734 | 3 075 509 503 | 0 | 0 | не начато (directory not found) |
| hermes-kanban-attachments (t_1d30e5f5) | 2 638 | 2 585 566 646 | 0 | 0 | не начато (directory not found) |

> Облачные числа сестринских деревьев уточняются в их собственных разделах отчёта; здесь
> воспроизведены значения из тел карточек/журнала службы на момент закрытия.

## RAG-корпуса и вложения — сверка на 2026-12-22 09:12 MSK

На момент снятия сверки служба `ops-nextcloud-upload.service` (MainPID 3019149, rclone pid 3185421)
всё ещё выгружает первую пару — `hermes-rag-techcontest`; три остальные пары ещё не начаты
(`rclone lsf` → `directory not found`). Числа локальной стороны сняты `du -sb`/`find -type f`,
облачной — `rclone ls` (файлы/байты) и `rclone size`/`lsf -R --files-only` (количество).

| папка (локально ← облако) | файлов локально | байт локально | файлов в облаке | байт в облаке | расхождение |
|---|---:|---:|---:|---:|---|
| `hermes-rag-techcontest` ← `~/.hermes/skills/_techcontest_shared/knowledge_base` | 12 938 | 4 915 227 408 | 667 | 4 496 375 525 | идёт выгрузка (не завершена); разница 418 851 883 Б — 2 transient `cache/warm-*.json`, исчезнувших при копировании (ERROR lstat no such file в журнале), плюс ещё не переданные файлы; часть `extracted/` (12 191 мелкий файл) передаётся 4 потоками |
| `hermes-rag-archeo` ← `~/.hermes/skills/_archeo_shared/knowledge_base` | 302 | 2 893 950 770 | 0 | 0 | не начата: `directory not found`; в дереве крупные архивы (chunked webdav upload, ожидается длинный проход) |
| `hermes-rag-deployments` ← `~/.hermes/rag-deployments` | 1 734 | 3 075 509 503 | 0 | 0 | не начата: `directory not found` |
| `hermes-kanban-attachments` ← `~/.hermes/kanban/attachments` | 2 638 | 2 585 566 646 | 0 | 0 | не начата: `directory not found` |
| **ИТОГО 4 дерева** | **17 612** | **13 470 254 327** | **667** | **4 496 375 525** | |

### Квота — главный ограничитель

`rclone about nti-cld: --json` на 09:11 MSK:
`total 5 368 709 120`, `used 788 495 618`, `free 4 580 213 502` (4.266 GiB).

Сумма 4 деревьев 13 470 254 327 Б (12,54 GiB) при свободных 4,58 GB — **все 4 дерева целиком
в квоту 5 GiB не помещаются**, даже по одному `hermes-rag-techcontest` (4,92 GB) близок к пределу
(4,58 GB свободно на момент старта, часть места уже занята `hermes-durable` 3,33 GiB и
`hermes-durable-results`).

Точные числа «выгружено / осталось» на 09:12 MSK:
- выгружено по 4 деревьям: 667 файлов / 4 496 375 525 Б (только `hermes-rag-techcontest`, выгрузка продолжается);
- осталось (локально ещё не в облаке): 16 945 файлов / ~8 973 878 802 Б;
- из них место в квоте под оставшееся: `free 4 580 213 502 Б` — что меньше остатка на ~4,39 GB.

**Что нужно от владельца** (эскалировано в комментарии к карточке):
1) расширить квоту аккаунта Nextcloud (нужно ≥ 13,5 GB под 4 дерева) или
2) указать иную цель для RAG-корпусов (`_techcontest_shared/knowledge_base`, `_archeo_shared/knowledge_base`,
   `rag-deployments`) — они производные/пересобираемые, либо
3) выбрать приоритетную пару для выгрузки в текущую квоту (тогда выгрузка остановится на ней — порядка
   4,5–4,9 GB; остальные не пойдут до освобождения места).

## Команды сверки (воспроизводимо)

```bash
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY
export RCLONE_CONFIG=/home/hermes/.config/rclone/rclone.conf
R=/home/hermes/.local/bin/rclone
BASE="nti-cld:ЦРСТКНТИ/07_01_ИИ_материалы_скрипты для разворачивания/гермес-выгрузки"

# локальные числа
du -sb <локальный путь>
find <локальный путь> -type f | wc -l

# облачные числа
$R ls "$BASE/<подпапка>" | awk '{s+=$1;n++} END{printf "%d %d\n", n, s}'
$R lsf -R --files-only "$BASE/<подпапка>" | wc -l
$R size "$BASE/<подпапка>"

# квота
$R about nti-cld: --json

# проверка секретов по облаку
$R lsf -R --files-only "$BASE" | grep -E '(^|/)\.env(\.|$)|\\.key$|\\.pem$|(^|/)id_|credential|secrets/'
```

Пары карточки (см. `/home/hermes/.hermes/scripts/ops-nextcloud-upload.sh`, sha256
`ba599024c54eed5d9b75276885b9ed856301895766eb6ca954559b6c9d82ce17`):
```
~/.hermes/skills/_techcontest_shared/knowledge_base | hermes-rag-techcontest
~/.hermes/skills/_archeo_shared/knowledge_base       | hermes-rag-archeo
~/.hermes/rag-deployments                            | hermes-rag-deployments
~/.hermes/kanban/attachments                         | hermes-kanban-attachments
```

## Секреты

Проверка по облаку (на 09:11 MSK, по `hermes-rag-techcontest`; остальные папки ещё не созданы):
```
rclone lsf -R --files-only "$BASE/hermes-rag-techcontest" | grep -E '(^|/)\.env(\.|$)|\\.key$|\\.pem$|(^|/)id_|credential|secrets/'
→ пусто (grep rc=1)
```

Список исключённых фильтром `/home/hermes/.hermes/scripts/nc-secret-filter.txt` локальных файлов
по всем 4 деревьям (`rclone lsf -R --files-only --filter-from` против `find`): **ни одного файла**
под маски фильтра (`.env`, `.env.*`, `*.key`, `*.pem`, `id_*`, `secrets/`, `*credential*`)
в этих 4 деревьях нет — исключённый список пуст.

## Журнал и состояние прогона

- Журнал: `/home/hermes/workspaces/01-orchestrator/ops/state/nextcloud-upload.log`
- Прогон службы: `===== RUN 2026-12-22 04:05:16 MSK =====`; 04:05–07:26 — `hermes-durable` (rc=0) и
  `hermes-durable-results` (rc=0, Attempt 2/3); с 07:26:12 — `hermes-rag-techcontest`, pid 3185421,
  на 09:12 MSK ещё идёт (chunked webdav для 1,95 ГБ `index/retrieval.sqlite3` и 0,8 ГБ `corpus/chunks.jsonl`).
- `hermes-durable` в облаке: 3 444 файла / 3 578 413 496 Б; `hermes-durable-results` — 3 865+ файлов (дубль
  сверки из карточки t_0ece5536).
- Повторный запуск штандартно: `systemctl --user start ops-nextcloud-upload.service` (идемпотентно, `rclone copy`).

## Ограничения этой сверки

- Числа облачной стороны снимались `rclone ls` в момент активной загрузки — они меняются во время
  прогона; зафиксированный срез 09:12 MSK.
- Раздел записан в worktree карточки `t_1d30e5f5` (`ops/state/nextcloud-upload-report.md`);
  живой `/home/hermes/workspaces/01-orchestrator/ops/state/` защищён card-tree-guard —
  перенос/слияние выполняет оркестратор (или карточка t_e2245cc4).

---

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
