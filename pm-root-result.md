# pm-root-result.md — Причина выбора ночной установки без завершённого окружения зависимостей

Карточка: `t_bb7c9f5a` · Домен: 02-hermes-platform · Дата: 18.12.2026
Объект: ночной инцидент 18.12 02:03–02:13 МСК — шлюз переключён на установку без завершённого окружения.

---

## 1. Резюме (вердикт)

Ночную установку **без завершённого зависимостей окружения** выбрал переход **`owner-activation: f0bc35952f80->ee336c59aeb3`**, инициированный карточкой **`t_99681bdc`** (исполнитель — профиль `02-hermes-platform`). Переход выполнен через штатную цепочку `activate-code.sh` → `code-activation-gate.py` → `gw-restart-planned.py` (заявка записана и потреблена в `02:04:20 МСК`). `activate-code.sh` рассуждает только о **коде** (сравнивает `git rev-parse HEAD` на диске против commit из `/api/health`), но **не** проверяет `committed_environment_ok()` для целевого поколения `ac676d67` перед перезаписью юнита/запуском. Поколение `ac676d67` (commit `ee336c59aeb3`, фикс `_profiles_root_for`, карточка `t_cba2878b`) было поставлено в live-install, но его committed dependency environment на момент активации отсутствовал → старт выдал `no dependency environment is committed for this install; run 'hermes pm repair'` и вышел **78/CONFIG**.

Три разные причины не смешиваются:
1. **Инициатор остановки** — плановая активация кода (не крэш, не ночной крон 05:30): `planned-activation`, SIGTERM → main pid 3777966 в 02:04:20.
2. **Дефект кавычек** — строки 23–24 юнита `ExecStop`/`ExecStopPost` (`gateway.systemd_stop_mark`, `gateway.cgroup_cleanup`): `Unbalanced quoting, ignoring` (журнал 02:03:29); systemd их отбросил → «Current command vanished from the unit file, execution of the command list won't be resumed». Это вторичный дефект форматирования unit, **отдельный** от отсутствия окружения.
3. **Выход 78/CONFIG** — отсутствие committed dependency environment у поколения `ac676d67` (см. п. 3).

---

## 2. Временная цепочка (18.12 МСК)

| Время | Событие | Локатор |
|---|---|---|
| 00:35:07 | Монитор `ops-code-activate` видит расхождение `disk_sha=ee336c59aeb3` vs `live_sha=f0bc35952f80`, режим notify-only | `ops/logs/code-activate.jsonl:10769-10771` |
| 02:03:29 | systemd: строки 23–24 юнита — `Unbalanced quoting, ignoring` (ExecStop/ExecStopPost) + «execution of the command list won't be resumed» | `journalctl --user -u hermes-gateway.service` 02:03:29 |
| 02:04:20 | Заявка активации записана (`by: hermes`, pid 3951486, token `af34bc…`) | ledger `ops/state/code-activation-ledger.jsonl` стр. 1049 |
| 02:04:20 | `code-activation-gate`: запрос поставлен `unit=hermes-gw-restart-planned`, `reason=owner-activation: f0bc35952f80->ee336c59aeb3 (t_99681bdc: activate gen ac676d67 (_profiles_root_for fix) …)`; window открыто, `old_pid=3777966`, `code_sha(from=health)=f0bc35952f80`, `disk_sha(at=request)=ee336c59aeb3` | journal 02:04:20; `gw-restart-planned.py` |
| 02:04:20–02:12 | SIGTERM → main 3777966; дренаж (kanban gate 02:11:21, drain timeout 02:12:21) | journal 02:04:20–02:12:33 |
| 02:12:34 | Main exited `status=1/FAILURE`; `hermes[3955737]: no dependency environment is committed … pm repair` | journal 02:12:34; ledger `gw-restart-ledger.jsonl` стр. 2010 |
| 02:12:39 | `emergent-unclaimed` start, restart_counter=2 | ledger стр. 2011 |
| 02:12:41 | **`exit status=78/CONFIG`** (`no dependency environment is committed`) — `RestartPreventExitStatus=78` → systemd не перезапускает | journal 02:12:41; ledger стр. 2012 |
| 02:14:36 | `pm-repair-guard` фиксирует «no dependency environment», health=unhealthy (1 попытка) | `~/.hermes/pm-repair-guard.state.json` |
| 12:38 | Инцидент закрыт (стена managed-worker-path-trust 31442b2b79, шлюз поднят, MainPID 216109) — вне рамок этой карточки | `systemctl --user status hermes-gateway` |

