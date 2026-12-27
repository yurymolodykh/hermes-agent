# Отчёт: исправление ложного срабатывания source-гейта card-sanity (t_91ccb0f1)

Дата: 27.12.2026 (MSK). Исполнитель: 03-software-engineer.

## Суть дефекта

Гейт `/home/hermes/.hermes/profiles/01-orchestrator/scripts/card-sanity.py` (блок 2d)
имел два независимых условия блокировки:

1. **Легитимное** (строки 377–405): путь `…/manifest.json` из тела реально прочитан и
   содержит запрещённое состояние старта (`state=needs_source`, `start_allowed=false`,
   `release_allowed=false`) → блокировка.
2. **Ложносрабатывающее** (бывшие строки 406–410): любое текстовое упоминание
   `needs_source` / `start_allowed=false` в теле блокировало карточку, даже когда
   манифест не читался. Карточка, которая в разделе «Ограничения» велела воркеру
   «при недоступности источника зафиксировать диагностический статус needs_source»,
   получала отказ постановки.

## Исправление (файл: `card-sanity.py`, только блок 2d)

- Введён флаг `manifest_forbids_start`: ставится `True` только когда манифест
  фактически прочитан и запрещает старт (существующая блокировка не изменена —
  сообщение то же, классификатор `kanban-place.py:285` продолжает его узнавать).
- Текстовое упоминание статуса при **незаблокированном** манифест-проходе понижено до
  предупреждения (`ВНИМ`, rc=0). Формулировка предупреждения намеренно не содержит
  подстрок `needs_source` и «не разрешает старт» — по ним `kanban-place.py`
  классифицирует отказ, и предупреждение не должно превращать отказ другого гейта
  в source-отказ (закреплено тестом).
- Закрытие закрывающей сверкой (`closing`) и поведение остальных гейтов не изменены.

## Изменённые файлы (репозиторий `/home/hermes/.hermes/profiles/01-orchestrator/scripts`, ветка main, НЕ закоммичено — коммит отдельным этапом после приёмки)

| Файл | Мои правки |
|---|---|
| `card-sanity.py` | 3 хунка в блоке 2d (комментарий+флаг, установка флага, блок→warn). Остальные 3 хунка в diff — **чужие незакоммиченные правки от 25.12 (t_403f816f)**, не трогал |
| `tests/test_card_sanity_source_gate.py` | новый регрессионный файл, 7 тестов |
| `.gitignore` | +1 строка whitelist для нового теста (установленный паттерн репозитория, ср. коммит 4a3f8c2) |

Примечание о размещении: `card-sanity.py` физически живёт в git-репозитории
скриптов оркестратора (это его каноническое место; предыдущие правки гейта —
коммиты `ee69725`, `3be52d6` там же). В дереве `/home/hermes/.hermes/hermes-agent`
этого файла на main нет — карточная строка «рабочая копия hermes-agent» к этому
файлу неприменима; правка внесена в живой файл гейта, который вызывает
`kanban-place.py` (`SANITY = SCRIPTS/card-sanity.py`).

## Результаты проверок (реальные прогоны)

- `python3 -m py_compile card-sanity.py tests/test_card_sanity_source_gate.py` → **rc=0**
- `python3 tests/test_card_sanity_source_gate.py` → **rc=0, 7/7 OK**
  - до исправления: 3 теста красные (ложное срабатывание воспроизведено), 4 зелёные;
  - манифест с `state=needs_source` / `start_allowed=false` / `release_allowed=false` → блокировка (rc=1, «не разрешает старт»);
  - текст «при недоступности источника зафиксировать диагностический статус needs_source» без манифеста → **rc=0** + предупреждение;
  - здоровый манифест + упоминание статуса → rc=0;
  - stdout предупреждения не содержит `needs_source` / «не разрешает старт» (защита классификатора kanban-place).
- Регрессия остальных гейтов: `python3 tests/test_card_sanity_warnings.py` → **rc=0, 39/39 OK**;
  `test_kanban_place_mission_gates.py`, `test_kanban_cut_summary.py` и др. — OK.
  (Единственные падения в репозитории — `test_disk_reclaim_card_refs.py`,
  `test_disk_reclaim_readonly_removal.py` — падают и на чистом дереве при
  `git stash`, к card-sanity отношения не имеют.)
- `git diff --check` → **rc=0**

## git status --short (после правок)

```
 M .gitignore
 M card-body-template.md
 M card-fit.py
 M card-sanity.py
 M kanban-create-fit.sh
 M kanban-cut.py
 M tests/test_card_sanity_warnings.py
?? tests/test_card_sanity_source_gate.py
```

`card-body-template.md`, `card-fit.py`, `kanban-create-fit.sh`, `kanban-cut.py`,
`tests/test_card_sanity_warnings.py` — незакоммиченные правки от 25.12 (t_403f816f),
этой карточкой не изменялись.

## git diff --stat

```
 .gitignore                         |  1 +
 card-body-template.md              | 30 +++++++++++--
 card-fit.py                        | 86 +++++++++++++++++++++++++++++++-------
 card-sanity.py                     | 36 ++++++++++++----
 kanban-create-fit.sh               | 2 +-
 kanban-cut.py                      | 56 ++++++++++++++++++++++---
 tests/test_card_sanity_warnings.py | 38 +++++++++++++++++
 7 files changed, 219 insertions(+), 30 deletions(-)
```

Из них этой карточкой: `.gitignore` (+1), `card-sanity.py` (3 хунка блока 2d),
новый `tests/test_card_sanity_source_gate.py` (untracked).

## Ограничения соблюдены

Шлюз не перезапускался; конфиги профилей, базы и cron не изменялись. Коммит и
слияние — отдельный этап после приёмки (в рабочем дереве репозитория скриптов
остались также чужие правки t_403f816f — коммитящий этап должен решить, включать
ли их, по образцу 4a3f8c2).

Пропущено: коммит (по ограничению карточки); риск: при перезапуске постановки до коммита правки живые и действуют — это целевое поведение.
