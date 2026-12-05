<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `3168` (pid 2923171), шаг: `96`, начат: 2026-12-05 13:49:11
- последний завершённый шаг: 2026-12-05 14:15:49 — `patch`
- продолжение с: `шаг 91 прогона 3168`
- дерево: 4 изменённых/новых путей (незакоммичено)
- обновлено: 2026-12-05 14:15:49 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

## Статус: КОД РЕАЛИЗОВАН; СБОРКА/ТЕСТЫ/ЖИВОЙ ЗАМЕР — ЗАБЛОКИРОВАН ОКРУЖЕНИЕМ (capability)

## Задача
Портировать клиентскую оптимизацию на **Webapp** (`apps/desktop/src/**`) — тот интерфейс, который реально отдаётся браузеру (dashboard-плечо t_132106c9 сделано, здесь — webapp).

## Что сделано в worktree (ветка wt/t_b230510e)
### Новый модуль `apps/desktop/src/lib/browser-fetch-conditioning.ts` (+ тест `browser-fetch-conditioning.test.ts`)
Единая точка HTTP-контроля Webapp (browser-hosted), куда стекаются все REST-запросы рендерера через `browserApi`.
- **Условная догрузка списков (ETag/304)** для `/api/sessions?`, `/api/cron/jobs`, `/api/profiles/sessions/sidebar`, `/api/profiles/sessions?`, `/api/plugins/kanban/board`:
  - `isConditionalList(request)` — префиксы ETag-served GET-списков.
  - `cachedConditionalList`/`rememberConditionalList` — кэш {etag, body} по ключу `profile\u0000path`.
- **Дедуп транскрипта `/api/sessions/{id}/messages`**:
  - `transcriptKey(request)` — только GET `/messages`.
  - `reuseTranscriptRead`/`beginTranscriptRead` — совместный in-flight промис + окно `TRANSCRIPT_COALESCE_MS = 10_000` (повторный запрос уже загруженного окна не открывает новый GET → «не более 1 GET /messages за 10 с»).
- `resetBrowserFetchConditioning` — сброс для тестов/HMR.
### Правка `apps/desktop/src/lib/browser-transport.ts` — `browserApi`:
- conditional-list GET: инъекция `If-None-Match` из кэша; на **304** возврат кэшированного body (не уходит в error-path); на 200 — запоминание etag+body.
- `/messages` GET: дедуп (in-flight + 10s-окно).
### Пауза опросов при hidden
Уже есть в Webapp: `visiblePoll` (`app/contrib/hooks/use-background-sync.ts`) гейтит cron/sessions/messaging/status на `visibilityState==='visible' && focused`; transcript — `refreshOnReturn` + `TRANSCRIPT_RETURN_REFRESH_MIN_GAP_MS=5000`. Добавленный 10s-коалесинг `/messages` усиливает «≤1 GET/10с». Доп. правок не требуется.

## БЛОКИРУЮЩИЙ ФАКТОР (capability) — завершить там, где есть сеть/права:
1. **Нет исходящей сети**: egress blocked (curl через прокси `os error 13`, npm registry недоступен), pnpm store пуст (0 tgz) → не устанавливаются deps → не собрать бандл, не запустить vitest.
2. **Нет прав на деплой-каталог**: `hermes webapp --build-only` падает (install lock), запись в `/home/hermes/.hermes/hermes-agent` блокирует card-tree-guard (merge — оркестратору).
3. **Нет чтения `/var/log/nginx/hermes.access.log`** (нет группы `adm`; sudo заблокирован).

## Команды сборки + замера (для исполнителя с доступом):
- Сборка после merge: `hermes webapp --build-only --force-build` → хеш `apps/desktop/dist-webapp/assets/main-*.js` обязан измениться.
- Тест: `cd apps/desktop && pnpm vitest run --project ui src/lib/browser-fetch-conditioning.test.ts`.
- Замер 1 и 3: `awk` по `/var/log/nginx/hermes.access.log`, окно 10 мин: доля 304 среди `/api/sessions`, `/api/profiles/sessions/sidebar`, `/api/cron/jobs` ≥50%; байты/запрос vs 12,7 КБ/запрос (05.12 12:47–12:54) при том же наборе эндпоинтов.
- Замер 2: при открытом чате ≤1 GET `/api/sessions/{id}/messages` за 10 с на session_id; 0 за 5 мин при hidden.

## Важно для преемника
- Правки только в `apps/desktop/src/**` (+ тест рядом). Сервер (`hermes_cli/web_routers/*`, `_conditional.py`) НЕ трогать.
- Код НЕ собирался и НЕ тестировался (нет deps в песочнице). Шаблон — принятая dashboard-имплементация t_132106c9.
- Изменённые/новые файлы: `apps/desktop/src/lib/browser-fetch-conditioning.ts` (новый), `apps/desktop/src/lib/browser-fetch-conditioning.test.ts` (новый), `apps/desktop/src/lib/browser-transport.ts` (правка).
