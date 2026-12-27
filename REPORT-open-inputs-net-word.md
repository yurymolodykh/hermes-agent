# Отчёт t_76a992ba — гейт открытых входов: «нет» с продолжением закрывает раздел

Дата: 27.12.2026. Ветка: `wt/t_76a992ba` (worktree `.worktrees/t_76a992ba`), коммит `1d0d1144ceb`.

## Суть правки

`hermes_cli/kanban_db_open_inputs.py`, `extract_open_inputs`. Значение раздела
«ОТКРЫТЫЕ ВХОДЫ», начинающееся словом «нет»/«no»/«none» как самостоятельным
словом — далее конец значения или один из `.`, `(`, `,`, `:`, `;`, `—`, `–`, `-`, —
считается закрытым. Пробел после слова сам по себе НЕ закрывает: «нет санкции
владельца» остаётся открытым входом.

## Строки до / после

**До** (`kanban_db_open_inputs.py:91–93`, базовая ревизия worktree):

```python
        v = value.lower().rstrip(".:;")
        if value and v not in _EMPTY_VALUES and not v.startswith(_NEGATION_PREFIXES):
            return text
```

**После** (тот же файл, правка в одном месте — строки 44–62 новый хелпер,
строки 112–115 условие):

```python
# строки 51–52
_NEGATION_WORDS = ("нет", "no", "none")
_NEGATION_DELIMS = ".(,:;—–-"

# строка 55
def _bare_negation(v: str) -> bool:
    """True when ``v`` (already lowercased) opens with a standalone «нет»/«no»/«none»."""
    for word in _NEGATION_WORDS:
        if not v.startswith(word):
            continue
        rest = v[len(word):].lstrip()
        if not rest or rest[0] in _NEGATION_DELIMS:
            return True
    return False

# строки 112–115
        v = value.lower().rstrip(".:;")
        if (value and v not in _EMPTY_VALUES and not v.startswith(_NEGATION_PREFIXES)
                and not _bare_negation(v)):
            return text
```

`_EMPTY_VALUES` и `_NEGATION_PREFIXES` не изменены (анти-цели карточки
соблюдены: «не блокируют…» не тронуто, «нет санкции» не распознаётся).

## Критерий 2 — тесты

Команда (из worktree карточки):

```
scripts/run_card_tests.sh tests/hermes_cli/test_open_inputs_dispatch.py
```

Вывод:

```
18 passed in 5.64s
```

Новые тесты в `tests/hermes_cli/test_open_inputs_dispatch.py`:
- `test_net_word_with_an_explanation_closes_the_section` — «нет. текст» → None,
  «нет (скобка)» → None, «нет» → None, плюс «нет, …», «нет — …», «нет; …»,
  «none (owner approved)», «No.», и реальные тела t_2e3641a6 / t_6d1aeb43
  (`NET_DOT_BODY`, `NET_PAREN_BODY`) → None;
- `test_net_followed_by_a_noun_stays_an_open_input` — «нет санкции владельца»,
  «нет запрос данных от заказчика», «явная санкция владельца» → не None.

## Критерий 3 — прогон на живом коде (после правки)

```
$ python3 -c "from hermes_cli.kanban_db_open_inputs import extract_open_inputs as e; ..."
=== ДО (HEAD, до правки) ===
  'нет. текст' -> 'нет. текст'
  'нет (санкция владельца получена)' -> 'нет (санкция владельца получена)'
=== ПОСЛЕ (worktree, после правки) ===
  'нет. текст' -> None
  'нет (санкция владельца получена)' -> None
  'нет' -> None
  'нет санкции владельца' -> 'нет санкции владельца'
  'нет запрос данных от заказчика' -> 'нет запрос данных от заказчика'
  'явная санкция владельца' -> 'явная санкция владельца'
```

«ДО» получен импортом `git show HEAD:...` версии файла из scratch-каталога
(общее дерево не менялось — страж деревьев).

## Пункт 3 «что сделать» — переигровка на живых телах

Тела t_2e3641a6, t_6d1aeb43, t_96de3e61 уже были исправлены вручную на
«ОТКРЫТЫЕ ВХОДЫ: нет» (проверено чтением `/home/hermes/.hermes/kanban.db`);
переигровка починенным парсером:

```
t_2e3641a6 -> None
t_6d1aeb43 -> None
t_96de3e61 -> None
```

Регрессия на исходных (до ручной правки) формулировках закреплена тестами
`NET_DOT_BODY` / `NET_PAREN_BODY` → None.

## Изменённые файлы

- `hermes_cli/kanban_db_open_inputs.py` (+21 строка: хелпер + условие)
- `tests/hermes_cli/test_open_inputs_dispatch.py` (+36 строк: 2 теста + константы тел)

пропущено: слияние в main (оставлено оркестратору по правилу стража деревьев); риск: низкий — правка аддитивна, закрытие привязано к знаку после слова, ложное закрытие возможно только для значений вида «нет-то» / «no-op», где дефис стоит сразу после слова (в замерах таких форм не наблюдалось).
