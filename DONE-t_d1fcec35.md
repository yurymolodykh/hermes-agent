# t_d1fcec35 — гейт объявленного класса для пишущих аналитических профилей

Статус: **готово**, влито в `main` (коммит `7c90120595bd`) и опубликовано через
`ops-card-merge.py --task t_d1fcec35` (локально == удалённо `7c90120595bd`).

## Что сделано
- `hermes_cli/card_reasoning_pin.py`:
  - `ANALYSIS_ASSIGNEES = {12-archaeologist, 06-contest-methodologist, 07-document-producer}`;
  - `CLASS_DECLARATION_REQUIRED = ACCEPTANCE_ASSIGNEES | ANALYSIS_ASSIGNEES`;
  - `assert_class_declared` гейтит `CLASS_DECLARATION_REQUIRED`, текст отказа свой —
    `ANALYSIS_CLASS_MISSING` (форма как у `ACCEPTANCE_CLASS_MISSING`, с подсказкой
    `synthesis`/`research`); у приёмки текст прежний;
  - `apply_reasoning_pin`, `CLASS_EFFORTS`, `assert_model_allowed` не тронуты.
- `tests/hermes_cli/test_card_reasoning_pin_model_gate.py`: 3 параметризованных теста +
  1 на текст отказа (без класса → отказ и ни одной строки в `tasks`; с `synthesis` → `high`).
- `tests/hermes_cli/test_card_form_gate_semantic.py`: фикстуре `test_force_form_creates_with_event`
  (07-document-producer) добавлена строка `КЛАСС-КАРТОЧКИ: simple` — иначе создание падало
  на новом гейте (падало до правки, зелено после).

## Пруфы
- `scripts/hermes-python -m pytest tests/hermes_cli/test_card_reasoning_pin_model_gate.py -q`
  → 15 passed in 2.36s, rc=0 (живое дерево `main`).
- Отказ на живой постановке (отдельная доска `/dev/shm/t_d1fcec35-board`):
  `kanban create "тест-класс" --body-file body_noclass.md --assignee 12-archaeologist --json`
  → rc=1, `kanban: kanban: карточка пишущего аналитического профиля без строки «КЛАСС-КАРТОЧКИ: …» …`.
- `grep -n '"synthesis"' hermes_cli/card_reasoning_pin.py` → строка 59: `"synthesis": "high"`.
- `grep -c '12-archaeologist' hermes_cli/card_reasoning_pin.py` → 2.

## Ограничение (не регресс карточки)
Обёртка `hermes` и диспетчер работают из окружения живого шлюза
`/home/hermes/.hermes/installs/019d0d114d22b7e6/environments/bedae14411a341788a775333c759bc6c/workspace`
— там `card_reasoning_pin.py` от 27.12 (7921 Б, без `ACCEPTANCE_ASSIGNEES`). Новая ревизия
попадёт в работу после перезапуска шлюза (дело `02-hermes-platform`).
