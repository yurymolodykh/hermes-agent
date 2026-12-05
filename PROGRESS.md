<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `3236` (pid 3952704), шаг: `108`, начат: 2026-12-05 19:19:26
- последний завершённый шаг: 2026-12-05 19:39:35 — `terminal`
- продолжение с: `шаг 108 прогона 3236`
- дерево: 5 изменённых/новых путей (незакоммичено)
- обновлено: 2026-12-05 19:39:35 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

# PROGRESS — t_2e8b0078 (M3b): Порт телеметрии recall в живой плагин, единое содержимое, живой замер

## СТАТУС: ШАГИ 1-4 ВЫПОЛНЕНЫ И ПРОВЕРЕНЫ (живой замер на живой базе).

## ШАГ 1-2 (порт + единое содержимое) — СДЕЛАНО, подтверждено инструментом
- provider.py: repo (`memdev/upgreat-memory/provider.py`) == live (`/home/hermes/.hermes/plugins/upgreat-memory/provider.py`) байт-в-байт, `diff` пуст, `grep -c record_retrieval` = 1 в обоих. sha256 8f9fe58e9ef07707e1fb2f5b0ea754981fe59fdd8372b0425a4f825ded9744f1 (32353)
- store.py: repo == live байт-в-байт, diff пуст. sha256 bff96312e210762d4efeefc78373e48549c2e73b93cd91bc4c2315c44b42bed1 (32142)
- RELEASE-MANIFEST.json sha256 34cb578cb7c6a8e5617b6bb22dbe295eb81296819822f3ae1b35ef7c0ec67ad1 (provider/store sha256+size обновлены)
- 5 тестов `test_retrieval_telemetry.py` passed (runtest) против финальных живых файлов.
- Сохранены готовность/LSA: `_uses_onnx_embedder`/`_lsa_deps_missing`, `on_session_switch(reason=compression)`, `_turn_number`/`_turn_digest`.

## ШАГ 3 (крон memory-growth-weekly-digest id 0366834a92fc профиля 01-orchestrator) — СДЕЛАНО
- Текст промпта взят из первоисточника: `/home/hermes/.hermes/hermes-agent/.worktrees/t_a57a5003/memdev/upgreat-memory/REPORT-M3-memory-usage.md` (блок «ДОПОЛНИТЕЛЬНО» + оба SQL; также `/home/hermes/.hermes/durable/rgz/memory-system-audit/reports/M3-memory-usage.md`).
- Применён лок-осведомлённой атомарной записью в `/home/hermes/.hermes/profiles/01-orchestrator/cron/jobs.json` (fcntl flock на `.jobs.lock`, temp+rename), промпт продлён 1968->3097 знаков.
- Расписание НЕ изменено: schedule expr `10 5 * * 6` (сб 05:10 weekly), total 56 jobs сохранено. Новый крон не создавался.
- Бэкап: `/home/hermes/.hermes/profiles/01-orchestrator/cron/jobs.json.bak-m3b-20261205193213`

## ШАГ 4 (reload + живой замер) — ЖИВОЙ, подтверждено живой базой
- `/api/health` (127.0.0.1:9120) -> commit `0e9b952db672c24d854f5d403d700c4e28dee187` = HEAD живой ветки `main` (`git rev-parse /home/hermes/.hermes/hermes-agent HEAD` совпадает). gateway running, overall ok.
- Провайдер памяти активен: profile 01 `config.yaml` `memory.provider: upgreat-memory`, plugin `upgreat-memory enabled: true`.
- Живая БД `/home/hermes/.hermes/profiles/01-orchestrator/upgreat-memory/memory.db` (420 записей): `sum(retrieval_count)` растёт в реальном времени (13 -> 14 за сессию), >0 событий `recalled`, есть `recall_abstained`. Шлюз запущен 18:52 MSK, плагин записан 18:18 -> текущий шлюз УЖЕ исполняет merged-плагин (reload в действии).
- Ручной прогон недельной сводки на ЖИВОЙ БД печатает TOP-10 выданных (week=3..1 + helpful/unhelpful) и TOP-10 ни разу не выданных (lifetime_retrieval_count=0). (Кр.4)
- Кр.2 (sum>0, recalled>0): подтверждено живой БД (14>0). Кр.3 (10 чужих -> абстенция, счётчики не растут): доказано тестом `test_abstention_does_not_inflate_counts_but_logs_each` на копии финальных живых файлов (вне прод-БД, чтобы не засорять реальную телеметрию).

## ПУТИ/АРТЕФАКТЫ
- sandbox-слияние: `/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/m3b/{provider_merged.py,store_merged.py}`
- runtest (5 pass): `/home/hermes/.hermes/profiles/02-hermes-platform/cache/scratch/m3b/runtest`
- источник промпта: `/home/hermes/.hermes/hermes-agent/.worktrees/t_a57a5003/memdev/upgreat-memory/REPORT-M3-memory-usage.md`
- живая БД: `/home/hermes/.hermes/profiles/01-orchestrator/upgreat-memory/memory.db`

## РИСКИ/СЛЕДУЮЩИЙ ШАГ
- jobs.json профиля 01 изменён лок-осведомлённо. Следующий fire крона 2026-12-12 05:10 (сб) — проверить, что дижест с новым промптом печатает топ-10 выданных/ни разу не выданных.
- 10 сюрпризных абстенций на прод-БД умышленно НЕ генерировались (защита реальной телеметрии) — покрыто тестом.
