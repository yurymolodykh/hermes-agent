# loadprobe — непрерывный замер нагрузки платформы Hermes

Источник: карточка `t_fa545327`. Замер вместо точечных проб: каждые 30 секунд
дописывает строку CSV из файлов cgroup и `/proc` (без обхода процессов).

## Компоненты (в этом каталоге — ставится в профиль)

| Файл | Роль |
|---|---|
| `loadprobe_collect.py` | замер каждые 30 с: время; CPU шлюза; сумма CPU воркеров по скоупам; новые процессы/с; load 1/5/15; MemFree; занятый swap; живые прогоны; RSS шлюза |
| `loadprobe_daily.py` | суточная сводка в 04:40: медиана/пик по часам, топ-3 источник, окна обслуживания и потерянные минуты, маркеры пиков load>8, сравнение суток |
| `loadprobe_verify.py` | проверка критериев 1 и 2: счётчик строк за 24 ч, макс. разрыв, расход CPU замера |
| `loadprobe_event.py` | маркер события: `loadtest_start/loadtest_end/maintenance/work_refusal/manual` |
| `units/` | systemd user-юниты (служба+таймер замер 30 с и сводка 04:40) |

## Установка (runtime: каталог профиля, запуск systemd user-службой)

```bash
LP=/home/hermes/.hermes/profiles/02-hermes-platform/durable/loadprobe
mkdir -p $LP/{data,events,summary,state,check}
install -m 0755 loadprobe_collect.py loadprobe_daily.py loadprobe_verify.py loadprobe_event.py $LP/
systemctl --user enable --now loadprobe-collect.service   # резидентный демон, тик каждые 30 с
systemctl --user enable --now loadprobe-daily.timer      # суточная сводка 04:40
```

Коллектор — резидентный демон (`Type=simple`, `--daemon`): один интерпретатор
тикает раз в 30 с и дописывает строку. Такой дизайн обязателен для критерия 2
(<20 с CPU/сутки): запуск свежего python каждые 30 с стоил бы ~0,02 с × 2880 ≈ 58 с/сутки,
резидентный цикл — ~0,003 с × 2880 ≈ 8–12 с/сутки.

## Данные

- `data/loadprobe-YYYY-MM-DD.csv` — помесячная/посуточная ротация, ~2880 строк/сутки, ~1 МБ/сутки, хранение 30 дней (ротация по дате обязанность ежедневного прогона/уборки).
- `data/sources-<day>.tsv` — побочный по-источникам CPU для топ-3.
- `events/events-<day>.tsv` — маркеры событий.
- `summary/loadprobe-summary-<day>.md` — сводка (критерий 3 и 4).
- `check/<day>.json` — проверка критериев 1 и 2.
- `state/` — состояние (кумулятивные счётчики, расход CPU самого замера).

## Проверка живости

```bash
systemctl --user list-timers 'loadprobe-*' --all --no-pager
journalctl --user -u loadprobe-collect.service --no-pager -n 5
/usr/bin/python3 $LP/loadprobe_verify.py
```

Расход самого замера должен быть единицы секунд CPU в час; критерий 2 — < 20 с/сутки.
