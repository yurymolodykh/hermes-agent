# Выгрузка Hermes в Nextcloud — раздел «durable + durable-results» (карточка t_0ece5536)

Целевой путь раздела: `/home/hermes/workspaces/01-orchestrator/ops/state/nextcloud-upload-report.md`
(прямая запись туда заблокирована стражем деревьев: дерево `ops` принадлежит не этой карточке;
файл доставляется этим артефактом и комментарием — оркестратор вливает раздел).

Облачная база: `nti-cld:ЦРСТКНТИ/07_01_ИИ_материалы_скрипты для разворачивания/гермес-выгрузки`
(rclone v1.76.0, WebDAV `https://cld.nti.fund/remote.php/dav/files/93C55D1C-…/`, профиль `nti-cld`).
Источник постановки: `/home/hermes/workspaces/01-orchestrator/ops/ANALYSIS-backup-gaps-2026-12-21.md` §2.3.

---

## durable + durable-results (снято 22.12.2026 07:34–09:17 MSK)

### Таблица сверки

| папка в облаке | файлов локально | байт локально | файлов в облаке | байт в облаке |
|---|---:|---:|---:|---:|
| `hermes-durable` | 3449 | 3 578 540 984 | 3444 | 3 578 413 496 |
| `hermes-durable-results` | 29918 | 2 558 646 260 | 29895 | 2 558 611 060 |

«файлов локально / байт локально» — без симлинков (ровно то, что копирует rclone), снято python
os.walk/lstat в 09:17 MSK. Для сравнения `du -sb` на 07:34 MSK: durable 3 580 484 322 (3446 файлов),
durable-results 2 601 669 093 (29900 файлов) — разница с таблицей на стороне локального дерева
из-за живых файлов, дописанных между замерами.

Локальное дерево `durable` продолжает пополняться суточным диск-сканом (`disk-prune/*.json`,
новый файл каждые ~15–40 мин): в 09:20 MSK там уже 3454 файла / 3 578 795 437 байт. Облачные
числа при этом стабильны (снимок 07:38/09:19 MSK); облачные значения в таблице — то, что
реально лежит в Nextcloud на 09:19 MSK (полный листинг rc=0: 3444 и 29895).

Облачные числа — `rclone size --json` (count/bytes):
- `hermes-durable` — 07:38 MSK: `{"count":3444,"bytes":3578413496}`; `rclone lsf -R --files-only | wc -l` = 3444;
- `hermes-durable-results` — 08:54 MSK: `{"count":29895,"bytes":2558611060}`.

### Расхождение — подписано поимённо

1) `hermes-durable`: локально на 5 файлов больше (3449 против 3444), +127 488 байт.
   Сравнение полных листингов (`comm -23` локальный vs облачный, 09:16 MSK) — в облаке нет ни
   одного «лишнего» файла; локально есть ровно 5 новинок, все в `disk-prune/` (их пишет суточный
   диск-скан уже после прохода `durable` в 04:05 MSK):
   - `disk-prune/classes-apply-20261222T0450.json`
   - `disk-prune/classes-apply-20261222T0604.json`
   - `disk-prune/classes-apply-20261222T0804.json`
   - `disk-prune/classes-apply-20261222T0849.json`
   - `disk-prune/balance-20261222T0826.json`
   Это сменные отчёты скана, потери данных нет: уедут следующим прогоном таймера
   (`ops-nextcloud-upload.timer`, скрипт идемпотентен, `rclone copy` докачивает).

2) `hermes-durable-results`: локально 29918 файлов против 29895 в облаке (−23 файла, −35 200 байт):
   - −5 файлов, −25 101 байт — законно отфильтрованы фильтром секретов
     `/home/hermes/.hermes/scripts/nc-secret-filter.txt` (шаблон `**/*credential*`); проверено
     построчно: ни одного из них в облачном листинге нет:
     `skills-audit/06-sections/staging/software-development/github/scripts/git-credential-token.py`,
     `skills-audit/06-sections/staging/operations/provider-fallback-configuration/references/credential-rotation-and-pool-hygiene.md`,
     `skills-audit/12-sections-quality/corpus-before-sections-20261205T143159/software-development/github/scripts/git-credential-token.py`,
     `skills-audit/12-sections-quality/corpus-before-sections-20261205T143159/operations/provider-fallback-configuration/references/credential-rotation-and-pool-hygiene.md`,
     `skills-audit/15-heading-order/evidence/before-recon/operations/provider-fallback-configuration/references/credential-rotation-and-pool-hygiene.md`;
   - −4 «файла» — симлинки дерева (rclone их не копирует, `NOTICE: Can't follow symlink`):
     `workspace-traces/t_24f144c8/iso_current/index/build_stats.json`,
     `workspace-traces/t_24f144c8/iso_current/manifest/build-generation.json`,
     `workspace-traces/t_24f144c8/iso_stale/index/build_stats.json`,
     `workspace-traces/t_24f144c8/iso_stale/manifest/build-generation.json`
     (ведут в `skills/_techcontest_shared/knowledge_base/…`, т.е. копируются другими деревьями);
   - −18 файлов, −10 099 байт — свежие файлы, появившиеся в дереве после прохода `durable-results`
     в 07:26 MSK (дерево живое, агенты дописывают трассы карточек); полный перечень по `comm -23`
     на 09:20 MSK — 6 новых `workspace-traces/<карточка>/` по 3 файла
     (`.hermes/progress-state.json`, `PROGRESS.md`, `TRACE-SOURCE.txt`):
     `t_1fd068b8`, `t_3582492a`, `t_542052cb`, `t_aa1d77aa`, `t_cacadf64`, `t_e927b8ff`.
   Итого `comm -23` = 23 строки (5 отфильтрованных + 18 свежих), `comm -13` (только в облаке) = 0.

