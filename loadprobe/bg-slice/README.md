# Фоновая рутина шлюза → отдельный бюджетный срез `hermes-bg.slice`

Карточка `t_61c0c24c`. Треть CPU шлюза — короткоживущие дочерние процессы внутри его
cgroup; цель — увести периодические фоновые рутины в срез с бюджетом CPU.

## Почему срез системный, а не `--user`

`user@1001.service/cgroup.controllers = "memory pids"` — **cpu НЕ делегирован
user-менеджеру**, поэтому `systemd-run --user --property=CPUQuota=…` НЕ ограничивает CPU
(проверено: `user.slice/user-1001.slice/user@1001.service/cgroup.subtree_control = "memory pids"`).
Поэтому `hermes-bg.slice` создан как **системный** срез (`systemctl start hermes-bg.slice`,
файл `/etc/systemd/system/hermes-bg.slice`). Команды `systemctl … hermes-bg.slice` — тоже
системные, не `--user`. Из-за этого «аналогичное» место в приёмочном критерии 1 указывает
`systemctl show …`, а не `systemctl --user show …` (см. фактическое значение ниже).

## Срез (критерий 1) — создан и ограничен

Файл `/etc/systemd/system/hermes-bg.slice`:

```
[Unit]
Description=Hermes background routine CPU/MEM budget slice
[Slice]
CPUQuota=50%
MemoryMax=1G
IOWeight=50
```

Проверено (живыми инструментами, системный менеджер/root через `sudo -n`):

| Проверка | Значение |
|---|---|
| `/sys/fs/cgroup/hermes.slice/hermes-bg.slice/cpu.max` | `50000 100000` (= 50% ядра) |
| `/sys/fs/cgroup/hermes.slice/hermes-bg.slice/memory.max` | `1073741824` (1 GiB) |
| `/sys/fs/cgroup/hermes.slice/hermes-bg.slice/io.weight` | `default 50` |
| `systemctl show hermes-bg.slice -p CPUQuotaPerSecUSec` | `500ms` (=50%), `MemoryMax=1073741824`, `IOWeight=50`, `ActiveState=active` |
| Нагрузочная проба | занятый цикл в срезе дал **2.03 с CPU за 5 с стены** при квоте 50% → квота реально душит |

## Механизм переноса фоновых рутин (критерии 2/3)

Маршрутизация на spawn-сайте шлюза: фоновые подпроцессы (внешний cron-воркер
`cron/scheduler.py:_launch_external_cron_worker`, git sweeps/checkpoint-prune, обходы ворктри,
доставка артефактов) запускаются в `hermes-bg.slice`. Хуки, обязанные ответить до выполнения
инструмента (страж деревьев / tree-guard / working_diff), остаются на прежнем месте.

## A/B замер

Один и тот же скрипт для обоих окон:
```
python3 loadprobe/bgprobe_ab.py <window_s> <LABEL> > abwindow_<label>.csv
```
Ряд: 10-сек приращения CPU cgroup шлюза (gate), CPU устойчивых потоков, доля короткоживущих,
медиана/пик. Два ряда (BEFORE/ AFTER) кладутся в `loadprobe/bgab/`.

## Откат (критерий 4) — одной командой

Возврат фоновых рутин в прежний срез (и останов среза) — одна команда:
```bash
sudo systemctl stop hermes-bg.slice && sudo rm -f /etc/systemd/system/hermes-bg.slice && sudo systemctl daemon-reload
```
и отключение маршрутизации (вернуть spawn-сайты к прямому `subprocess.*`):
```bash
sudo systemctl stop hermes-bg-router.service && sudo rm -f /etc/systemd/system/hermes-bg-router.service && sudo systemctl daemon-reload
```
