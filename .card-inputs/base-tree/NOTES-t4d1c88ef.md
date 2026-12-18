# PROGRESS (рукописный) — t_4d1c88ef: базы состояния профилей 3,2 ГБ — что занимает место

## Сделано (измерено, не применялось)
- Замерены все state.db профилей (stat). Точные размеры — в MEASUREMENT-01-platform.md.
- Полный табличный разбор КРУПНЕЙШЕЙ базы **02-hermes-platform/state.db** (1 383 325 696 б = 1,29 ГиБ):
  - Топ-объектов: messages 43,8 %, messages_fts_data 16,3 %, messages_fts_trigram_data 13,1 %,
    worker_receipts 8,4 %, state_meta 5,1 %, system_prompts 1,8 %, idx_messages_* 7,6 %.
  - Поисковые индексы (messages_fts%) = **411 209 728 б ≈ 392 МиБ (29,7 %)** — перестраиваемые.
  - Следы рассуждений (reasoning/reasoning_content/reasoning_details/codex_reasoning_items) = **24 968 597 б ≈ 23,8 МиБ** — безвозвратные.
  - Завершённые беседы >30 суток = **0 сообщений / 0 байт** (все 189 913 сообщений датированы 2026-11-18…2026-12-08).
  - freelist = 6 982 пустых стр. ≈ 27,6 МиБ (вернёт VACUUM).
  - Команда замера: python3 sqlite3 `file:...?mode=ro` + `dbstat GROUP BY name` (+ PRAGMA page_size/count/freelist_count, journal_mode=wal).

## БЛОКЕР (capability)
Вторая по размеру база **01-orchestrator/state.db** (916 938 752 б = 0,855 ГиБ) НЕ читается:
ACL профиля 02-hermes-platform разрешает `fs r` только на собственный каталог; чтение 01-orchestrator →
PermissionError (acl.enabled=true). Табличный разбор второй базы (требование №1 «две базы») невозможен без
расширения доступа. Нужно: добавить `fs r /home/hermes/.hermes/profiles/01-orchestrator/state.db` для профиля
02-hermes-platform (spec в cache/scratch/hermes-acl-spec-*.txt), перезапустить карточку, продолжить с этого файла.

## Следующий шаг (после разблокировки)
Те же dbstat-запросы на /home/hermes/.hermes/profiles/01-orchestrator/state.db → таблица топ-объектов + 3 категории
+ итоговое предложение по двум базам и влиянию на скорость записи. Итог: сверить с MEASUREMENT-01-platform.md.

Итоговый файл карточки: MEASUREMENT-01-platform.md (готов для 1-й базы, 1-я и 2-я категории).
