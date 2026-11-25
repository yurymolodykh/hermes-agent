# t_35e39725 — замеры и py-spy (критерии 1–2)

Метод: живой изолированный gateway из **смерженного** кода (`feature/multiuser-access` @ `56c09f339ff8`),
свой дом `.../cache/scratch/t35home`, порт `127.0.0.1:9137`, `gateway run --force` (штатный escape
для дома вне `profiles/`). Основной шлюз PID 3340294 / :9120 не трогали — он родитель воркера карточки.

Фон хоста: load average 15–26 на 8 ядрах (воркеры соседних карточек). Поэтому числа сравнимы только
между собой в этом окне, не с таблицей BASELINE.md.

## Критерий 2 — замеры на исправленном коде

`measure.py` (одна выборка, n=40 параллельно), 2026-11-25T04:12:42:

| Сценарий | min | p50 | p90 | p95 | max | коды |
|---|---|---|---|---|---|---|
| 1× `/api/status` | 0.0235 | 0.0235 | 0.0235 | 0.0235 | 0.0235 | 200 |
| 40× `/api/status` | 0.0638 | **0.2765** | 0.2866 | **0.2888** | 0.2912 | 200 ×40 |
| 40× `/api/health` | 0.1080 | **0.1352** | 0.1391 | 0.1410 | 0.1433 | 200 ×40 |

Порог карточки: 40× `/api/status` p50 ≤ 1.0 с (факт 0.2765) и p95 ≤ 2.0 с (факт 0.2888);
40× `/api/health` p50 ≤ 0.3 с (факт 0.1352). **Все три — с запасом.**

Устойчивость под непрерывной нагрузкой (`load40x.py`, 70 с, 107 раундов по 40 запросов):
p50 0.273, p90 0.437, p95 0.707, max 4.323 (один выброс на пике load 26), min 0.169.

## Критерий 1 — py-spy dump ×3 под 40× `/api/status`

`dumps-fixed/before-fix-probe-{1,2,3}.txt` (снято в окне нагрузки `load-after-window.log`):

| Снимок | MainThread в `get_session_admission` | в `_SelectorSocketTransport.write` из `_safe_send_many` | в `_is_process_home` |
|---|---|---|---|
| 1 | нет | нет | нет |
| 2 | нет | нет | нет |
| 3 | нет | нет | нет |

Ни одного попадания по всем трём символам. MainThread в снимках занят `_status_liveness_digest` →
`process_identity.ledger_entries` → `psutil.Process.create_time` — это **не** три точки карточки
(и это уже отдельная находка того же класса: синхронный `psutil`-опрос в `get_status`, вынесена
оркестратором отдельной карточкой).

Сравнение с «до» (профиль прогона 1, `rec-before.txt`, py-spy record 20 с / 200 Гц на старом коде):
`get_session_admission` 4 сэмпла, `Path.resolve`/`realpath` под `_is_process_home` 10 + 11 сэмплов,
`_SelectorSocketTransport.write` из `_safe_send_many` 18 leaf-сэмплов. **После — 0.**

## Воспроизведение

```
# дом и конфиг
mkdir -p .../scratch/t35home && printf 'webapp:\n  enabled: true\n  host: 127.0.0.1\n  port: 9137\n' > .../scratch/t35home/config.yaml
# инстанс на смерженном коде
cd /home/hermes/.hermes/hermes-agent && HERMES_HOME=.../scratch/t35home PYTHONPATH=$PWD \
  <test-env venv>/bin/python -c "import sys;sys.argv=['hermes','gateway','run','--force'];from hermes_cli.main import main;sys.exit(main())"
# замеры и профиль
T35_BASE=http://127.0.0.1:9137 python3 measure.py 40
T35_BASE=http://127.0.0.1:9137 python3 load40x.py 70 &
sudo -n ~/.local/bin/py-spy dump --pid <pid 9137>
```

Готовые инструменты: `.../wl/measure.py`, `.../wl/load40x.py`, логи `.../wl/load-after-window.log`,
снимки `.../wl/dumps-fixed/`; лог старта `.../wl/gw-isolated.log`.
