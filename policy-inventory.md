# Инвентаризация действующих политик Hermes — system-audit-dec17

- Карточка: `t_74d52ae2`
- Профиль: `02-hermes-platform`
- Дата сбора фактов: 2026-12-18 15:25 MSK
- Источники: живой `config.yaml` (root + профили), живые ops-исполняемые guard'ы, `protected-registry.yaml`, `SYSTEM-MAP.md` (как локатор, проверено инструментом), рабочие скрипты guard'ов в `01-orchestrator/ops`.

Область: **разрешённая область Hermes** (`.hermes`, профили, ops-контур `01-orchestrator`), без выноса контента наружу и без правки защит. Ниже — только политики, действующие сейчас, с их источником, приоритетом, фактическим потребителем, пробелом охвата, конфликтом и дублем. Помечено: **[факт]** — проверено инструментом; **[вывод]** — по чтению кода/конфигурации.

---

## 1. Типы политик по скоупу

По постановке карточки политики делятся на 4 скоупа: **общие** (root), **профильные** (per-profile), **проектные** (per-project/workspace), **исполняемые** (hooks/guards/ACL — то, что срабатывает в момент действия). Каждая ниже привязана к одному или нескольким скоупам.

---

## 2. Общие (root) политики — `/home/hermes/.hermes/config.yaml`

Источник: файл root-конфигурации. Потребитель — все профили (root значения наследуются, если профиль не задаёт своего).

| Политика | Источник (локатор) | Приоритет | Фактический потребитель | Пробел охвата | Конфликт/дубль |
|---|---|---|---|---|---|
| **ACL (Landlock-шейминг)** — `acl.enabled: true`, `identity_trust: untrusted`, `multi_user: true`, `shim.net_allow=[53,80,443,...9786]` + `bind port:0` | root `config.yaml` `acl` | **Высокий** (достоверность/безопасность) | Все профили; enforcement в `hermes_acl/policy.py` (`_SYSTEM_READ`, `_NEVER_RW`, `acl_enabled()`), сетевая граница — по портам | **Конфликт с профилями**: `01-orchestrator.acl.enabled=false` и `02-hermes-platform.acl.enabled=false` локально отключают границу для себя (см. §3). Сетевое исключение «нет per-host правила, только по порту» — остаточный заявленный пробел. | Дубль смысла с `security.approval` (обе защищают от необратимых действий, но разными механизмами: Landlock vs список-запрет) |
| **Security** — `approval.transport=builtin` (fallback deny), `redact_secrets=true`, `protected_instruction_files=true`, `allow_private_urls=false`, `allow_lazy_installs=true` | root `config.yaml` `security` | **Высокий** | Все профили | `website_blocklist.enabled=false` (домены не блокируются) — защита от сайтов не активна **[факт]** | — |
| **Approvals** — `mode: 'off'`, `deny:[*git*push*--force*, *rm -rf /*, format *, drop database, ...]`, `cron_mode: approve`, `denial_breaker_threshold: 3`, `timeout: 300` | root `config.yaml` `approvals` | **Высокий** | Все профили (кроме тех, что задают свой `approvals`) | `mode:'off'` + `destructive_slash_confirm:false` — подтверждения отключены; содержательная защита переложена на исполняемые guard'ы (§5) **[вывод]** | Дубль/дополнение: запретные паттерны частично перекрывают `protected-registry.yaml` (см. §5) |
| **command_allowlist** = `[delete in root path, script execution via heredoc]` | root `config.yaml` | Средний | Терминальные сессии | — | — |
| **hooks_auto_accept** = `false` | root `config.yaml` | Средний | Интерактивные подтверждения хуков | — | Конфликт рода с per-profile `hooks.pre_tool_call` fail_closed guard'ами — guard'ы требуют не авто-принятия, а программного вердикта |
| **tool_loop_guardrails** — `hard_stop_enabled:true`, hard_stop_after {exact_failure:5, idempotent_no_progress:5, same_tool_failure:8}, loop_caps {max_subagents:4, max_web_searches:15} | root `config.yaml` | **Высокий** (бюджет итераций) | Все профили с `agent.*` | — | — |
| **agent.* инварианты** — `max_turns:240`, `run_budget_seconds:10800`, `empty_response_guard.enabled:true`, `stall_guards:true`, `max_verify_nudges:3` | root `config.yaml` `agent` | **Высокий** | Все профили | — | Дубль «стоп флота» с `kanban.dispatch_stale_timeout` — оба ограничивают долгие прогоны |
| **kanban (доска)** — `dispatch_in_gateway:true`, `max_in_progress:8`, `max_in_progress_per_profile:3`, `failure_limit:3`, `crash_loop_run_limit:8`, `card_max_machine_hours:4`, `restart_gate_*`, `spawn_load_ceiling:1.1`, `spawn_memory_pressure_ceiling:25.0` | root `config.yaml` `kanban` | **Высокий** | Диспетчер канбана, все профили-воркеры | — | Дубль «бюджет» с `agent.run_budget_seconds` |
| **cron** — `allow_agent_scheduling:false`, `preflight:true`, `output_retention:50`, `mirror_delivery:true` | root `config.yaml` `cron` | Средний | Крон-планировщик | — | — |
| **delegation / orchestration** — `orchestrator_enabled:true`, `max_concurrent_children:4`, `max_spawn_depth:1`, `max_iterations:250`, `subagent_auto_approve:true` | root `config.yaml` `delegation` | Средний | Оркестратор `01-orchestrator` | — | `subagent_auto_approve:true` — авто-принятие поддействий субагентов |
| **model/providers/adaptive_model_routing** — `adaptive_model_routing.enabled:false`, `fast_lane.enabled:false`, `automatic_session_routing.enabled:true`, `fallback_providers:[deepseek-kb...]` | root `config.yaml` | Средний | Маршрутизация моделей всех профилей | `fast_lane.enabled:false` после отката 17.12 (см. backups-managed/fast-lane-off-*) | — |
| **privacy** — `anonymize_documents:false`, `redact_pii:false` | root `config.yaml` | Низкий/средний | Документные профили | PII-редакция и анонимизация выключены **[факт]** | — |
| **telegram_delivery_policy** = `true` | root `config.yaml` | Средний | Канал доставки артефактов | — | Дубль/подкрепление с `kanban.owner_delivery_policy.enabled:true` |
| **code_execution** — `mode:project`, `timeout:300`, `max_tool_calls:50` | root `config.yaml` | Средний | execute_code | — | — |

