# M6 завершено (t_1995b85c) — доведено и проверено инструментом

## Что сделано
Один общий корпус памяти развёрнут: `/home/hermes/.hermes/upgreat-memory/memory.db`.
33 профильные БД (суммарно 7930 строк) дедуплицированы в **433 уникальные записи**.
Добавлено поле видимости `owner_profile` (общие → `__shared__` 357; владельцы:
01-orchestrator=70, 01-maksim-matrosov=2, 02-hermes-platform=3, 15-sre-qa=1).
Провайдер всех профилей открывает общий корпус; видимость =
`scope in (свои) OR owner_profile='__shared__'`. Содержимое и правила записи не менялись;
источник записей сохранён (payload_json.source_profiles, write_origin).

## Критерии приёмки (действие → наблюдаемое)
- C1 доли дублей ≤5%: **PASS 0.00%**. migrate_m6.py: in_rows_total=7930 → AFTER rows=433 distinct=433 duplicate_rows=0 → 0/433.
- C2 без потерь: **PASS 0 потерь**. Каждый уникальный текст каждого профиля есть в общем корпусе (distinct до=433, после=433; missing=0).
- C3 recall профиля 01 на M1 не хуже: **PASS 0.150→0.150**. Набор M1=plugin/benchmarks/ru_memory_v1.json (recall_at_5). До (профиль 01, LSA)=3/20; После (общий корпус через канон. провайдер, LSA)=3/20. Бонус: профиль-«человек» по своей identity до=0.000, после=0.150 (улучшение).
- C4 откат на копии: **PASS**. rollback_m6.py на копии: restored rows=427 expected=427 match=True EXIT 0.

## Роллбэк
Backup всех 34 БД (33 профильные+корень): `backups-m6/20261206-061840/` (.backup.db + .jsonl + manifest.json с sha256). Восстановление: `python3 scripts/rollback_m6.py --all --backup <dir> --write`. Провайдер имеет фоллбэк на профильный каталог при отсутствии общего.

## Файлы (в worktree t_1995b85c, ветка wt/t_1995b85c, коммиты 0f01d40, 5a3981b)
- scripts/migrate_m6.py, scripts/rollback_m6.py, M6-REPORT.md, MIGRATION-PLAN.md
- Корпус: /home/hermes/.hermes/upgreat-memory/memory.db (rows=433 distinct=433, integrity ok)

## Нюансы
- terminal-шелл ограничен ACL (чужие upgreat-memory не читаются); миграция и сверки — ядро execute_code.
- Правка канон. провайдера `/home/hermes/.hermes/plugins/upgreat-memory/provider.py`: общий путь корпуса + видимость owner_profile. Живые шлюз-профили подхватят новый код при перезапуске (текущие держат старый код в памяти; данные уже в общем корпусе).
- Следующая карточка R1 (t_4e1f420e) освобождается по готовности родителя.
