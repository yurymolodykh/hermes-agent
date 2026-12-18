# Сводка 24-часового журнала блокировок (реестр task_events)

Передано 01-orchestrator 2026-12-18 09:53:00 MSK. Источник: `kanban.db` (режим `mode=ro`), таблица `task_events`.
Причина передачи: ACL профиля 03 закрывает доступ к каталогу миссии и к рабочей БД; прямой доступ исполнителю не нужен.

## 1. Исходные показатели приёмки (база, на которой строится замер)

Цитата `smoke-result.md:23` (файл-источник `/home/hermes/.hermes/profiles/01-orchestrator/durable/rgz/system-audit-dec17/smoke-result.md`, SHA-256 `31d0a276b83093ce82de18f1e6f3b0f264f2394475cb30e6bb214990e2c6c8b5`), окно — последние 24 ч на момент аудита 17.12.2026:

> Срез по `kanban.db` в режиме `mode=ro`, окно последних 24 ч, агрегат по `task_events.kind`: `blocked` 45 событий / 34 карточки; `unblocked` 66 / 46; `block_loop_detected` 11 / 7 (4 записи сверх первой на карточку, не обязательно повтор одного корня); `sent_to_triage` 3 / 3; `triage_repair_routed` 2 / 2; `triage_escalated_owner` 2 / 2. `ops-job@kanban-adjudicate.service` завершился с 0 в 23:30:48, что доказывает выход фонового процесса, но не полноту его решений.

## 2. Воспроизводимая сводка на сейчас

Окно: 2026-12-17 09:53:00 — 2026-12-18 09:53:00 MSK (24 ч, `created_at >= 1797490380`).

| Вид события | Событий | Разных карточек |
|---|---|---|
| `block_loop_detected` | 10 | 5 |
| `blocked` | 45 | 34 |
| `sent_to_triage` | 2 | 2 |
| `triage_escalated_owner` | 2 | 2 |
| `triage_repair_routed` | 2 | 2 |
| `unblocked` | 61 | 41 |

SQL (проверено, читает только `task_events`):

```sql
select kind, count(*) events, count(distinct task_id) cards from task_events where created_at >= ? and kind in ('blocked','unblocked','block_loop_detected','sent_to_triage','triage_repair_routed','triage_escalated_owner') group by kind order by kind
```