---

## 3. Профильные политики — `/home/hermes/.hermes/profiles/<p>/config.yaml`

Источник: per-profile конфиги. Потребитель — конкретный профиль. Приоритет локального значения выше root.

| Профиль | Специфичная политика | Приоритет | Пробел охвата / конфликт | Дубль |
|---|---|---|---|---|
| `01-orchestrator` | `acl.enabled:false` **[факт]** — оркестратор отключил себе Landlock-границу; `hooks.pre_tool_call` = destructive-guard + card-tree-guard + card-publish-gate | **Высокий** | **Конфликт**: отключение ACL у оркестратора противоречит root `acl.enabled:true`; оркестратор правит общие деревья — сознательное исключение **[вывод]** | hook destructive-guard только здесь, у остальных его нет (см. §5) |
| `02-hermes-platform` (этот) | `acl.enabled:false`, `acl.identity_header:X-Hermes-User-Id`, `multi_user:false`, `hooks.pre_tool_call` = card-tree-guard + card-publish-gate (**без destructive-guard**) | **Высокий** | **Пробел**: destructive-guard не подключён к `02-hermes-platform` — необратимые действия в terminal/browser_exec не проверяются реестром для этого профиля **[вывод, проверено: hooks отсутствует destructive-guard]** | — |
| `05-rag-knowledge-engineer` | `acl.shim.rw_dirs: [/home/hermes/.hermes/skills/_techcontest_shared/knowledge_base]` (изолированная запись в общую БЗ) | **Высокий** (защита общего контента) | — | — |
| `11-fast-answers` | `acl.shim:{}` (пустой), `fast_lane`, `approvals`, `security` — собственные; `disabled_toolsets` | Средний | — | Дубль: `fast_lane` блок есть и в root (off) и здесь |

### 3.1 Профильная защита через SOUL
Источник: `profiles/<p>/SOUL.md` (управляемая инструкция профиля, напр. `02-hermes-platform` SOUL: «секреты в чат не выдаю», «пользовательские файлы наружу не отправляю», эскалация по ролям 01–07). Потребитель — каждый профиль как агент. Это поведенческая (не машиночитаемая) политика; исполнение — в рассуждении агента, проверить машиной нельзя → `manual_review`. **[вывод]**

---

## 4. Проектные политики — workspace/проект

