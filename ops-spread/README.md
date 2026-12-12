# t_4faee894 — разнесение ночных заданий по окну 01:00–06:00

## Статус: подготовка полная, применение заблокировано ACL (см. «Стена» ниже)

## Новое расписание (все времена MSK, RandomizedDelaySec=45)

| Время | Задание | Вес | Было |
|---|---|---|---|
| 01:00 | ops-job@disk-wear-nightly | M | 01:58 (+5 лишних календарей, см. finding) |
| 01:12 | ops-job@secretsnap | L | 03:25 |
| 01:25 | ops-job@backup | H | 02:00 |
| 01:37 | ops-job@acl-bindings | L | 04:30 |
| 01:50 | ops-job@backup-verify | H | 02:40 |
| 02:02 | runaway-guard-daily | L | 04:40 |
| 02:15 | ops-job@db-slim-vacuum | H | 03:10 |
| 02:27 | ops-job@search-probe | L | 04:45 |
| 02:40 | ops-job@dbsnap | H | 03:20 |
| 02:52 | ops-job@worktree-gc | M | 04:15 |
| 03:05 | hermes-state-db-maintenance | H | 03:00 |
| 03:17 | ops-job@logrotate | M | 03:40 |
| 03:30 | ops-job@snapshot-incr | H | 03:30 |
| 03:55 | ops-job@disk | H | 04:10 |
| 04:20 | hermes-checkpoints-prune | H | 04:40 |
| 04:40 | loadprobe-daily | L | 04:40 — НЕ ТРОГАТЬ (transient-юнит коллектора loadprobe) |
| 04:55 | ops-job@git-prune | M | 06:20 (вне окна → внутрь) |
| вс 05:10 | ops-job@backup-prune | H | вс 02:50 |
| вс 05:25 | ops-job@kanban-prune | M | вс 03:50 |
| вс 05:35 | ops-job@db | H | вс 03:30 |
| вс 05:55 | ops-job@db-slim | H | вс 05:40 |

Инварианты: тяжёлые между собой ≥20 мин (минимум: db 05:35→db-slim 05:55 = 20);
именованные карточкой ≥15 мин; все старты в 01:00–06:00 (макс 05:55+45 с);
`Persistent` не меняется; команды и частота не меняются; nextcloud-sync / gitpush /
карточные диспетчеры не тронуты.

## Находки (важнее расписания)

1. **ops-job@disk-wear-nightly реально тикает 6 раз за ночь**: drop-in
   `ops-job@disk-wear-nightly.timer.d/night.conf` содержит 6 накопленных OnCalendar
   (01:58, 02:35, 03:15, 03:25, 03:45, 04:10) — питфолл «drop-in без сброса добавляет,
   а не переопределяет» из навыка systemd-ops-job-timers. Это, вероятно, часть замера
   ≈44 ГиБ/час. Новый drop-in сбрасывает всё (`OnCalendar=`) в один 01:00 — если
   6×/ночь был осознанным решением владельца, это отдельное его решение.
2. Фактический ночной набор больше карточного: добавлены state-db-maintenance, dbsnap,
   secretsnap, snapshot-incr, logrotate, worktree-gc, acl-bindings, loadprobe-daily,
   runaway-guard-daily, search-probe, вс ops-job@db — все учтены в сетке.
3. `loadprobe-daily` — transient-юнит (`/run/user/1001/systemd/transient/`), юнит-файла
   нет; вне списка карточки, не тронут (04:40).
4. `ops-job@checkpoints-prune` — disabled-дубль мёртвого таймера, не тронут.
5. `git-prune` был 06:20 — вне окна; перенесён в 04:55 (критерий 1: все перечисленные
   задания внутри 01:00–06:00).

## Стена (почему не применено этим исполнителем)

Профиль 02-hermes-platform работает под landlock-ACL (`acl.enabled=true`), spec
генерируется на каждый вызов терминала; в него входят только worktree карточки и
scratch. Отказано в чтении/записи: `~/.config/systemd/user/`,
`/home/hermes/workspaces/01-orchestrator/ops/`, корневой `config.yaml`.
D-Bus (`systemctl --user show/list-timers`) работает — инвентарь собран им.
Единственный доступный запись — runtime drop-in'ы в `/run/user/1001/systemd/user/`,
они не переживают reboot и нарушают требование карточки «правки через юниты с бэкапом»
— сознательно НЕ использованы (полумера с молчаливым откатом хуже).
Для применения нужно одно из: (а) добавить `~/.config/systemd/user` и ops-дерево в
`acl.shim.rw_dirs` корневого config.yaml и перезапустить инстанс; (б) выполнить
`apply.sh` из сессии/профиля с таким доступом (оркестратор).

## Применение (для исполнителя с доступом)

```bash
bash ops-spread/apply.sh
```

Затем обязательная синхронизация эталона ops-слоя (иначе сторож даст расхождение):
drop-in'ы в `ops/units/...`, `schedule_contains` в `ops/ops-timers.yaml`,
`ops-timers-health.py` + `ops-deadman.py --report`.

## Приёмка (после применения)

1. `systemctl --user list-timers --all --no-pager` — таблица «задание → новое время →
   следующий запуск», все перечисленные в 01:00–06:00, старты ≥15 мин.
2. По каждому изменённому юниту:
   `systemctl --user show <u>.timer -p TimersCalendar --value` — ровно один новый
   календарь (для disk-wear-nightly — один вместо шести);
   `systemd-analyze calendar '<spec>'` подтверждает выражение;
   `systemctl --user --failed` пусто.
3. Замер diskstats 03:00–06:00 следующей ночью: пиковая часовая запись < 44 ГиБ
   (снимается следующей ночью — не блокер по карточке).

## Состав

- `night-schedule.yaml` — машинная сетка (источник истины этой подготовки)
- `units/<юнит>.timer.d/zzz-night-spread.conf` — 20 drop-in'ов (zzz сортируется после
  существующих night/interval/schedule/10-interval/zz-calendar — сброс срабатывает)
- `apply.sh` — бэкап в ops/backups/night-spread-20261211 → установка → reload+restart → проверки
- `backup/*.show.txt`, `backup/dropin-paths.txt` — снимок фактического состояния до правки
  (снят по D-Bus: `systemctl --user show`, т.к. файлы юнитов этому профилю не читаться)
