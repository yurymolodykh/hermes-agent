## Сдано: ветка `fix/acl-resolve-2026-12-02` @ `c4a8ba741f5`

Дерево: `/home/hermes/.hermes/hermes-agent/.worktrees/t_96f623ee` (worktree карточки; общее дерево не трогал).

### Настоящая причина (уточняет текст карточки)
`hermes_cli/config_effective.load_user_config_effective` отдавал замороженный снимок воркера для **любого** `config_path`. Поэтому `_deployment_flag`, читая корневой `config.yaml`, получал не файл, а снимок — а снимок собран из слитого конфига и всегда несёт shipped `acl.enabled: false`. Проверено на фактическом снимке этой сессии из `state_meta gateway.local_policy.v1:<sid>` (30 348 байт, ключа `acl` нет): до правки `user_layer=None / scope=False / policy=False`, после — `None / True / True`. То есть одной правки `_user_layer_flag` не хватало.

### Что изменено
1. `hermes_cli/config_effective.py` — явный `config_path` уважается и при связанном снимке (снимок — слой своего процесса, а не «любой файл»); путь без аргумента по-прежнему отдаёт снимок.
2. `hermes_acl_scope._user_layer_flag` — только для `acl.enabled`/`acl.multi_user`: значение, пришедшее из снимка и равное `DEFAULT_CONFIG`, не считается явным выбором; решает реальный файл профиля, молчит → `None` (наследовать корень). Прочие чтения конфига не тронуты.
3. `hermes_acl/policy.py` — `wrap_argv(..., spec_out=...)` отдаёт путь spec; новый `denial_hint()`.
4. `tools/environments/local.py` — `_run_bash` запоминает spec на процессе, `_wait_for_process` дописывает `hermes_acl: <path> вне политики (acl.enabled=true, spec=<файл>)`. Коды выхода не изменены.

### Проверки (мои прогоны)
- `tests/hermes_acl/ tests/hermes_cli/test_acl_enabled_inheritance.py tests/hermes_cli/test_config_effective.py` → **134 passed**.
- Новый `tests/hermes_acl/test_worker_boundary_resolve.py` (12 тестов) — на ревизии `5ca3129a32e` (до правки) **9 падают** (2 — про наследование `acl.enabled`, 7 — `TestDenialHint`: `denial_hint` на базе ещё нет), после — зелено. Краснота на базе доказана подменой файлов из git, не на словах.
- Живая проверка в managed worker (привязка фактического снимка): `acl_enabled: True`, `grep NoNewPrivs /proc/self/status` → `NoNewPrivs: 1`, `head -1 ~/.hermes/SYSTEM-MAP.md` → `Отказано в доступе` + `hermes_acl: /home/hermes/.hermes/SYSTEM-MAP.md вне политики (acl.enabled=true, spec=…/hermes-acl-spec-*.txt)`, rc остался 1; `ls -l ~/.hermes` — тот же шаблон.

### Карта системы
`topics/runtime.md`: пометка «известный дефект» снята, описано исправление и механизм отказа. `build_map.py --write` затем `--check` → **rc=0**.

### Остаётся
- `tests/hermes_cli/test_worker_first_always_grant.py` — 8 падений «file I/O against the REAL hermes home»; **воспроизводятся и на базовой ревизии** (артефакт worktree: `.git/worktrees/...`), к правке не относятся.
- Слияние в общую ветку — за оркестратором (как и указано в карточке).
- Живой корневой `acl.enabled` не трогал.