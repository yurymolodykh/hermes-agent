# MIGRATION — t_1995b85c: M6. Общая память вместо копий

## Инвентаризация (инструментом, execute_code)
- 33 профиля имеют `profiles/<name>/upgreat-memory/memory.db`.
- Сумма строк во всех БД = 7930; уникальных canonical_text = 433.
- 357 текстов встречаются в >1 профиле (общий слой); 76 текстов уникальны.
- Доля дублей сейчас = 7854/7930 = 99.04%.
- 21 профиль-«человек» 01-<имя> по ~357; 01-orchestrator=427; 02-hermes-platform=3; 15-sre-qa=1; остальные 0.
- Общий корпус `/home/hermes/.hermes/upgreat-memory/memory.db` есть, пуст.

## Проектное решение (владеет 02-hermes-platform)
- Один корпус: `/home/hermes/.hermes/upgreat-memory/memory.db`.
- Поле видимости: колонка `owner_profile`:
  - общие тексты (357) -> `__shared__` (видит каждый профиль);
  - уникальные -> `owner_profile='<profile>'` (видит только свой).
- Провайдер каждого профиля открывает общую memory.db; видимость = `owner_profile='__shared__' OR owner_profile=<profile>`.
- Источник (какой профиль породил) сохраняется: `write_origin` + список породивших профилей в payload_json / audit.
- Откат: полный backup всех 33 БД до миграции; команда восстановления в отчёте.

## Доступ
- terminal-шелл ограничен ACL (чужие upgreat-memory не читаются). execute_code-ядро имеет FS-доступ от hermes.
- card-tree-guard блокирует правку общего дерева; свои правки - в worktree t_1995b85c.
