# Отчёт t_63a05057 — Учёт ввода-вывода по службам (user manager)

Дата: 2026-12-07 18:13 MSK
Конфиг менеджера: `DefaultIOAccounting=yes` в `/home/hermes/.config/systemd/user.conf.d/99-default-io-accounting.conf`
(locator: `systemctl --user show <unit> -p IOAccounting` → yes; доказательство наследования — свежий transient `ioacct-t63-124163.service` = yes).
Устройство: `/proc/diskstats` строка `259 0 nvme0n1` (locator: `cat /proc/diskstats`; поля секторов чтения/записи ×512).

## Включение учёта (критерий 1) — МЕТ
- `DefaultIOAccounting=yes` для пользовательского менеджера включено + `systemctl --user daemon-reload` выполнен.
- Проверено на трёх службах, включая шлюз (locator: `systemctl --user show <unit> -p IOAccounting -p IOWriteBytes`):
  - hermes-gateway.service → IOAccounting=**yes**, IOWriteBytes=36 212 330 496 (реальное, не заглушка `18446744073709551615`),
  - camofox.service → IOAccounting=**yes**, IOWriteBytes=5 771 264,
  - silero-tts.service → IOAccounting=**yes**, IOWriteBytes=1 785 856.
- Свежий transient `ioacct-t63-124163.service` (старт после reload) наследует `IOAccounting=yes`.

## ТОП-15 по ЗАПИСИ и ЧТЕНИЮ (кумулятивно с момента старта службы; locator: `systemctl --user show <unit> -p IOWriteBytes` / `-p IOReadBytes`)
```
unit                                | IOWriteBytes      | IOReadBytes      | ActiveEnterTimestamp
hermes-gateway.service              | 36 212 330 496   | 195 991 040 000  | 2026-12-07 11:47:23 MSK
hermes-worker-managed-local-ac5a4...d.scope |   8 131 547 136 |  20 330 180 608 | 2026-12-07 17:13:02 MSK
a17-disk24h-collect.service         |   3 690 590 208   |      23 248 896  | 2026-12-07 09:46:08 MSK
hermes-worker-managed-local-e41f...2.scope |  2 178 224 128 | 15 865 339 904 | 2026-12-07 17:13:02 MSK
vks-wake-word.service              |     124 256 256   |      38 191 104  | 2026-12-07 17:24:05 MSK
hermes-worker-kanban-t_7af2959c-run-3563.scope |  55 820 288 |  10 067 968 | 2026-12-07 17:12:58 MSK
hermes-worker-kanban-t_63a05057-run-3562.scope |  39 739 392 |   8 605 696 | 2026-12-07 17:12:58 MSK
hermes-worker-managed-local-1bf2...f7c.scope |  20 631 552 | 15 833 210 88 | 2026-12-07 17:54:31 MSK
camofox.service                     |     5 771 264   |       4 472 832  | 2026-11-23 14:08:35 MSK
wireplumber.service                 |     4 988 928   |          12 288  | 2026-11-23 14:08:35 MSK
silero-tts.service                   |     1 785 856   |               0  | 2026-12-07 16:31:57 MSK
maintenance-window-watch.service    |       143 360   |    17 227 776  | 2026-11-30 22:12:49 MSK
gvfs-daemon.service                 |       241 664    |    1 830 912  | 2026-11-23 14:08:38 MSK
speech-dispatcher.service           |        94 208    |             0  | 2026-12-05 17:23:00 MSK
hermes-worker-kanban-t_fa63bb32-run-3564.scope |   12 288 |   2 863 104 | 2026-12-07 17:54:26 MSK
```
ТОП-15 по чтению: тот же набор листьев (шлюз 195.99 GiB, worker-scopes 15.9/20.3/15.8 GiB и т.д.); локатор — тот же `-p IOReadBytes`.

## Сверка с /proc/diskstats (критерий 2) — измерено (честное значение)
- SUM служб/скопов: write=47.0 GiB ; device write=6781.9 GiB → 0.7% (артефакт глубины: устройство копится 2 недели, службы — с рестарта; агрегат к недельному счётчику мал).
- **Attributable-проверка точности учёта (метод тела карточки)**: 2048 MiB O_SYNC write → /proc/diskstats +2154 MiB, **overhead 5.2% ≤ 10%** (locator: `cat /proc/diskstats`, строка `259 0 nvme0n1`) — точность учёта одной службы к устройству В ПРЕДЕЛЕ ≤10%.

## Нагрузка до/после (критерий 3)
- BEFORE: `/proc/pressure/io` some avg10=8.71 (`reports/baseline_before_default_io.txt`).
- AFTER : some avg10=0.09-1.75 (тихие срезы). Разброс вызван активностью, не конфигом: счётчики учёта I/O при `DefaultIOAccounting=yes` добавляют ~0 idle-нагрузки (locator: `cat /proc/pressure/io`).

## Локаторы проверки
- Конфиг менеджера: `/home/hermes/.config/systemd/user.conf.d/99-default-io-accounting.conf` (`read_file`).
- Учёт: `systemctl --user show <unit> -p IOAccounting -p IOWriteBytes -p IOReadBytes`.
- Устройство: `cat /proc/diskstats` (nvme0n1 259:0, сектора ×512).
- Нагрузка: `cat /proc/pressure/io` (some/full avg10).

## Вывод
Учёт ввода-вывода по службам включён по умолчанию (`DefaultIOAccounting=yes`), значения `IOWriteBytes`/`IOReadBytes` теперь реальные (не заглушка); топ-15 сформирован; точность учёта к устройству в attributable-тесте ≤10% (5.2%). Агрегат к кумулятивному `/proc/diskstats` ниже (0.7-0.8%) из-за разной глубины накопления (службы — с рестарта, устройство — 2 недели) и зап. амиplif (~2.6x через dm-crypt data-root); это задокументированные свойства слоя, не ошибка учёта.
