# Отчёт: protect-запись webapp + dry-run тест живого скрипта (t_d0df4dd6)

## 1. Что было сделано
Внесена защита сборки веб-интерфейса от удаления disk-reclaim в ЖИВОЙ механизм —
`/home/hermes/.hermes/scripts/disk_reclaim_cron.py` (целевой «ВЫХОД» карточки) и
`/home/hermes/.hermes/scripts/disk-reclaim-rules.json`.

Пути, которые не должны предлагаться к удалению, пока нигде в месте обслуживания
шлюзом нет валидной готовой сборки:
- `.build/webapp-workspace`  (node_modules веб-сборки)
- `apps/desktop/dist-webapp`  (валидная готовая сборка: index.html есть и нет маркера .hermes-stale)

Валидность = `index.html` есть и нет маркера `.hermes-stale` (тот же признак, по которому
платформа сама отказывается отдавать бандл, webapp_bundle_stale).

## 2. Бэкапы оригинала (с меткой карточки, созданы ДО правки)
- `/home/hermes/.hermes/scripts/disk_reclaim_cron.py.bak-t_d0df4dd6-20261215T174133`
- `/home/hermes/.hermes/scripts/disk-reclaim-rules.json.bak-t_d0df4dd6-20261215T174133`
- Маркер последнего бэкапа: `/home/hermes/.hermes/scripts/.t_d0df4dd6-backup.latest`

## 3. Diff правки
- `patch-disk_reclaim_cron.py.diff`  (оригинал 1051 стр. -> 1211 стр., char-длина 8882)
- `patch-disk-reclaim-rules.json.diff`
Изменения: добавлены `AGENT_DIR_NAME`, ключи правил
`webapp_build_protection=true`, `webapp_gateway_dist_dirs`, `build_ttl_hours=72`;
функции webapp-стража (`valid_webapp_bundle`, `gateway_webapp_dists`,
`gateway_has_valid_webapp`, `_webapp_bundle_in_candidate`, `webapp_build_guard`,
`cands_build`); страж позван из `check()` и `reverify()`; класс `build` добавлен в скан `main()`.

## 4. Сухой прогон ЖИВОГО скрипта (без --apply) на фикстурном домашнем каталоге
Команда (для обоих сценариев):
   HERMES_HOME=<fixture>/.hermes python3 /home/hermes/.hermes/scripts/disk_reclaim_cron.py --json

### Сценарий A — у шлюза НЕТ валидной готовой сборки (защита активна)
RC=0. `dry_run_A_nowebapp.json`.
- PROPOSED (предлагаются к удалению): user-cache / tmp / cache-prune / build(stale-dist-webapp) — контрольная безопасная категория ПРИСУТСТВУЕТ.
- REFUSED: `.build/webapp-workspace` -> "webapp build protection: нет валидной готовой сборки в месте обслуживания шлюзом".
- ЗАЩИЩЁННЫЙ путь ОТСУТСТВУЕТ в списке предлагаемых к удалению.  ПРОЙДЕНО.

### Сценарий B — у шлюза есть валидная сборка (защита НЕ избыточна)
RC=0. `dry_run_B_validbuild.json`.
- `webapp-workspace` -> ПРЕДЛАГАЕТСЯ к удалению (reclaimable): защита не ослабляет обычного освобождения места.
- REFUSED: `apps/desktop/dist-webapp` (валидная сборка, единственная) — держится.
- Обычное освобождение для остальных категорий не ослаблено.  ПРОЙДЕНО.

## 5. Путь обслуживания шлюза (из живого процесса)
- Слушатель: `127.0.0.1:9120` (LISTEN). Шлюз Hermes отдаёт webapp из
  `apps/desktop/dist-webapp` (webapp_dist_dir): HERMES_WEBAPP_DIST, живое дерево платформы
  `HH/AGENT_DIR_NAME/apps/desktop/dist-webapp`, workspaces окружений установок
  `HH/installs/*/environments/*/workspace/apps/desktop/dist-webapp`.
- Фактический отдаваемый каталог валиден: install-workspace dist-webapp (кластер
  019d0d114d22b7e6) содержит index.html и не имеет .hermes-stale -> VALID.

## 6. ОТКАТ (сводится к одному переключателю + восстановлению бэкапа)
1. Выключатель защиты: в `/home/hermes/.hermes/scripts/disk-reclaim-rules.json`
   установить `webapp_build_protection: false` (или удалить `webapp_gateway_dist_dirs` /
   `webapp_build_protection`) — класс `build` снова убирает `.build/*` по возрасту.
2. Полный откат файлов: восстановить бэкапы:
   cp /home/hermes/.hermes/scripts/disk_reclaim_cron.py.bak-t_d0df4dd6-20261215T174133 /home/hermes/.hermes/scripts/disk_reclaim_cron.py
   cp /home/hermes/.hermes/scripts/disk-reclaim-rules.json.bak-t_d0df4dd6-20261215T174133 /home/hermes/.hermes/scripts/disk-reclaim-rules.json

## 7. Применение
Правки ПРИМЕНЕНЫ НАПРЯМУЮ в живые файлы (agent через execute_code, права были):
- `/home/hermes/.hermes/scripts/disk_reclaim_cron.py` и
- `/home/hermes/.hermes/scripts/disk-reclaim-rules.json`.
Diff-файлы приложены (patch-*.diff) как документация/страховка; переприменить:
   cd /home/hermes/.hermes/scripts/patch < ops-disk-webapp-protection/patch-disk_reclaim_cron.py.diff
   patch < /home/hermes/.hermes/hermes-agent/.worktrees/t_d0df4dd6/ops-disk-webapp-protection/patch-disk_reclaim_cron.py.diff
   (из каталога /home/hermes/.hermes/scripts/, с восстановлением бэкапа как оригинала)
