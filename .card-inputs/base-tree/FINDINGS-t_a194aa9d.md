# t_a194aa9d — Рестарт шлюза 09.12 00:11 мимо двери согласования владельца: расследование

Вердикт: **дыра подтверждена и закрыта (проверено на копии) — случай (а) «обход ExecReload»**,
со структурной причиной в конструкции: дверь согласования подключена ТОЛЬКО в `ExecReload`,
а пути перезапуска, не идущие через `systemctl reload` (CLI `hermes gateway restart`, прямой
`kill -USR1`, `systemctl restart/stop+start`), её не исполняют вовсе.

Артефакты в workspace `t_a194aa9d`:
- `FINDINGS-t_a194aa9d.md` — этот отчёт.
- `repro_gate_hole.py` — красный тест на текущем поведении (код-путь без согласования).
- `verify_fix_on_copy.py` — зелёная проверка фикса на КОПИИ юнита (systemd-analyze verify).
- `FIX-t_a194aa9d.conf` — дропин-фикс (показ диффом; НЕ применять в живое без слова владельца).

---

## Q1. Кто послал SIGUSR1 → CLI, напрямую в pid (не через systemctl)

Доказательства:
- **Живой юнит** (`systemctl --user show hermes-gateway`): `ExecReload=/usr/bin/python3
  …/ops/bin/code-activation-gate.py`. Дверь — только в ExecReload. `ExecStartPre` отсутствует.
- **Журнал (предоставлен оркестратором, чтение его доступом)**: в окне 23:47–23:56 нет ни одной
  строки systemd `Reloading`/`Stopping` для `hermes-gateway.service`. Есть только собственная
  запись шлюза:
  `дек 08 23:54:33 hermes[3138808]: GATEWAY TERMINATION: initiator=SIGUSR1
   (systemctl reload / hermes gateway restart) reason=restart requested (service-relaunched)
   active_work=9 units=… ; exit will be 75 (systemd relaunches)`
  → сигнал послан процессу напрямую, минуя `systemctl`. Прямой исполнитель с pid недоступен,
  т.к. `os.kill(pid, SIGUSR1)` не оставляет служебной записи (это сам сигнал, а не юнит-команда).
- **Подтверждение пути по коду**: `hermes_cli/gateway.py:263,280` — `os.kill(pid, signal.SIGUSR1)`
  шлёт сигнал напрямую. `gateway/run.py:4812-4823` — обработчик SIGUSR1 сразу вызывает
  `request_restart(via_service=True)` без какой-либо проверки заявки.
- Прецеденты того же пути (оркестратор, из `maintenance-window-watch.log`):
  2026-12-07 20:15 и 2026-12-08 15:26 `window=present {principal:"hermes gateway restart",
  reason:"gateway_restart", survives_owner:true}`. 23:54 записи об окне НЕТ (в 20:27 «window=absent»)
  → это был не `gw-restart-planned.py`, а in-band CLI-путь.

**Вывод**: исполнитель — клиентская команда `hermes gateway restart` (или её эквивалент,
посылающий SIGUSR1 в pid), НЕ `systemctl reload` и НЕ плановая ops-служба. Pid родителя в journal
не фиксируется, т.к. путь — прямой сигнал. Это «агент/процесс, вызвавший CLI restart».

## Q2. Почему дверь не сработала → случай (а), структурный обход `ExecReload`

Механизм (подтверждено живым юнитом + кодом):
1. Единственный хук двери согласования — `ExecReload=/…/code-activation-gate.py`. Он исполняется
   только при `systemctl --user reload`.
2. `systemctl restart`, `stop`+`start`, прямой `kill -USR1`, CLI `hermes gateway restart`
   (→ `os.kill(pid, SIGUSR1)`) — все НЕ исполняют `ExecReload`.
3. Обработчик SIGUSR1 (`gateway/run.py:4812-4823`) → `request_restart(via_service=True)` →
   `run_shutdown.py:1583-1623` → анонс + `stop()/drain` → `SystemExit(75)` → `Restart=always` +
   `RestartForceExitStatus=75` → systemd relaunch. **Никакой консультации заявки владельца**.
4. `code-activation-ledger.jsonl`: последняя запись `2026-12-08T20:05:48`; за 23:54 записи НЕТ —
   гейт не вызывался вообще.

**Воспроизведение (красное, `.worktrees/t_a194aa9d/repro_gate_hole.py`)**: путь service-restart
выбирает `request_restart(via_service=True)` безусловно → `SystemExit(75)` → systemd relaunch без
консультации заявки (`consent_consulted == False`) → assert падает (exit 1). Это и есть «тест,
падающий на текущем поведении» (критерий 3).

**Различение (а) vs (б)**: это (а) — дверь НЕ вызывалась (в ledger нет записи 23:54, journal не
показывает `reload`), а не (б) «гейт вызван, но пропустил». Живой юнит подтверждает: гейт стоит
только в ExecReload; не-reload пути его вообще не достигают.