---

## 3. Различение трёх причин

### 3.1 Инициатор остановки → `planned-activation` (не крэш)
- Журнал: `02:04:20 … GATEWAY TERMINATION: initiator=external signal (SIGTERM/SIGINT) reason=stop requested (shutdown)`.
- Ledger restart: `{"ts":"2026-12-18T02:04:20","event":"stop","initiator":"planned-activation","evidence":"… Sent signal SIGTERM to main process 3777966 … on client request."}` (стр. 2009).
- Причина — заявка карточки `t_99681bdc` через `activate-code.sh` (это штатная «ЕДИНСТВЕННАЯ команда владельца „активировать код"», `ops/bin/activate-code.sh`). Ночной крон 05:30 (`hermes-nightly-restart`) к 02:04 отношения не имеет (его следующее срабатывание — 05:30), это не «аварийный подъём» и не SIGUSR1-вне-двери.

### 3.2 Дефект кавычек (строки 23–24 юнита, 02:03:29)
`/home/hermes/.config/systemd/user/hermes-gateway.service`:
```
23: ExecStop="-<path>/workspace/.hermes/bin/hermes" "--run-module" "gateway.systemd_stop_mark"
24: ExecStopPost="-<path>/workspace/.hermes/bin/hermes" "--run-module" "gateway.cgroup_cleanup"
```
systemd: `Unbalanced quoting, ignoring: …` (обе строки) → команды прекращения выпали из списка. Это **не** причина exit 78 и **не** причина остановки; это отдельный дефект записи unit, из-за которого `gateway.systemd_stop_mark`/`cgroup_cleanup` не выполнялись штатно (сообщение «нет окружения» на 02:12:34/41 печатает сам launcher, а не эти команды).

### 3.3 Выход 78/CONFIG — отсутствие committed dependency environment
- Сообщение «no dependency environment is committed for this install; run `hermes pm repair`» — из `pm/environments.py` (`committed_environment_ok`, стр. 416–456; `NoCommittedEnvironment`, стр. 553–568).
- Поколение `ac676d67` (`environments/ac676d67063fa1fb2bba566dc324206872b612a0/`, создано 00:39) имело `venv` **симлинком** на `424523e6/venv` и `workspace` без собственного committed venv; на момент 02:04 этот venv-путь не был доступен → preflight вернул False.
- `RestartPreventExitStatus=78` → systemd **не** зацикливался (в отличие от крэш-случая 15.12 с 976 повторами); guard задокументирован в `ops/README.md:78-107`.

---

## 4. Точка, где невалидная установка стала кандидатом на запуск

**Точка: решение `activate-code.sh` (и вызывающего его `gw-restart-planned.py`) активировать код `ee336c59aeb3` без preflight `committed_environment_ok()` для целевого поколения.**

- `activate-code.sh` (строки 71–72) строит причину только из кода: `reason = f"owner-activation: {live[:12]}->{disk[:12]}"`, `disk = git rev-parse HEAD` дерева `/home/hermes/.hermes/hermes-agent`; сверка по `/api/health` commit. Проверки, что у поколения этого кода закоммичено окружение (`pm/environments.py:416`), здесь нет.
- `gw-restart-planned.py` в 02:04:20: `code_sha(from=health)=f0bc35952f80`, `disk_sha(at=request)=ee336c59aeb3` — переводит runtime-workspace на поколение `ac676d67` и просит рестарт. Дверь согласования (`code-activation-gate.py`) пропускает по свежей заявке `owner-activation` (механизм санкции владельца), но **она проверяет только валидность заявки, не готовность окружения**.
- В результате поколение без committed venv стало кандидатом на запуск; недостающий первоисточник — **подтверждение «окружение поколения ac676d67 закоммичено» на этапе постановки заявки активации** (отсутствует вызов `committed_environment_ok` в пути активации).

**Недостающий первоисточник (если требуется назвать):** в цепочке активации (`activate-code.sh` / `gw-restart-planned.py`) нет чтения факта закоммиченного окружения поколения-цели перед перезаписью юнита; `committed_environment_ok(…)` существует как предлётная проверка в `pm/environments.py`, но в опс-пути активации она не задействована.

---

## 5. Воспроизводимый сценарий для инженера (на изолированной копии)

Условие: изолированный test-home (`HERMES_HOME=<tmp>`, свой `config.yaml`, свой store `installs/`), никаких правок в живой системе.

1. Подготовить поколение БЕЗ закоммиченного окружения: создать `installs/TEST/environments/GEN/workspace` (рабочее дерево кода на коммите-цели) и положить `venv` **симлинком** на ещё не созданный `installs/TEST/environments/GEN2/venv` (GEN2 создать позже); `facts.json` указать `packages.venv.environment=…/GEN/venv`.
2. Написать заявку `code-activation-request.json` вида `{"requested_at": now, "reason":"owner-activation: OLD->NEW (test)", "token":"…"}` и вызвать gate: `CODE_ACTIVATION_DRY=1 python ops/bin/code-activation-gate.py --check-start` → заявка потребляется, `case=planned`, rc=0 (дверь не знает про окружение).
3. Запустить `gw-restart-planned.py --dry-run … --reason '…'` на копии unit (без `--apply`): план перевода на поколение `NEW` строится и рестарт запрашивается → поколение без committed venv становится кандидатом на запуск (наблюдаемо: preflight `pm.environments.committed_environment_ok(installs/TEST)` возвращает `(False, "no dependency environment is committed …")`, но активатор rc должен был стать ненулевым — текущее поведение возвращает 0).
4. Ожидаемый дефект (красный на копии): рестарт уходит в старт без окружения → launcher печатает `no dependency environment is committed … run 'hermes pm repair'` и exit 78. Зелёный фикс-ориентир: перед переводом вызывать `committed_environment_ok(installs/TEST)` и отклонять активацию с объяснением, если цель не закоммичена.

Воспроизводимый артефакт-стенд на копии уже практиковался (смотри `FINDINGS-t_a194aa9d.md`, `verify_fix_on_copy.py` в этом worktree — тот же приём изолированного test-home и `systemd-analyze verify` на копии unit).

---

## 6. Локаторы (сводно)

- Журнал службы: `journalctl --user -u hermes-gateway.service --since "2026-12-18 02:00:00" --until "2026-12-18 02:13:10"`.
- Реестр активаций: `…/ops/state/code-activation-ledger.jsonl` (стр. 1049, 1050, 1053).
- Реестр рестартов: `…/ops/state/gw-restart-ledger.jsonl` (стр. 2009–2012).
- Лог монитора кода: `…/ops/logs/code-activate.jsonl` (стр. 10769–10771).
- Юнит: `/home/hermes/.config/systemd/user/hermes-gateway.service` (строки 23–24 — кавычки; стр. 19 — `RestartPreventExitStatus=78`).
- Код: `pm/environments.py:416-456` (`committed_environment_ok`), `:553-568` (`NoCommittedEnvironment`); `ops/bin/activate-code.sh:71-72` (только кодовая сверка); `ops/bin/code-activation-gate.py`.
- Install: `/home/hermes/.hermes/installs/019d0d114d22b7e6/environments/ac676d67063fa1fb2bba566dc324206872b612a0/` (venv → symlink на 424523e6).
- Карточка-инициатор: `t_99681bdc` (активация `_profiles_root_for`, фикс t_cba2878b); зависимая карточка-код: `t_cba2878b`.
- Состояние guard: `~/.hermes/pm-repair-guard.state.json`.

## 7. Статусы
- Подтверждённый факт: переход и его инициатор — подтверждено ledger+journal (3 независимых реестра сходятся).
- Вывод: «activate-code не проверяет committed_environment_ok» — подтверждено чтением `activate-code.sh` (нет вызова preflight) + предлётной семантикой `pm/environments.py:416`.
- Гипотеза → оформлена как воспроизводимый сценарий (п. 5), т.к. живой запуск пути активации не выполняется (не нарушаем живую службу/своп).
- Кавычки на стр. 23–24 — прямое содержимое текущего unit (подтверждено чтением файла).
