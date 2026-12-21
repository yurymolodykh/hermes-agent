# Итоговый отчёт — t_0870d6cb: git gc выбросил достижимый коммит wt/t_e8b1b7fe (2903fd2ca8)

Карточка: t_0870d6cb · профиль 02-hermes-platform · 2026-12-21
Репозиторий-объект расследования: /home/hermes/.hermes/hermes-agent (общий, partial clone)

## 1. Главный вывод (расходится с посылкой карточки)

Посылка карточки — «gc/repack в 06:00:11, шлюз остановлен ~05:37» — **не подтверждается**.
Реальный деструктор — cron **`repo-gc-daily`** (id `21636abeb4f7`, профиль 01-orchestrator,
скрипт `/home/hermes/.hermes/profiles/01-orchestrator/scripts/repo_gc_cron.sh`, расписание `45 4 * * *`),
прогон **2026-12-21 04:50:46**, команда
`git -C /home/hermes/.hermes/hermes-agent gc --prune=now --quiet` (паков 198 → 2).

Доказательство:
- журнал `~/.hermes/durable/disk-prune/repo-gc.jsonl` — запись `ts=2026-12-21T04:50:46, packs_before=198, packs_after=2`.
- вывод cron `~/.hermes/profiles/01-orchestrator/cron/output/21636abeb4f7/2026-12-21_04-50-46.md`:
  ```
  worktree sweep: {"rc": 0, "trees": 0, "bytes_freed": 0}
  fatal: ... upload-pack: not our ref 2903fd2ca8101593680ac66d57e4752bffc4f00f
  fatal: ... upload-pack: not our ref 2903fd2ca8101593680ac66d57e4752bffc4f00f
  git gc: паков 198 → 2; .git 2037 МБ → 2026 МБ
  ```
- Ни одна строка журнала/системного журнала за ночь не содержит `git gc`/`git repack` в 06:00:11;
  mtime pack-файлов в 06:25/08:31 — это артефакты partial-clone lazy-fetch, а не repack-волны.

## 2. Почему попался именно 2903fd2ca8

Две строки `upload-pack: not our ref 2903fd2ca8...` в выводе **самого `git gc`** — это попытка
partial-clone lazy-fetch отсутствующего объекта. То есть к моменту прохода gc объект 2903fd2ca8
**уже отсутствовал в локальном объектном хранилище** (либо был битым/исчез), а `git gc --prune=now`
лишь «до-финализировал» состояние. Коммит был локальным (не в remote) → lazy-fetch вернул
`not our ref`, восстановить промизистон-фетчем было нельзя.

Порядок событий (реконструкция):
- 04:16 — родитель 65a423b314 (commit worker);
- после — локальный коммит 2903fd2ca8 поверх (ref указывал на него; publish-gate в 05:08 всё ещё видел
  `верхушка карточки: 2903fd2ca8...`);
- 04:50:46 — `repo-gc-daily` `--prune=now`; объект уже недоступен, gc допаковал 198→2;
- worktree-индекс t_e8b1b7fe оставался со ссылками на утраченные блобы → все git-команды падали;
- промисор-fetch не помог (коммит локальный).

Реф и reflog `wt/t_e8b1b7fe` были целы (карточка правдива об этом), но указывали на отсутствующий объект —
это и есть «достижимый коммит, который gc «выбросил»»: достижимость по ref была, но объекта в odb не было.

## 3. Подтверждено живым инструментом

- Конфиг: `gc.auto=0` (автогс отключён → gc только явный); remote upstream `promisor=true`,
  `partialclonefilter=blob:none` → репо partial clone.
- `git cat-file -t 2903fd2ca8...` → `fatal: upload-pack: not our ref` (объект отсутствует);
  родитель 65a423b314 и пересозданный 725f6e0d21 — `commit` (живы).
- Пересозданный коммит 725f6e0d213a56f938c1d1004f7d55e96c09ad5f — предок main (merge-base --is-ancestor YES),
  parent=65a423b314, committer Dec 21 06:35. Инцидент уже нейтрализован предшественником (восстановлен,
  содержимое доказано идентичным sha256; влит в main ef96d9cf6a19).
- Другие ветки НЕ затронуты:
  - all refs probe: 6648 tips (heads+remotes+snapshots), все `cat-file -e` OK, 0 пропаж
    (probe_reachability.py);
  - wt/ + remotes: 4346 refs, 0 malformed (probe_ancestor.py);
  - инцидент изолирован на wt/t_e8b1b7fe.

## 4. Пробы (копии, живой репо не трогали)

| Проба | Сценарий | Результат |
|---|---|---|
| probe_gc.py | обычный `git gc --prune=now` в здоровом репо с worktree-tip | tip сохранён |
| probe_partial_gc.py | partial clone blob:none + local-only commit в worktree + gc | tip сохранён |
| probe_sparse_gc.py | partial+sparse+local-only commit + gc | tip сохранён |

Вывод: в здоровом состоянии `git gc --prune=now` НЕ теряет достижимый tip worktree-ветки.
Потеря случается только когда объект уже отсутствует/повреждён на проходе gc (что и показано
в live-выводе «not our ref»). Итог: первопричина — внешнее исчезновение/повреждение объекта до/во
времени gc + `--prune=now` без liveness/worktree-guard со стороны repo_gc_cron.sh.

## 5. Защита — найденный зазор

- `repo_gc_cron.sh` (источник): только self-pid lock; **нет** liveness-скана живых git по /proc,
  **нет** проверки незакоммиченной работы, **нет** aware-ности активных worktree, **нет** maintenance.flag,
  использует `--prune=now` на репозитории-хозяине всех wt/*.
- Безопасный аналог `disk_reclaim_cron.py` (класс git-packs, systemd timer 05:40) имеет:
  `git_process_in_repo` (скан /proc по исполняемым git*), `git_packs_unsaved_reason` (git status → отказ при
  uncommitted), lock, порог по пакам/байтам, min-interval. Его last_gc = 2026-12-20T16:54 — в инциденте не он.

## 6. Рекомендации (переданы в follow-up)

Создана карточка **t_6710f2cf** на 02-hermes-platform: привести repo_gc_cron.sh к защите git-packs класса
(liveness /proc, git status, `git worktree list --porcelain`, отказ `--prune=now` при активных worktree),
повторный прогон с проверкой достижимости всех refs/heads/wt/* до/после.

## 7. Артефакты (абсолютные пути)

- PROGRESS.md: /home/hermes/.hermes/hermes-agent/.worktrees/t_0870d6cb/PROGRESS.md
- probe_reachability.py / probe_commit_reachability.py / probe_ancestor.py / probe_gc.py /
  probe_partial_gc.py / probe_sparse_gc.py — в /home/hermes/.hermes/hermes-agent/.worktrees/t_0870d6cb/
- Первоисточники: ~/.hermes/durable/disk-prune/repo-gc.jsonl;
  ~/.hermes/profiles/01-orchestrator/cron/output/21636abeb4f7/2026-12-21_04-50-46.md;
  ~/.hermes/durable/disk-hygiene/state/git-packs.json

## Статус по пунктам карточки
- [x] Источник ночного gc /пакера → repo-gc-daily 04:50:46 (не 06:00:11).
- [x] Порядок шлюза vs gc → шлюз ни при чём; gc cron-скрипт без защит.
- [x] Другие wt/* и remotes → все 4346+6648 tips целы, затронут только wt/t_e8b1b7fe.
- [x] Оценка защиты → зазор назван, follow-up t_6710f2cf создан.
- [x] Восстановление → сделано предшественником (725f6e0d21, ancestor of main).
