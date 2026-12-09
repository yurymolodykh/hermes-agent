# t_c41db8b3 — Дверь согласования на рестарт шлюза: режим проверки заявки без блокировки автозапуска

**Статус: реализовано и проверено (красный/зелёный; живая служба НЕ тронута; дропин — только предложением).**

---

## Суть и решение

Дыра (t_a194aa9d): дверь согласования стоит ТОЛЬКО в `ExecReload`; пути `start`/`restart`/SIGUSR1
(`hermes gateway restart` → `os.kill(pid, SIGUSR1)` → exit 75 → `Restart=always` relaunch) гейт вообще
не исполняют. Предложенный в t_a194aa9d дропин (`--require-fresh-claim`) ПРИМЕНЯТЬ НЕЛЬЗЯ: флаг
не существует (гейт его не знает) и он требовал бы заявку на КАЖДОМ старте — заблокировал бы
автозапуск и аварийный подъём после падения.

**Правильная реализация** — в `ops/bin/code-activation-gate.py` добавлен явный режим `--check-start`
(дверь на путях СТАРТА юнита, вызывается из `ExecStartPre`). Режим различиет два случая.

## Как гейт отличает случаи (решение, обоснование)

Решение: **явный признак из `ExecStartPre`** — флаг `--require-claim` в той позиции, где старт
ЗАВЕДОМО плановый. Разбор:

| Старт | Вызов в ExecStartPre | Поведение гейта | rc |
|---|---|---|---|
| **Плановый вход** (активация кода, отдельный юнит) | `--check-start --require-claim` | заявка обязательна; без свежей заявки → отказ + след | 0 / **9** |
| **Аварийный подъём** (Restart=always после сбоя, автозапуск при входе) | `--check-start` (БЕЗ `--require-claim`) | старт РАЗРЕШЁН + след в journal + ledger «без заявки» + уведомление владельцу | **0** |
| Плановый reload | `--check-start` (живой юнит, ExecReload) | заявка есть → потреблена, разрешён | 0 |

**Обоснование** отказа vs. разрешения: автозапуск при входе и `Restart=always` после сбоя НЕ должны
блокироваться (иначе шлюз не поднимется сам после падения). Живой `ExecStartPre` использует
`--check-start` БЕЗ `--require-claim` — он ВСЕГДА возвращает 0 для незаявленного старта, но
оставляет наблюдаемый след (journal + ledger `claimed:false` + `notify_owner`). Строгий отказ
«плановый вход без заявки» выставляется явным `--require-claim` там, где старт подконтролен как
плановый (отдельный юнит плановой активации). Так и заявка обязательна для планового входа, и
автозапуск/подъём не блокируются. Это ЗАМЕНЯЕТ ошибочный `--require-fresh-claim`.

---

## Коды выхода (режим `--check-start`) — реальные прогоны на КОПИИ ledger/state

Контекст: `CODE_ACTIVATION_STATE_DIR` указывал на КОПИЮ в scratch (верность не трогала). Гейт
ни разу не падал на отсутствии/наличии заявки (критерий 1).

```
CASE A — плановый вход БЕЗ заявки (--check-start --require-claim):
  → code-activation-gate: ОТКАЗ — плановый вход без заявки (...)  ; RC_A= 9
CASE B — плановый вход СО свежей заявкой (--check-start --require-claim):
  → code-activation-gate: --check-start плановый вход, заявка принята  ; RC_B= 0
    ledger: {"mode":"check-start","case":"planned","claimed":true}   ; заявка потреблена
CASE C — аварийный подъём/автозапуск БЕЗ заявки (--check-start, НЕТ --require-claim):
  → code-activation-gate: --check-start аварийный подъём БЕЗ заявки … старт разрешён, след записан
  RC_C= 0  ; ledger: {"case":"emergency","claimed":false,"comment":"аварийный подъём/автозапуск без заявки"}
```

## Тесты (критерий 2 — красный/зелёный)

Проверено РЕАЛЬНЫМ прогоном `/usr/bin/python3 -m pytest` на копии гейта в worktree карточки.

**RED (текущий код, `orig/ops/bin/code-activation-gate.py`)**: `4 failed` — `argparse: error:
unrecognized arguments: --check-start` (текущий гейт не знает режим → все 4 теста падают).

**GREEN (с правкой)**: `9 passed` (4 новых `--check-start` + 5 исходных backward-compat) — чистый
`9 passed in 0.03s`.

Охват:
- `test_check_start_planned_without_claim_refuses` → плановый без заявки → rc=9, след в ledger;
- `test_check_start_planned_with_claim_allowed` → плановый с заявкой → rc=0, заявка потреблена;
- `test_check_start_emergency_without_claim_allows_and_traces` → аварийный → rc=0 + след «без заявки»;
- `test_check_start_emergency_never_runs_systemd_run` → `--check-start` никогда не вызывает systemd-run;
- 5 исходных тестов reload-пути — не сломаны.

## Автозапуск и Restart=always НЕ блокируются (критерий 3)

Доказательство: наш скрипт в `--check-start` без `--require-claim` ВСЕГДА возвращает 0 (CASE C).
systemd-семантика: `Restart=always` после сбоя и автозапуск при входе исполняют `ExecStartPre`
нового экземпляра; т.к. исполнитель возвращает 0 → старт продолжается. `systemd-analyze verify`
на копии юнита с новым дропином: **VERIFY_RC=0** (юнит валиден, `ExecStartPre` с `--check-start`
принят). Прогон гейта на копии ledger — выше (CASE C rc=0). → автозапуск/подъём не блокируются.

## Дропин живого юнита (критерий 2/критерий 4 — ПРЕДЛОЖЕНИЕ, НЕ применён)

Файл дропина — `work/dropin/hermes-gateway.service.d/51-activation-gate-checkstart.conf` (абс. путь
ниже). Дифф показан в отчёте и в файле. **НЕ применён**, `daemon-reload` НЕ делался.

## Критерий 4 — живой юнит НЕ изменён

`systemctl --user show hermes-gateway -p ExecStartPre -p ExecReload` ДО и ПОСЛЕ — ОДИНАКОВО:
`ExecStartPre` отсутствует, `ExecReload=/usr/bin/python3 …/ops/bin/code-activation-gate.py`.
Никакие правки в `~/.config/systemd/user/`, дропинов, `daemon-reload` не выполнялись.

## Файлы (абс. пути)

- `ops/bin/code-activation-gate.py` (правка — в работу положить в
  `/home/hermes/workspaces/01-orchestrator/ops/bin/code-activation-gate.py`)
- `worktree/card`:
  - `/home/hermes/.hermes/hermes-agent/.worktrees/t_c41db8b3/work/ops/bin/code-activation-gate.py` (правленый)
  - `/home/hermes/.hermes/hermes-agent/.worktrees/t_c41db8b3/work/orig/ops/bin/code-activation-gate.py` (исходный)
  - `/home/hermes/.hermes/hermes-agent/.worktrees/t_c41db8b3/work/test_check_start_gate.py` (новые тесты `--check-start`)
  - `/home/hermes/.hermes/hermes-agent/.worktrees/t_c41db8b3/work/test_backward_compat.py` (исходный набор)
  - `/home/hermes/.hermes/hermes-agent/.worktrees/t_c41db8b3/work/dropin/hermes-gateway.service.d/51-activation-gate-checkstart.conf`
  - `/home/hermes/.hermes/hermes-agent/.worktrees/t_c41db8b3/work/verify/hermes-gateway.service` (копия юнита для verify)
  - дифф: `/home/hermes/.hermes/hermes-agent/.worktrees/t_c41db8b3/work/code-activation-gate.patch`