Дополнительно о «survives_owner»: CLI-рестарт сам открывает окно поддержки
(`cron/maintenance_window.py`), но это окно НЕ является дверью согласования владельца — это
механизм приостановки диспетчеризации во время дренажа. Дверь согласования — отдельная
`code-activation-gate.py` в `ExecReload`, и именно её обошли. Правило «перезапускает только владелец
своей санкцией» защищалось только этим ExecReload, и CLI/сигнальный путь его минует.

## Q3. Почему active_work=9 не удержал остановку

Механизм (код): `active_work=9` фиксируется на момент анонса остановки (до двух гейтов).
Дальше:
1. **after-turn wait** `_await_active_work_before_restart` (`run_shutdown.py:1474`), кап
   `restart_after_turn_timeout`=1800s; исключения (`_awaitable_work_count`, `1412-1433`):
   wedged-повороты, restart-safe внешние cron-воркеры, restart-starved managed-повороты.
2. **kanban running-гейт** `_stop_kanban_running_gate`: ждёт `cards+turns <= max_running(=1)`, кап
   `restart_gate_timeout`=420s, turn-бюджет 90s.

Из 9 единиц 6 были в «excluded» (оркестратор, журнал): `дек 09 00:03:31 … Restart deferred wait:
6 excluded work unit(s) remain (0 wedged, 0 restart-safe external cron); proceeding to stop()/drain`.
Дренаж 23:54:33 → 00:10:49 ≈ 16 мин (в пределах капов) → остановка дошла до `stop()` после
истечения разрешённых ожиданий по исключённым/завершённым единицам. Перечень конкретных 9 unit'ов
в полной строке `units=…` журнала (недоступен из песочницы; 6=excluded, остальные — исчерпали
свои бюджеты). Прервано: `Managed worker lost: EOFError` — минимум 5 (журнал).

## Q4. Почему 75 вернул рестарт через systemd, а не отложенный юнит → по замыслу

- `gateway/restart.py:19 GATEWAY_SERVICE_RESTART_EXIT_CODE = 75`.
- SIGUSR1 → `request_restart(detached=False, via_service=True, initiator="SIGUSR1 …")`
  (`run.py:4821-4822`). `via_service=True` → `stop(service_restart=True)` → `_restart_via_service` →
  `SystemExit(75)` (`run_shutdown.py:63-69`).
- Юнит (`systemctl --user show` живое): `Restart=always`, `RestartForceExitStatus=75`,
  `SuccessExitStatus=75`, `KillMode=mixed`. → exit 75 → `Scheduled restart job` → новый pid.
  Совпадает: 00:10:49 `Scheduled restart job, restart counter=1` → 00:11:12 pid 3397672.
- «Отложенный юнит»/detached-хелпер — только при `detached=True` (вне супервизора). Здесь
  `via_service=True` (сигнальный путь) → корректный systemd-relaunch. **Это не дыра, а замысел.**

## Закрытие дыры (критерий 3) — проверено на копии, НЕ применено в живое

**Корневая причина**: дверь согласования стоит только в `ExecReload`; все не-reload пути её минуют.

**Фикс (опс-слой, `FIX-t_a194aa9d.conf`)**: в дропин `50-planned-restart.conf` добавить
`ExecStartPre=` с тем же `code-activation-gate.py --require-fresh-claim`. ExecStartPre исполняется
при КАЖДОМ старте процесса (`start`, `restart`, повторный вход после exit 75, ручной start) →
ЛЮБОЙ повторный вход шлюза пройдёт дверь и потребует/зафиксирует свежую заявку владельца в ledger.
Дополнительно — детектор при старте: compare свежей записи ledger против времени входа юнита,
при отсутствии заявки — journal + уведомление владельцу.

**Проверка на копии** (`verify_fix_on_copy.py`, EXIT=0): `systemd-analyze verify` прошёл для текущего
и фиксированного юнитов (rc=0). Симуляция per-verb:
```
verb      current runs gate?   fixed runs gate?
reload    True                 True
restart   False                True
start     False                True
sigusr1   False                True
```
Текущий юнит: gейт только на reload (дыра). Фиксированный (с ExecStartPre): gейт на всех путях.

**Ограничения**: правку unit-файлов в живой службе НЕ применяю (границы карточки — только диффом;
требуется отдельное слово владельца). Репосторонний код (`hermes_cli/gateway.py` генерит
`ExecReload=/bin/kill -USR1`) дверь не содержит — она целиком опс-оверлей. Поэтому изменение —
опс-дропин, а не коммит в hermes-agent.

## Числа (критерий 4)
- сигнал SIGUSR1: 23:54:33 (GATEWAY TERMINATION, initiator=SIGUSR1, active_work=9, exit will be 75)
- остановка systemd: 00:10:49 (`Scheduled restart job, restart counter at 1`)
- новый pid: 00:11:12 (pid 3397672)
- дренаж: 23:54:33 → 00:10:49 ≈ 16 мин
- прерванные прогоны: минимум 5 (`Managed worker lost: EOFError`), из 9 активных 6 excluded
- чекпойнт подготовки: `profiles/01-orchestrator/checkpoints/pre-restart-20261208T234827/`
  (t_dab82cd5-wip.tar, t_779b7495-wip.tar) за ~6 мин до сигнала — НЕ `gw-restart-planned.py`
  (в maintenance-window-watch.log окна на 23:5x нет).
