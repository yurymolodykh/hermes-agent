<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `3169` (pid 2923154), шаг: `216`, начат: 2026-12-05 13:49:11
- последний завершённый шаг: 2026-12-05 13:59:21 — `terminal`
- продолжение с: `шаг 216 прогона 3169`
- дерево: 6 изменённых/новых путей (незакоммичено)
- обновлено: 2026-12-05 13:59:21 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

# PROGRESS — t_0d959274: скан топологии профилей в фоне, без лока на пути запроса

## Статус: РЕАЛИЗОВАНО и протестировано (в песочнице). ЖИВОЙ замер — manual_review после слияния.

## Что сделано
1. `hermes_cli/web_server_gateway.py`: `_collect_profile_gateway_topology_cached()` больше НЕ считает
   топологию на пути запроса — читает последнее опубликованное значение (лок только на замену dict),
   до первого фонового обновления отдаёт пустую топологию с `stale: True`. Фоновый daemon-поток
   `_topology_refresh_loop`/`_topology_publish`/`_ensure_topology_refresher` (интервал 10 c).
2. `gateway/status.py`: `_read_process_argv` (NUL-split `/proc/<pid>/cmdline` → tuple, кэш (pid,start_time)
   TTL 5 c), `_get_process_start_time` кэш (pid, TTL 2 c); горячие `_record_matches_live_gateway_pid` /
   `_looks_like_gateway_process` — через `_gateway_command_subcommand_argv` и
   `looks_like_gateway_runtime_command_line_argv` (без `shlex`).
3. `hermes_cli/config_backend.py`: `config_cache_version` остаётся stat-основанной без YAML и БЕЗ
   слепого TTL-мемо (30s TTL на ключ ломал last-known-good инвариант load_config —
   test_last_known_good_retained_within_process). 30s-TTL сознательно НЕ применён к ключу
   инвалидации parse-кэша (иначе правим config.yaml не замечается < окна).
4. Тесты переписаны под контракт: `test_web_server_status_topology_cache.py` (3), 3 endpooint-теста в
   `test_web_server_gateway_topology.py` публикуют через `_publish_collector`.

## Тесты (все зелёные)
- test_web_server_status_topology_cache.py + test_web_server_gateway_topology.py → 31 passed
- test_config.py + test_config_backend.py → 211 passed
- test_gateway_command_line_matcher.py + test_process_cmdline_source.py → 124 passed
- test_web_routers_status_health.py + test_web_server_executor_isolation.py + test_gateway_liveness_home_guard.py + test_discord_liveness.py → 55 passed
- ruff: all passed.

## Измерения «после» (песочница)
- cached() на холоде: stale за 290 мкс; запрос-чтение под медленным (200 мс) фоновым скан: p50 0.012 мс,
  max 0.257 мс (< 5 мс лок ✓). `_read_process_argv` warm 1.1 мкс/вызов.
- ЖИВОЙ 50-профильный скан + опрос `/api/status` 60 c×16/c + py-spy 20 c — НЕ воспроизводимы в песочнице
  (PermissionError на /home/hermes/.hermes/profiles). «до» из карточки: cold 1.98 c, p90 0.90 c, max 9.63 c,
  ~22% сэмплов в realpath/Path.*/shlex.

## Следующий шаг
- Живой замер на живом шлюзе после слияния (manual_review): py-spy 20 c (realpath/Path.*/shlex < 2%),
  опрос 60 c×16/c (p99<300 мс, max<1 c). Отчёт: `probes/REPORT-t_0d959274.md`.

## ФИНАЛЬНО: verification зелёная (песочница, финальный прогон 158 + 211 passed, ruff passed)
- `test_web_server_status_topology_cache.py` + `test_web_server_gateway_topology.py` + `test_web_server_executor_isolation.py` + `test_config_backend.py` + `test_gateway_command_line_matcher.py` + `test_process_cmdline_source.py` → **158 passed**; `test_config.py` + `test_config_backend.py` → **211 passed, 4 skipped**; `test_web_routers_status_health.py`+`executor_isolation`+`liveness_home_guard`+`discord_liveness` → 55 passed.
- Добавлен `_TOPOLOGY_REFRESH_STOP` (threading.Event) — refresher останавливается между тестами (иначе живой refresher из одного теста перепубликовывал stale в следующем; `-rA`/повторные прогоны стабильны).
- Измерения «после»: cached() stale 374us; запрос-чтение под медленным (200ms) фон. скан p50 0.006ms / max 0.320ms (лок <5ms кр.1 ✓); `_read_process_argv` warm 1.3us/вызов.
- ЖИВОЙ замер (py-spy 20s, /api/status 60s×16/s) — manual_review на живом шлюзе ПОСЛЕ слияния (в песочнице НЕ воспроизводим: PermissionError на /home/hermes/.hermes/profiles). Дифф в worktree (card-tree-guard/kard-publish-gate блокирует запись в общий .git) — слияние оркестратору.

Итог: РЕАЛИЗОВАНО, тесты зелёные, кр.1 и кр.3(лок) подтверждены в песочнице; живой конец — manual_review.

# VERIFICATION (resuming worker, run 3169) — повторная независимая проверка

Всё перепроверено собственным прогоном `scripts/run_tests.sh` в этом же worktree
`HERMES_PYTHON=/home/hermes/.hermes/installs/019d0d114d22b7e6/test-environment/gen-34ba6f56b104488db41dcf4e8fea5d2b/venv/bin/python3`
(pm.build_env/uv-скачивание python заблокированы сетью в песочнице; есть pre-provisioned test env с pytest 9.1.1):
- topology (status_cache + gateway_topology) → **31 passed**
- config_backend + gateway_cmdline_matcher + process_cmdline_source + gateway_liveness_home_guard → **126 passed**
- test_config(169) + web_routers_status_health + web_server_executor_isolation + discord_liveness → **191 passed, 4 skipped (windows-platforms)**
- Итог: **348 passed, 4 skipped, 0 failed**; `test_last_known_good_retained_within_process` passed отдельно.
- ruff check на 5 изменённых файлах → All checks passed.
- Бенчи: cold cached() stale 642 мкс; запрос-чтение под медленным (200 мс) фоновым скан p50 0.006 мс / max 0.291 мс (лок <5 мс кр.1 ✓); `_read_process_argv` warm ~1.9 мкс/вызов.
- ЖИВОЙ конец (py-spy 20 с, /api/status 60 с×16/с) — manual_review на живом шлюзе ПОСЛЕ слияния; полный скан 50 профилей в песочнице недоступен.

Завершение карточки kanban_complete (нет review-ребёнка; локальная поставка). Живой замер — manual_review, НЕ блокер.
