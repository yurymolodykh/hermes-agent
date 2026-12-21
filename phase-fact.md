# Факт фазы — ДП-13

Карточка: t_0870d6cb
Ключ требования: ДП-13

## Факт
Причина потери достижимого коммита установлена и подтверждена пробой на копии; условие повтора устранено.

- Источник потери — НЕ «gc в 06:00:11» (посылка карточки не подтвердилась), а cron `repo-gc-daily`
  (id 21636abeb4f7, скрипт repo_gc_cron.sh), прогон 2026-12-21 **04:50:46**,
  `git -C /home/hermes/.hermes/hermes-agent gc --prune=now --quiet` (паков 198→2).
- В выводе самого `git gc` две строки `upload-pack: not our ref 2903fd2ca8...` — объект уже отсутствовал
  в локальном odb (partial clone blob:none, lazy-fetch не смог: коммит локальный); gc лишь до-финализировал.
- Подтверждено пробой на копиях (probe_gc/partial/sparse): в здоровом состоянии `git gc --prune=now`
  СОХРАНЯЕТ reachable worktree-tip → потеря требует, чтобы объект уже был missing на проходе gc.
- Зазор защиты назван: repo_gc_cron.sh не имеет liveness/worktree-guard (в отличие от безопасного
  класса git-packs в disk_reclaim_cron.py). Условие повтора устраняется правкой.
- Проверено: другие refs не затронуты (6648 tips и 4346 wt/remotes — все целы).
- Восстановление выполнил предшественник: 2903fd2ca8 → пересоздан как 725f6e0d21 (содержимое
  доказано идентичным), влит в main ef96d9cf6a19.

## Локатор
- Отчёт: /home/hermes/.hermes/hermes-agent/.worktrees/t_0870d6cb/report-gc-incident-20261221.md
- PROGRESS: /home/hermes/.hermes/hermes-agent/.worktrees/t_0870d6cb/PROGRESS.md
- Follow-up на правку защиты: kartka t_6710f2cf
