# ИТОГОВЫЙ ВЕРДИКТ — t_04ebb77d (независимое ревью выноса блокирующих обработчиков)

**Статус: `approved_with_limitations`**

Объект: `hermes_cli/web_routers/handler_offload.py` + 7 роутеров, сдача `bfd5c5ef51ed`,
влито в `feature/multiuser-access`. Дерево ревью — основное `/home/hermes/.hermes/hermes-agent`
(HEAD `c1d9c35a94a9`; `git log bfd5c5ef51ed..HEAD` по целевым файлам **пуст** — код тот же,
что сдавали; сдача — предок).

## Вердикты по пунктам

| # | пункт | вердикт | доказательство |
|---|---|---|---|
| 1 | Единственный писатель | **подтверждено** | AST-замыкание 12 функций за 23 точками `off_loop`; 0 попаданий DB-регулярки; `probe-single-writer.py` exit 0 |
| 2 | Выключатель | **подтверждено** | 9 кейсов на свежих HOME; inline реально на потоке цикла; откат переживает рваную запись (`probe_switch2/3.py`) |
| 3 | Устойчивость пула | **подтверждено** | 16 проверок: не течёт (4 потока/200 вызовов), очередь при насыщении, shutdown не съедает задачи, отмена корректна (`probe_pool.py`) |
| 4 | Ошибки не теряются | **подтверждено** | реальный uvicorn: клиент 404/500 + ERROR+traceback+access-лог 500 (`probe_errors3.py`) |
| 5 | Пересчёт чисел | **подтверждено** | 16 медиан и 8 p50 сходятся с `ab-curve.json`; арифметика `probe-pool.json` сходится (`probe_numbers.py`) |

## Тесты (пройдены, команда и числа)
```
cd /home/hermes/.hermes/hermes-agent && .venv/bin/python -m pytest \
  tests/hermes_cli/test_handler_offload.py -q                       -> 11 passed in 1.30s
  tests/hermes_cli/test_fs_write_text_offload.py -q                 ->  1 passed in 1.14s
  tests/hermes_cli/test_status_offload_live.py -q                   ->  2 passed in 1.09s
```
(первый прогон по паре файлов из карточки: **12 passed in 2.11s** — совпадает с ориентиром
оркестратора.) 0 failed.

## Можно ли включать в живом шлюзе
**Да, с перечисленными ограничениями.** Все три пункта, которые были предметом ревью
(единственный писатель, выключатель, ошибки), подтверждены своими прогонами; устойчивость пула
и числа отчёта — тоже. Дефектов, блокирующих включение, не найдено.

## Что остаётся непроверенным до живого замера (limitations)
1. **Живой шлюз не перезапускался.** Все прогоны — изолированные процессы/uvicorn-приложение с
   тем же стеком `handler_offload`+FastAPI/uvicorn, но без профильных middleware шлюза.
   Полнота событий панели/messaging/kanban/chat на экране пользователя не наблюдалась —
   это `manual_review` (наследуется от родительской карточки), вне досягаемости агента.
2. **Смена режима требует перезапуска** `hermes serve` (settled once at boot) — по контракту;
   живой перезапуск не выполнялся.
3. Счётчики пула — за время жизни процесса; `reset()` их не обнуляет (поведение осознанное,
   см. VERDICT-3). Оператору `/api/status` показывает накопленное с boot.
4. Слабое место в тесте (не в коде): `test_switch_off_runs_inline_on_the_loop` пишет
   `seen["thread"]`, но не сравнивает его с потоком цикла — фактический inline-на-цикле я
   проверил сам (`probe_switch2.py`, `same_thread=True`). Рекомендация автору (не блокирует):
   усилить этот тест сравнением идентификаторов потоков.

## Файлы вердикта на диске
- `/home/hermes/workspaces/09-independent-reviewer/VERDICT-1-single-writer.md`
- `/home/hermes/workspaces/09-independent-reviewer/VERDICT-2-switch.md`
- `/home/hermes/workspaces/09-independent-reviewer/VERDICT-3-pool.md`
- `/home/hermes/workspaces/09-independent-reviewer/VERDICT-4-errors.md`
- `/home/hermes/workspaces/09-independent-reviewer/VERDICT-5-numbers.md`
- пробы: `probe-single-writer.py`, `probe_switch2.py`, `probe_switch3.py`,
  `probe_pool.py`, `probe_pool2.py`, `probe_errors3.py`, `probe_numbers.py`