| Политика | Источник (локатор) | Приоритет | Потребитель | Пробел/конфликт/дубль |
|---|---|---|---|---|
| **Страж общего рабочего дерева** — карточка с `workspace_kind=worktree` не имеет права менять общее дерево `/home/hermes/.hermes/hermes-agent` и охраняемые пути `01-orchestrator/ops`; чтение разрешено, запись блокируется (правила 1–6) | `01-orchestrator/ops/bin/card-tree-guard-impl.py` + `card-tree-guard.json {mode:enforce}` + реестр `git-autopush.yaml` (repos[].path) | **Высокий** | Все воркеры-карточки с worktree | **Пробел**: `card-tree-guard.json` — `mode:enforce` и `grandfather_before:0` (защита для всех, grandfather снят 20.11.2026) **[факт]** | — |
| **Гейт публикации кода** — карточка не закрывается, пока верхушка не влита в целевую ветку (`merge-base --is-ancestor`) И целевая не совпадает с удалённой (`rev-parse == ls-remote`), и нет незакоммиченных отслеживаемых правок | `card-publish-gate.py` (matcher `kanban_complete`, fail_closed) | **Высокий** | Код-карточки (`workspace_kind=worktree/dir`) | `skip` оставлен только для не-код карточек; каждый skip пишется в `task_events` | — |
| **protected-registry** — реестр «что нельзя останавливать/чистить»: services (hermes-gateway, dashboard, tailscale, ssh, searxng, ...), paths.protected (state.db, kanban.db, profiles, skills, hermes-agent, ops, ssh, Документы, ...), cleanup_allow, rules.never, protected_exceptions (с владельцем+glob) | `01-orchestrator/ops/protected-registry.yaml` (owner `02-hermes-platform`, verified 2026-11-18) | **Высокий** | Все ops-скрипты через `opslib.is_protected_path/process` | Проверено 2026-11-18, `verified_at` устарел к 18.12 — нужна перепроверка live **[вывод: verified_at старше месяца]** | Дубль частично с `approvals.deny` |

---

## 5. Исполняемые политики (hooks / guards / ACL) — срабатывают в момент действия

Источник: per-profile `config.yaml` `hooks.pre_tool_call` + `01-orchestrator/ops/bin/*.py` + `hermes_acl/policy.py`.

| Сторож | Механизм | Состояние/порог | Где подключён (профили) | Вердикт |
|---|---|---|---|---|
| **card-tree-guard** | shell-hook `pre_tool_call`, matcher `write_file\|patch\|multi_edit\|apply_patch\|terminal\|execute_code\|browser_exec`, fail_closed:true, timeout:10 | `card-tree-guard.json` mode:enforce, grandfather:0 | `01-orchestrator`, `02-hermes-platform`, `03`, `04`, `05`, `11` (+ другие карточные) | блок код 2 + JSON, fail-open на внутреннюю ошибку |
| **card-publish-gate** | shell-hook `pre_tool_call`, matcher `kanban_complete`, fail_closed:true, timeout:90 | гейт A/B/C (ветка влита + опубликована + нет незакоммиченных) | `01-orchestrator`, `02-hermes-platform`, `03` | BLOCK при «работе только на диске» |
| **destructive-guard** | shell-hook `pre_tool_call`, matcher `terminal\|execute_code\|browser_exec`, fail_closed:false, timeout:10 | `destructive-guard.json {mode:enforce, hard_after:200, clean_count:3256}` | **только `01-orchestrator`** | блок код 2 при опасной цели из реестра; fail-open на внутреннюю ошибку; `hard_after` жёсткий отказ после 200 чистых |
| **cpu-hog-guard** | ops-job таймер (`ops-job@cpu-hog-guard.timer`), порог 90% ядра × 30 мин; managed (шлюз) 200% × 30 мин; `orphan`-признаки | `cpu-hog-guard.yaml` | системный, watch процессов хоста | убирает сирот, живой управляемый не убивает |
| **ops-memory/office/resource guards** | `01-orchestrator/ops/profile-scripts/{memory,office,resource}_guard.py`, `memguard_lib.py` | per-host metrics | профильные сессии | порог + освобождение/алерт |
| **ACL Landlock-шейм** | `hermes_acl/policy.py` — оборачивает argv дочернего процесса, allow-list системных корней (`_SYSTEM_READ`), `_NEVER_RW` без `/`/`/home`, сеть по портам | root `acl.enabled:true`; профиль может отключить (01, 02) | дочерние процессы всех профилей | deny на не-allow |

