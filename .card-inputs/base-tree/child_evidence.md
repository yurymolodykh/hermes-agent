# Evidence — t_a2996602: проверка фикса сторожа простоя на живой логике

## Целевой файл правки (исполняется cron `*/30` оркестратора)
`/home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban_idle_mission_watchdog.py`
diff: `<scratch>/kidw_fix.diff` (125 строк)

## 1. Текущая доска (живой снимок, repair выполнен) → НЕ создаёт близнеца
Скопировал живой `/home/hermes/.hermes/kanban.db` в temp, пометил текущую analysis-карточку t_a2996602 → done
(= состояние «разбор закрыт, доска в осознанном простое»), запустил `kanban_idle_mission_watchdog.py --dry-run`:

```
[2026-12-13T04:48:19] доска idle (designed): scheduled-карточки проснутся в горизонте +24 ч. Карточку разбора не создаём.
```
→ Создание НЕ происходит. (критерий 3: t_7163af28 / t_b3cf603d не пересозданы.)

## 2. is_designed_idle на живом состоянии доски (ready=0, running=0 кроме самой карточки)
```
is_designed_idle => True | reason: scheduled-карточки проснутся в горизонте +24 ч
junes эпизод уже покрыт: max(created разборов) >= last_board_activity  => True
```

## 3. Полный прогон-матрица (temp-доски), все rc=0
| Метка | Состояние доски | Вывод сторож | Карточка? | Пасп |
|---|---|---|---|---|
| live(+done analysis) | scheduled +2..+24ч, blocked=needs_input | idle (designed): scheduled +24ч | НЕ создаёт | ✅ |
| C | все blocked=owner-needs_input, scheduled далеко | idle (designed): все blocked ждут санкцию владельца | НЕ создаёт | ✅ |
| D | scheduled +1ч | idle (designed): scheduled +24ч | НЕ создаёт | ✅ |
| A2b | мертвый простой 3ч, разбора не было | ДОХОДИТ до create (dry_run cmd) | создаёт | ✅ (не пережимаем) |
| A3c | простой 3ч + разбор done в этом эпизоде | «эпизод уже создан — близнеца не заводим» | НЕ создаёт | ✅ |
| A4 | простой 3ч, разбора не было | ДОХОДИТ до create (dry_run cmd) | создаёт | ✅ (не пережимаем) |

## 4. Логика дедупликации (эпизод = непрерывный отрезок без движения доски)
- «Разбор простоя» (открытый ИЛИ закрытый), созданный ПОСЛЕ `last_board_activity` (движение самой доски
  без учёта карточек разбора), покрывает текущий эпизод → повторный тик не заводит близнеца.
- Мёртвый простой без разбора по-прежнему срабатывает (A2b/A4).

## Итог по критериям приёмки
1. Ветка «осознанный простой» в коде: файл
   `/home/hermes/.hermes/profiles/01-orchestrator/scripts/kanban_idle_mission_watchdog.py`:
   `DESIGNED_IDLE_HORIZON` стр.47, `last_board_activity()` стр.84, `is_designed_idle()` стр.103,
   ветка «idle (designed)» стр.232;
   diff: `<scratch>/kidw_fix.diff`.
2. Тест логики на текущем состоянии доски: НЕ более одной карточки на один непрерывный эпизод (матрица §3).
3. Живых «Разбор простоя» ровно 2 (t_7163af28, t_b3cf603d), третьего НЕТ; эпизод помечен «idle (designed)».