### Состояние службы

- `ops-nextcloud-upload.service` (MainPID 3019149) запущен таймером 04:05:16 MSK, работает 5 ч;
  `ops-nextcloud-upload.timer` — штатный.
- Журнал `/home/hermes/workspaces/01-orchestrator/ops/state/nextcloud-upload.log` (прогон 04:05):
  `copy …/durable -> …/hermes-durable rc=0` (2 сетевых обрыва ушли в ретрай, «Attempt 2/3 succeeded»);
  `copy …/durable-results -> …/hermes-durable-results rc=0` (07:26 MSK);
  далее служба ушла на третье дерево `skills/_techcontest_shared/knowledge_base` (RAG, карточка t_1d30e5f5).
  Новый rclone не запускался (не дублировал прогон).
- Скрипт: `/home/hermes/.hermes/scripts/ops-nextcloud-upload.sh`,
  sha256 `ba599024c54eed5d9b75276885b9ed856301895766eb6ca954559b6c9d82ce17` (= канон t_ff895ddb);
  фильтр секретов `/home/hermes/.hermes/scripts/nc-secret-filter.txt`.

### Квота Nextcloud

`rclone about nti-cld:` 07:38 MSK: `Total: 5 GiB, Used: 751.849 MiB, Free: 4.266 GiB`;
08:5x MSK: `total 5 368 709 120, used 788 382 185, free 4 580 326 935` байт.
Фактически в облаке лежит эта пара 3 578 413 496 + 2 558 611 060 = 6 137 024 556 байт (5.72 GiB) —
т.е. отчёт `about` (5 GiB total) не отражает реально доступный объём для этого дерева
(аккаунт/групповая квота Nextcloud `cld.nti.fund`). Записей `507 Insufficient Storage`/`quota`
в журнале нет (`grep -i -E 'quota|507|insufficient' nextcloud-upload.log` → пусто).
Вывод: **квота завершению пары не мешала**; расхождение объясняется только живыми файлами,
симлинками и фильтром секретов. (Утверждение про квоту — вывод по факту прогона `rc=0`, а не
подтверждение владельца аккаунта.)

### Секреты (критерий 4)

```
grep -cE '(^|/)\.env(\.|$)|\.key$|\.pem$|(^|/)id_|credential|secrets/' cloud-all.lst  → 0
```
- `hermes-durable` — полный листинг (3444 файла), совпадений 0;
- по всему `гермес-выгрузки` — полный рекурсивный листинг `rclone lsf -R --files-only` завершён
  rc=0 в 09:19:30 MSK, 34 509 строк (hermes-durable 3444, hermes-durable-results 29895,
  hermes-rag-techcontest 1120, hermes-state-snapshots 50) — совпадений 0;
- локально в двух деревьях под шаблон подпадают только 5 файлов `*credential*` (список выше),
  ни одного из них в облаке нет (сверено построчно).

### Воспроизводимые команды сверки

```bash
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export RCLONE_CONFIG=/home/hermes/.config/rclone/rclone.conf
RC=/home/hermes/.local/bin/rclone
BASE="nti-cld:ЦРСТКНТИ/07_01_ИИ_материалы_скрипты для разворачивания/гермес-выгрузки"

# локальные числа (без симлинков — то, что копирует rclone)
python3 - <<'EOF'
import os
for p in ('/home/hermes/.hermes/durable','/home/hermes/.hermes/durable-results'):
    n=s=links=0
    for r,d,fs in os.walk(p):
        for x in fs:
            fp=os.path.join(r,x)
            if os.path.islink(fp): links+=1; continue
            n+=1; s+=os.lstat(fp).st_size
    print(p, 'files', n, 'bytes', s, 'symlinks', links)
EOF
du -sb /home/hermes/.hermes/durable /home/hermes/.hermes/durable-results
find /home/hermes/.hermes/durable -type f | wc -l

# облачные числа (медленно: WebDAV, 30k файлов; durable ~30 с, durable-results ~1 ч)
$RC size --json "$BASE/hermes-durable"
$RC size --json "$BASE/hermes-durable-results"
$RC lsf -R --files-only "$BASE/hermes-durable" | wc -l

# перечень расхождений durable
(cd /home/hermes/.hermes/durable && find . -type f -printf '%P\n') | sort > /tmp/l.lst
$RC lsf -R --files-only "$BASE/hermes-durable" | sort > /tmp/c.lst
comm -23 /tmp/l.lst /tmp/c.lst    # только локально (новые disk-prune/*)
comm -13 /tmp/l.lst /tmp/c.lst    # только в облаке (должно быть пусто)

# квота
$RC about nti-cld: --json

# секреты (пусто = критерий выполнен)
$RC lsf -R --files-only "$BASE" | grep -E '(^|/)\.env(\.|$)|\.key$|\.pem$|(^|/)id_|credential|secrets/'
```

Рабочие листинги замера: `/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/nc-measure/`
(`cloud-durable.lst`, `cloud-all.lst`, `local-durable.lst`, `local-durable-now.lst`, `dr-result.txt`).

### Вывод

Пара `hermes-durable` + `hermes-durable-results` выгружена по факту: оба дерева `rc=0` в штатном
прогоне 04:05 MSK, облачные числа сняты живым `rclone size`/`lsf`, каждое расхождение объяснено
пофайлово (живые файлы диска и скриптов + 4 симлинка + 5 файлов, отфильтрованных правилом секретов).
Секретов в облаке нет. Квота не блокировала. Остаток — докачка 5 новых `disk-prune/*` и свежих
файлов `durable-results` следующим прогоном таймера (скрипт идемпотентен).