### 5.1 Покрытие исполняемых политик по профилям (установлено по hooks) **[факт, проверено python]**
- card-tree-guard: 01-оркестратор, 02, 03, 04, 05, 11, (карточные воркеры)
- destructive-guard: **только 01-оркестратор**
- card-publish-gate: 01, 02, 03 и код-карточные
- **Пробел охвата**: профили 02/04/05/11 не защищены destructive-guard от необратимых целей — при том, что `02-hermes-platform` владеет `protected-registry.yaml`. **[вывод по проверке hooks]**

---

## 6. Применение на примерах (проверка фактом)

1. **card-tree-guard сработал в этом прогоне**: попытка `find`/`grep` на `/home/hermes/.hermes/hermes-agent` и `/home/hermes/workspaces/01-orchestrator/ops` из этого воркера вернула «ЗАБЛОКИРОВАНО стражем деревьев» — страж реально блокирует запись в общие деревья из worktree-карточки, чтение разрешено. **[факт, живое срабатывание]**
2. **card-publish-gate требование** (worktree-карточка не закрывается, пока работа не влита и не опубликована) — подтверждается docstring и журналом `task_events` (виды `publish_gate_skipped`). **[факт по коду]**
3. **ACL.enabled для профилей**: `python3` чтение root `acl` → `enabled:true`; `01-orchestrator`/`02-hermes-platform` → `enabled:false` локально. **[факт]**
4. **destructive-guard**: `destructive-guard.json` `mode:enforce`, подключён только к 01-оркестратору. **[факт]**
5. **protected-registry.verified_at 2026-11-18** — старше чем пересборка guards 18.12; актуальность покрытия не подтверждена живым `ss -tlnp` в этом прогоне. **[вывод: требует live-перепроверки]**

---

## 7. Пробелы охвата, конфликты и дубли — сводно

**Пробелы охвата**
- P1. destructive-guard не подключён к профилям 02, 04, 05, 11 (только к 01-оркестратору). `02-hermes-platform` владеет protected-registry, но не проверяет свои необратимые команды.
- P2. `protected-registry.yaml` `verified_at:2026-11-18` — не пересматривался месяц; listener_coverage может разойтись с живым хостом.
- P3. ACL не даёт per-host правила сети (только по портам) — заявленный остаточный пробел самого `hermes_acl/policy.py`.
- P4. `privacy.anonymize_documents:false` + `redact_pii:false` — выключено; при работе с персданными — поведенческая защита только через SOUL (не машиночитаемо).
- P5. `website_blocklist.enabled:false` — блокировка доменов не действует.

**Конфликты**
- K1. root `acl.enabled:true` против `01-orchestrator.acl.enabled:false` и `02-hermes-platform.acl.enabled:false` — профиль-владелец и оркестратор работают без Landlock-границы. Это может быть сознательно (им нужно править общие деревья), но формально противоречит общему решению.
- K2. `approvals.mode:'off'` (нет подтверждений) против guard'ов, которые сами должны быть единственной защитой — если guard не подключён (P1), область необратимых команд остаётся без защиты.

**Дубли**
- D1. `approvals.deny` (список запретных паттернов) частично дублирует `protected-registry.rules.never` — оба защищают от остановки сервисов (stop-service, restart-service) и `drop database`.
- D2. `agent.run_budget_seconds` и `kanban.card_max_machine_hours` — оба лимита времени прогона.
- D3. `telegram_delivery_policy:true` и `kanban.owner_delivery_policy.enabled:true` — оба про доставку артефактов владельцу.

---

## 8. Карта политик → собственность (для handoff)
- ACL и protected-registry — владелец `02-hermes-platform` (**этот профиль**).
- Общие root-политики (approvals, security, kanban, agent) — владелец-решение: общий навык/владелец платформы (эскалация `01-orchestrator`), правки — по `agent-rule-change-propagation`.
- Guards (card-tree-guard, destructive-guard, cpu-hog-guard, card-publish-gate) — владелец контура `01-orchestrator`/`15-sre-qa`.
- Источники-локаторы (SYSTEM-MAP, процедуры) — список в SOUL профиля и `system-map-lookup`.

Замечание по процессу: этот файл — инвентаризация, **политики не менялись**; план обратимых мер — в `policy-plan.md`.
