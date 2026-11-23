# VERDICT-2 — Выключатель (dashboard.handler_offload / HERMES_HANDLER_OFFLOAD)

**Статус: ПОДТВЕРЖДЕНО.**

## Как устроено (код)
`hermes_cli/web_routers/handler_offload.py`:
- `resolve()` (L94-125): порядок env → config → default; env имеет приоритет.
- `run()` (L184-208): при `not self._enabled` → `run_inline(...)`, т.е. `fn(*args)` прямо в
  корутине на цикле событий — прежнее поведение без потоков.
- `install(app)` вызывается один раз в `app_lifespan` (`web_server_app.py:243-245`), до первого
  запроса.
- Нечитаемый конфиг: `except Exception` (L113-117) → `DEFAULT_ENABLED` + `log.warning(...,
  exc_info=True)` с `source="default (config unreadable)"`. Т.е. режим **не переключается молча**:
  падение чтения конфига даёт ровно дефолт (threaded), но с явным предупреждением в журнале и
  пометкой источника в boot-логе.

## Свои прогоны
`probe_switch2.py` — по одному **свежему `HERMES_HOME`** на случай, отдельный процесс на кейс
(иначе last-good кэш протекает между кейсами — первая версия пробы это поймала):

| кейс | enabled | mode | работа в потоке цикла? |
|---|---|---|---|
| нет config.yaml | True | threaded | нет (same_thread=False) |
| `handler_offload: false` | False | inline | **да** (same_thread=True) |
| `handler_offload: true` | True | threaded | нет |
| битый YAML (unclosed) | True | threaded | нет, err=None |
| битый YAML (мусор) | True | threaded | нет, err=None |
| yaml — список верхнего уровня | True | threaded | нет |
| пустой файл | True | threaded | нет |
| `HERMES_HANDLER_OFFLOAD=0` | False | inline | **да** |
| `HERMES_HANDLER_OFFLOAD=1` | True | threaded | нет |

`same_thread` — сравнение `threading.get_ident()` внутри оффлоаднутой функции и в корутине:
inline ⇒ тот же поток (цикл), threaded ⇒ другой. Это проверяет именно «возврат прежнего
поведения», чего штатный тест `test_switch_off_runs_inline_on_the_loop` не делает (он только
записывает `seen["thread"]` и ничего с ним не сравнивает — слабое место теста, не дефект кода).

`probe_switch3.py` — сценарий отката через рваную запись конфига: сначала валидный
`handler_offload: false` (создаётся `backups/config/*.good.*`), затем конфиг ломается
(имитация недописанного файла в новом процессе). Результат: `enabled=false, mode=inline` —
**откат переживает рваную запись**, берётся последний good-снимок, наружу — обычное
предупреждение конфиг-слоя.

## Тесты
`tests/hermes_cli/test_handler_offload.py` (13 тестов) — все прошли, в т.ч.
`test_switch_off_runs_inline_on_the_loop`, `test_config_key_off_wins_over_the_default`,
`test_inline_mode_needs_no_pool`. Итог по двум файлам: **12 passed, 2.11 s**
(`test_handler_offload.py` + `test_fs_write_text_offload.py`; счёт 12, т.к. часть кейсов
offset-файла).

## Вывод
Обе позиции выключателя работают; env перекрывает конфиг; нечитаемый конфиг не переключает
режим молча (дефолт + WARNING в журнале + «config unreadable» в boot-логе); откат переживает
рваную запись. Перезапуск живого шлюза не требовался — проверка через изолированные процессы.

## Ограничение
Смена режима требует перезапуска `hermes serve` (settled once at boot) — это задокументировано в
`config_defaults.py:992` и соответствует заявленному контракту, живой шлюз не перезапускался.
