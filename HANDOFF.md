# t_4fa50d51 — Общая очередь с выдачей провайдера при спавне

## Состояние: реализовано, тесты зелёные, готово к ревью

Ветка `wt/t_4fa50d51`, worktree `/home/hermes/.hermes/hermes-agent/.worktrees/t_4fa50d51`.
(`PROGRESS.md` держит авто-трейлер воркера, поэтому handoff — здесь.)

## Что сделано

| Файл | Роль |
|---|---|
| `hermes_cli/kanban_db_provider_slots.py` (НОВЫЙ) | единственный владелец правил: `SlotConfig`, `load_slot_config`, `choose`, `choose_for_row`, `lane_gate`, `tick_state`, `record_assignment`, `apply_assignment`, `claim_slot`, `running_counts`, `running_counts_other_boards` |
| `hermes_cli/kanban_db.py` | колонки `assigned_provider`/`assigned_model` (схема + `Task` + `_TASK_EMPTY_IS_NULL_COLUMNS`); очистка выдачи в `_end_run` — слот освобождает конец рана |
| `hermes_cli/kanban_db_connect.py` | миграция двух колонок |
| `hermes_cli/kanban_db_keypool.py` | `pool_provider()`, `keypool_free_slots()` — пул сообщает, чей он провайдер и сколько ключей свободно |
| `hermes_cli/kanban_db_dispatch.py` | `DispatchResult.skipped_no_capacity`; `lane_gate` вместо единого гейта при заданном конфиге очереди; запись выдачи только под выигранным claim; `tick_state` в `dispatch_once` |
| `hermes_cli/kanban_db_suppression.py` | `no_capacity` — насыщение, не «застревание» |
| `hermes_cli/kanban_ops.py` | `skipped_no_capacity` в JSON и тексте |
| `hermes_cli/config_defaults_kanban.py` | `provider_slots_defaults()`: `provider_order/provider_slots/provider_models/provider_day_window = None` |
| `gateway/session_kanban.py` | маршрут: `provider_override or assigned_provider`, `model_override or assigned_model` — пин побеждает |
| `tests/hermes_cli/test_kanban_provider_slots.py` (НОВЫЙ) | 16 тестов, включая прогон РЕАЛЬНОГО `dispatch_once` |

## Приёмка — факты прогона

1. **Три занятых КТС ⇒ следующая карточка получает Letovo; четвёртая КТС — `ready` + `skipped_no_capacity`.**
   `test_third_kts_card_goes_to_letovo_and_the_fourth_full_queue_defers` — реальный `dispatch_once` с записывающим `spawn_fn`, проверяются и `assigned_provider/assigned_model` в БД.
   Пин не сдвигается очередью: `test_pin_never_moves_onto_the_queue_provider`, `test_a_full_pinned_provider_defers_instead_of_over_subscribing`.
2. **Ключ держится за прогоном; для КТС-карточки летовский keypool-гейт не применяется — прогоном.**
   `test_pool_gate_does_not_apply_to_a_kts_card` (`keypool_free_slots() == 0`, КТС-слот свободен ⇒ карточка спавнится);
   `test_the_key_is_held_for_the_run_and_released_at_the_end` (после `_end_run` колонки NULL).
3. **Существующие карточки с закреплением не изменились; конфиг без новых ключей = сегодняшнее поведение; тесты зелёные.**
   `test_migration_leaves_existing_pinned_cards_untouched` (снимок до/после `init_db` побитово равен, новые колонки NULL);
   `test_no_slot_config_keeps_the_global_key_pool_gate`; `test_absent_config_is_todays_behaviour`.

### Прогоны
- `tests/hermes_cli/test_kanban_provider_slots.py` — **16 passed**
- смежные: `test_kanban_dispatcher_capacity_telemetry`, `test_kanban_day_window`, `test_kanban_keypool_integration`, `test_kanban_block_kinds`, `test_kanban_dispatch_lock`, `tests/gateway/test_named_route_applies_card_key` — **104 passed**
- `test_kanban_db.py` — 129 passed, 2 failed **воспроизводятся на чистом main** (`/home/hermes/.hermes/hermes-agent`, c7122a2dd159): «cannot create restart-safe systemd scope … no current run id» — окружение без пользовательского D-Bus, к правке не относится.
- `python -m scripts.code_health --base HEAD~1` — **0 blocking, 0 advisory** (все allows с причинами).

## Как включить (решение владельца — намеренно не сделано)

Ключи в `~/.hermes/config.yaml` не добавлены: их отсутствие = сегодняшнее поведение (требование карточки).

```yaml
kanban:
  provider_order: [deepseek-kb, letovo]
  provider_slots:
    deepseek-kb: 3
    letovo: {day: 1, night: 6}
  provider_models:
    deepseek-kb: deepseek-v4-flash-local
  provider_day_window: ["08:00", "20:00"]
```

Пустой `provider_order`/`provider_slots` = очередь выключена. Лимит пула сужает только провайдера, которым владеет пул (`kanban-keypool.json: provider=letovo`).

## Что осталось

- Коммит не сделан: `git commit` в worktree падает на `Permission denied` для `.git/worktrees/t_4fa50d51/index.lock` (ACL профиля). Правки на месте; `git status` полный. Дерево дополнительно припарковано в `refs/hermes-wip/t_4fa50d51`.
- Живой конфиг владельца не менялся, живой диспетчер шлюза новый код не исполнял: приёмка машинная, на изолированной БД.
