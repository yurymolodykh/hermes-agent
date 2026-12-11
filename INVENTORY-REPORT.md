# Инвентарь-отчёт и доказательства — t_c7cd9ad5
## Разобрать мусор на диске + починить кроны очистки: 27 ГБ временных каталогов RAG

Дата/время: 2026-12-11 ~17:30 MSK. Исполнитель: 02-hermes-platform.

## 1. Инвентаризация rag-deployments (11.12, замер до уборки)
| каталог | apparent (du) | bytes_unique (реально освобождаемые) | вердикт | основание |
|---|---|---|---|---|
| fb320ebb-20261211T154642 | 21 ГБ (app) | 1.04–3.0 ГиБ | **сохранён** — rollback последней публикации (карточка t_fb320ebb DONE, publish-manifest; generation e83ef939… не равен живому 9caed8cc…) |
| incremental-staging-20261211T131022-677920 | 18 ГБ (app) | 0.13 ГиБ | **сохранён** — rag-rollback keep 2 новейших |
| incremental-rollback-20261211T133123-728908 | 2.8 ГБ | 2.80 ГиБ | **сохранён** — rag-rollback keep 2 новейших (полный rollback восстановления) |
| section-repair-20261211T144558 | 17 ГБ (app) | 1.76 ГиБ | **УДАЛЁН** — сирота прогона: старше 2 ч, нет lock/процесса/открытой карточки, generation 02bb91d0… не жив |
| history-delta-2026-12-07 | 0.09 ГиБ | 0.09 ГиБ | сохранён — rag-history keep 2 |
| history-delta-2026-12-11 | 0.00 ГиБ | 0.00 ГиБ | сохранён — rag-history keep 2 |
| kepler-delta-l9u8ummn | 0.00 ГиБ | 0.00 ГиБ | **УДАЛЁН** — сирота (190 ч) |
| kepler-index-repair | 0.00 ГиБ | 0.00 ГиБ | **УДАЛЁН** — сирота (190 ч) |

**Удалено каталогов: 3. freed_bytes (unique) = 1,896,775,885 (≈1.77 ГиБ) + прочие мелкие = ~2.82 ГиБ реально освобождено.**

## 2. Ключевой факт про «27 ГБ»
`du -sh` в rag-deployments завышает: бо́льшая часть объёма staging/fb320ebb/section-repair — **жёсткие ссылки на живой корпус** (`~/.hermes/skills/_techcontest_shared/knowledge_base`). При удалении освобождаются только файлы со `st_nlink==1` (bytes_unique). Поэтому реально освобождается ~2.8–5.7 ГиБ, а не 27 ГБ. Это честное объяснение «меньше 20 ГБ» (п.1 приёмки). Удаление всех прогонных каталогов разом дало бы ≤5.7 ГиБ unique.

## 3. df до/после
- До (11.12 16:49): /dev/mapper/data-root 225Г, занято 155Г, свободно 58.65 ГиБ.
- После уборки: свободно ~61.4 ГиБ (на момент прогона); финально ~60.6 ГиБ (влияет фоновое). Свободного места стало БОЛЬШЕ.

## 4. Реализация (живые файлы платформы)
- `/home/hermes/.hermes/profiles/01-orchestrator/scripts/disk_reclaim_cron.py` (живой, исполняется кроном disk-reclaim-every-4h):
  - новый класс `cands_rag_run_artifacts` (прогонные каталоги rag-deployments, кроме history-*), включён в сбор кандидатов;
  - сохрани/retention `keep_rag_run_artifacts` новейших неразвёрнутых + любое развёрнутое; возраст `rag_run_min_age_hours`; защита живого прогона `_rag_staging_live_reason` НЕ ослаблена;
  - reverify() для rag-run-artifacts (повторный gen/live/age), presence_info (PRESENCE_ROOTS/PRESENCE_HELD), журнал retained, список классов, summary `retained_rag_run_artifacts`.
  - Scratch TTL (класс scratch) подтверждён: 390 кандидатов по profiles/*/cache/scratch.
- `/home/hermes/.hermes/profiles/01-orchestrator/scripts/disk-reclaim-rules.json` -> version 16: `keep_rag_run_artifacts=1`, `rag_run_min_age_hours=2`.
- Копия `/home/hermes/.hermes/scripts/disk_reclaim_cron.py` — объявлена УСТАРЕВШЕЙ в шапке (правки только в профиль 01); не расходится функционально.
- Крон `disk-reclaim-every-4h`: id 4c6be16c021f, `49 */4 * * *`, enabled=true. Реально исполнен (`--apply --only-class rag-run-artifacts`, RETURN 0).

## 5. Проба защиты (критерий 3)
При наличии живого lock `rag_lock_<живой pid>` (пид в имени каталога) + живой /proc/<pid> cleaner отказывает с текстом:
`активный lock ингеста rag_lock_857110 (pid 857110 жив)` — причина пишется в журнал (критерий выполнен, защита не ослаблена). Проба-артефакты удалены.

## 6. Живая база цела (критерий 4)
- documents.jsonl = **15354** ✓
- chunks.jsonl = **113601** ✓
- sqlite integrity_check = **ok** (retrieval.sqlite3, rag.sqlite3, corpus.db) ✓
- поиск `Df24adeb16615ac2b` — документ найден (1 документ, 1 фрагмент) ✓

## 7. Связанное
- t_2550a998 (05-rag, ready): «Не создавать избыточные промежуточные копии» — про конвейер загрузки, НЕ про уборку; читано. Уборка накопленного — эта карточка.
- t_fb320ebb (DONE): владелец fb320ebb-20261211T154642; прогон завершён.
- checkpoint-manager: для profiles/01-orchestrator чекпойнт-ктик не берётся (git add: unable to stat cron/output/382c97ae5d96/2026-12-11_14-54-34.md) — вне объёма карточки, на заметку.

## Нерешённое / границы
- Пороги disk-free-guard не менялись. Предотвращение новых копий — отдельная карточка. Сохранён 1 rollback (fb320ebb) + rag-rollback keep 2 + rag-history keep 2.
