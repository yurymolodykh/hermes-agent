<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `3285` (pid 307398), шаг: `81`, начат: 2026-12-05 22:22:24
- последний завершённый шаг: 2026-12-05 22:43:38 — `kanban_complete`
- продолжение с: `шаг 81 прогона 3285`
- дерево: 5 изменённых/новых путей (незакоммичено)
- обновлено: 2026-12-05 22:43:38 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

# PROGRESS — t_ba9f4ba6: Шлюз: убрать повторный разбор конфигурации из тика уборки (139 мс × профили)

## Статус: РЕАЛИЗОВАНО, тесты зелёные (песочница), дифф в worktree.

## Суть
Тик уборки шлюза `_drain_restart_safe_cron_deliveries` (gateway/run.py) за каждый обслуживаемый
профиль вызывает `scheduler_preflight._primary_profile_routes_for_current_home()` →
`read_yaml_layers(primary_home)` → `read_config_doc` → `fast_safe_load` — полный разбор YAML на каждый
профиль на каждый тик (базис: 139 мс на 41 998 байт / 1721 строку; парк обслуживаемых профилей 43 →
десятки разборов на тик). Все профили дренажа читают ОДИН primary home.

## Правка
`gateway/config_loader.py`: кэш разобранного RAW user-слоя `_YAML_LAYERS_CACHE`, ключ =
`(os.fspath(config_path), file_cache_version)` = (нормализованная строка пути + mtime/size/inode/ctime +
racy-диджест), без разыменования путей на обращение. `_expand_env_vars` + `apply_managed_overlay`
применяются на свежей копии — кэш не отдаёт разделяемый мутируемый объект. Счётчик полных разборов
`read_yaml_layer_parse_count()`/`reset_yaml_layer_parse_count()` + `invalidate_yaml_layers_cache()`.

## Тесты
`tests/gateway/test_config_loader_yaml_cache.py` (5): прогрев→0 доп. разборов на 20 чтениях;
правка→реразбор+новое значение; рабочее множество = слои, не профили; разные home = разные слои;
приватность возвращаемого dict.
- test_config.py + test_config_loader_yaml_cache.py → 106 passed
- test_preflight_managed_routes.py + test_session_client_env.py — пред-существующие падения в песочнице
  (RemoteBackend HERMES_CONFIG_INSTANCE_ID утечка при запуске ПОСЛЕ test_config_backend в одном процессе;
  падают и БЕЗ правки — проверено). С правкой изолированно test_session_client_env.py → 13 passed.
- ruff check gateway/config_loader.py + test_config_loader_yaml_cache.py → All checks passed.

## Замер (песочница, малый конфиг)
- 20 чтений `read_yaml_layers`: раньше 8.5 мс → с кэшем 1.9 мс (1 разбор всего).
- прогрев → ещё 20 чтений: 0 дополнительных разборов (счётчик).
- правка v1→v2→v3: реразбор на след. чтении, значение видно (кр.2).

## Следующий шаг / состояние на завершение
- Дифф в worktree (card-tree-guard блокирует запись в общий .git; gitdir ворктри =
  `/home/hermes/.hermes/hermes-agent/.git/worktrees/t_ba9f4ba6` — ПОД ОБЩИМ .git, вне ACL воркера).
- **Публикация ЗАБЛОКИРОВАНА картой card-publish-gate**: требует коммит правки в ветку. Воркер НЕ МОЖЕТ
  коммитить — ACL запрещает запись в общий `.git` (проверено: touch по gitdir → Отказано в доступе,
  hermes_acl). Коммит/слияние/публикация — за воркером ops-слияния/оркестратором:
  `ops-card-merge.py --task t_ba9f4ba6`. Воркер оставляет отчёт в worktree и блокирует capability.
- Отчёт `card1-result.md` ГОТОВ в worktree (probe: 20 тиков × 43 профиля = 89,00 мс, полных разборов = 1;
  рабочее множество = 1; инвалидация видит 'CHANGED'). 5 тестов кэша = passed, test_config.py = 93 passed,
  ruff — passed. Прямой записи в `/home/hermes/.hermes/durable/...` у воркера НЕТ (ACL) — оркестратор
  размещает отчёт по `durable/desktop-ui-latency-20261205/card1-result.md` при слиянии.
- ЖИВОЙ тик до/после + действует ли в работающем шлюзе (pid 294871, старт 22:15 из main, без кэша) —
  manual_review после слияния (в песочнице ~/.hermes/profiles недоступен, 43-профильный замер NPR).
