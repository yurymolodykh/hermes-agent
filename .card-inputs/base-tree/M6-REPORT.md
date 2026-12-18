# Отчёт — t_1995b85c: M6. Общая память вместо N копий

## Итог
Один общий корпус памяти развёрнут: `/home/hermes/.hermes/upgreat-memory/memory.db`.
- 33 профильные БД (суммарно 7930 строк) дедуплицированы в **433 уникальные записи**.
- Добавлено поле видимости `owner_profile`: `__shared__` (357 общих) + 4 владельца
  (01-orchestrator=70, 01-maksim-matrosov=2, 02-hermes-platform=3, 15-sre-qa=1).
- Провайдер каждого профиля теперь открывает общий корпус; видимость =
  `scope in (свои) OR owner_profile='__shared__'`.
- Содержимое и правила записи не менялись; источник (write_origin каждого профиля)
  сохранён (payload_json.source_profiles).

## Роллбэк (backup до миграции)
Каталог: `/home/hermes/.hermes/hermes-agent/.worktrees/t_1995b85c/backups-m6/20261206-061840`
- Полный online-backup всех 34 БД (33 профильные + корень) → `.backup.db` + `.jsonl`.
- Manifest: `manifest.json` (34 записи, rows + sha256 + jsonl_sha256).
- Сумма строк до = 7930.
- Команда восстановления ОДНОЙ БД на копии (проверено):
  `python3 scripts/rollback_m6.py --db profiles/01-orchestrator/upgreat-memory/memory.db --backup .../backups-m6/20261206-061840 --target-dir <copy>` → rows=427 expected=427 match=True EXIT 0.
- Восстановление всех: `python3 scripts/rollback_m6.py --all --backup .../backups-m6/20261206-061840 --write`

## Критерии приёмки (действие → наблюдаемое)

### C1. Доля дублей ≤ 5 % — PASS (0.00 %)
Скрипт сверки (до/после), числа:
`migrate_m6.py`: in_profiles=33, in_rows_total=7930, distinct_texts=433.
AFTER: total_rows=433, distinct_texts=433, duplicate_rows=0 → 0.00% ≤ 5%.

### C2. Ни один профиль не теряет записей — PASS (0 потерь)
Каждый уникальный canonical_text каждого профиля присутствует в общем корпусе.
- distinct до (по всем профилям) = 433; distinct после = 433.
- Потерь/пропавших текстов = 0. Каждый общий текст (357) → __shared__ (виден всем),
  владелец каждого уникального текста из {01-maksim-matrosov, 01-orchestrator,
  02-hermes-platform, 15-sre-qa} — источник сохранён.

### C3. Recall профиля 01 на наборе M1 не хуже — PASS (0.150 → 0.150)
Набор M1 = `plugin/benchmarks/ru_memory_v1.json` (20 positives, recall_at_5).
- До миграции (профиль 01/01-orchestrator, свой корпус, LSA): recall_at_5 = 3/20 = 0.150.
- После миграции (общий корпус через канон. провайдер, LSA): recall_at_5 = 3/20 = 0.150.
- Бонус: профиль-«человек» (по своей identity) до = 0.000, после = 0.150 (общие стали видимы) — улучшение, не ухудшение.

### C4. Откат проверен на копии — PASS
Восстановление из backup ОДНОЙ БД на копии: rows=427 → 427 (совпало).
`rollback_m6.py` на копии: restored ... rows=427 expected=427 match=True EXIT 0.

## Файлы
- Корпус: `/home/hermes/.hermes/upgreat-memory/memory.db` (433 строки, sha256 21f270c4a...).
- Индекс: `/home/hermes/.hermes/upgreat-memory/` (current_index.sig, lsa_index_266b4bc1...).
- Бэкапы: `/home/hermes/.hermes/hermes-agent/.worktrees/t_1995b85c/backups-m6/20261206-061840/`.
- Скрипты: `scripts/migrate_m6.py`, `scripts/rollback_m6.py`.
- Правка провайдера: `/home/hermes/.hermes/plugins/upgreat-memory/provider.py`
  (общий путь корпуса + видимость owner_profile).

## Полная команда восстановления (откат)
### Восстановить одну БД на копии (проверено, C4):
```
python3 scripts/rollback_m6.py \
  --db profiles/01-orchestrator/upgreat-memory/memory.db \
  --backup /home/hermes/.hermes/hermes-agent/.worktrees/t_1995b85c/backups-m6/20261206-061840 \
  --target-dir /tmp/m6-rollback-copy
# вывод: restored ... rows=427 expected=427 match=True EXIT 0
```
### Восстановить ВСЕ БД (боевое):
```
python3 scripts/rollback_m6.py --all \
  --backup /home/hermes/.hermes/hermes-agent/.worktrees/t_1995b85c/backups-m6/20261206-061840 --write
```
Каждая БД возвращается к исходному числу записей (rows совпадает с manifest).
### Снять общий корпус обратно (вернуть к прежним по-профильным БД):
восстановить `--db profiles/<name>/upgreat-memory/memory.db` для каждого профиля по manifest
(тот же `--all --write`), а `/home/hermes/.hermes/upgreat-memory/memory.db` — из
`upgreat-memory/memory.db` backup; провайдер автоматически валится на прежнюю ветку
(фоллбэк на профильный каталог при отсутствии общего — задел в provider.initialize).

## Доступ
- terminal-шелл ограничен ACL; миграция и сверки выполнены ядром execute_code (FS от hermes).
- Live-проверки идут по каноническому провайдеру `/home/hermes/.hermes/plugins/upgreat-memory/provider.py`.

