# t_30a77820 — поток `storage_unavailable` в hermes-gateway

## Итог (2026-11-20 23:20 MSK)

- (а) Поток остановлен: `journalctl --user -u hermes-gateway --since "2026-11-20 21:51:00" | grep -c storage_unavailable` = **0**,
  окно наблюдения **83 мин** (было 116–119 за каждые 10 мин, 12 899 за 24 ч).
- (б) Исправленный код называет причину, а не только код: строка на реальном сторе профиля 02 —
  `storage_unavailable field=receipt_missing detail=no receipt in /home/hermes/.hermes/profiles/02-hermes-platform/state.db at local_receipt:400`.
- (в) Тест `tests/gateway/test_kanban_wake_permanent_refusal.py`: 5 passed на новом коде, 4 из них падают на baseline
  (`evidence/run_baseline.sh`).

## Root cause (два слоя)

1. **Данные.** Подписка `kanban_notify_subs` для `t_3168b24f` (задача `archived`) с `chat_id=local-41210db0…`,
   `notifier_profile=02-hermes-platform`. Сессия и receipt этой сессии лежат **только** в
   `profiles/01-orchestrator/state.db`. Нотифаер профиля 02 открывает СВОЙ стор → `local_receipt` → `row is None`.
2. **Код.** `local_receipt` бросал безликий `RuntimeStoreError('storage_unavailable')`, а `deliver()` считал любой
   `WakeNotAccepted` временным и делал `rewind()` → событие переклеймивалось каждые ~5 с бесконечно.

## Что сделано

- Данные: удалена строка подписки `t_3168b24f` (бэкап `evidence/kanban.db.bak-full-20261120T215048`, sqlite backup API).
  Проверено: других local-подписок с отсутствующей сессией в сторе их `notifier_profile` — 0 из 82.
- Код (ветка `wt/t_30a77820`, коммит `ab3d91a2c4` + `HEAD` про traceback):
  - `hermes_state_local.local_receipt`: `field='receipt_missing'` / `'receipt_corrupt'` + `detail` (путь стора, ошибка парсинга).
  - `gateway/session_ancillary.py`: `field='<kind>_state_corrupt'` + ключ/путь/исключение.
  - `gateway/session_local_recovery._refused_check`: печатает `field=` и `detail=`.
  - `gateway/wake.py`: `WakeNotAccepted(field=…, detail=…)`, `PERMANENT_REFUSAL_FIELDS = {receipt_missing, receipt_corrupt}`.
  - `gateway/kanban_watchers_notifier.py`: такой отказ идёт по счётчику неудач и снимает подписку после
    `MAX_SEND_FAILURES`; временные (`runtime_draining`, `queue_full`) по-прежнему `rewind()`.

## Не закрыто / передать

- **Код не выкачен на живой шлюз**: по телу карточки перезапуск шлюза вне рамок (рестарт делает оркестратор).
  До рестарта защита от бесконечного retry живёт только в ветке. Данные уже исправлены, поэтому флуда нет.
- Тесты: `scripts/run_tests.sh` в worktree не поднимается (`no bootstrap Python found`); использован venv
  `~/.hermes/hermes-agent/.venv` + временное окружение с `pytest-asyncio/aiohttp/ruamel.yaml/python-dotenv/websockets`.
- 9 падений в `test_kanban_recovery.py`, `test_session_kanban.py`, `test_kanban_multiplex_served_profile_parity.py`
  воспроизводятся на baseline (нет `httpx` в окружении) — к правкам не относятся.

## Полезные пути

- `evidence/baseline/` — pre-fix копии 6 файлов; `evidence/run_baseline.sh` — прогон теста на baseline.
- `evidence/prove_log_line.py` — печать реальной строки лога на сторе профиля 02.
- `evidence/kanban.db.bak-full-20261120T215048` — бэкап доски до удаления подписки.
