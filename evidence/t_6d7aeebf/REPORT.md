# t_6d7aeebf — живая проверка доставки: карточка → файл в Telegram + journal

**Дата прогона:** 2026-12-03 01:22–01:40 MSK
**Исполнитель:** 15-sre-qa
**Вердикт: НЕ ПРИНЯТО.** Из трёх требуемых подтверждений нет двух; третье (journal) есть, но оно ложно-положительное.

---

## 1. Что было сделано (живой прогон, не имитация)

Карточка создана реальным CLI-путём `hermes kanban create` с подпиской десктопного канала
(`--notify-platform local --notify-chat-id local-…`), затем завершена `hermes kanban complete`
с `--metadata {"artifacts": [...]}` — то есть ровно тот путь, которым ходит обычная
десктопная карточка.

| Параметр | Значение |
|---|---|
| Карточка-носитель | **t_b83c12eb** |
| Создана | **2026-12-03 01:22:27 MSK** (`created_at` 1796250147) |
| Завершена (артефакт в payload) | **2026-12-03 01:22:37 MSK** |
| Подписка | `platform=local`, `chat_id=local-a58ad36f…b6914`, `notifier_profile=15-sre-qa`, `delivery_mode=notify+wake` |
| Артефакт | `/home/hermes/.hermes/kanban/workspaces/t_01ca29df/evidence/t_6d7aeebf/live-delivery-check.html` |
| Шлюз | PID 4004366, старт **2026-12-02 22:12:43 MSK**, `/api/health` → `ok:true, commit 4620f8c2594c2…` |

Снимок живой системы: `evidence/t_6d7aeebf/live-run-snapshot.json`.

---

## 2. Три подтверждения

### Подтверждение 1 — файл пришёл владельцу в Telegram: **НЕТ**

В логах шлюза **нет ни одной строки `[Telegram]`** по этой карточке:

```
$ grep -h 't_b83c12eb' /home/hermes/.hermes/profiles/*/logs/gateway.log
(пусто)

$ grep -h 't_b83c12eb' /home/hermes/.hermes/profiles/*/logs/delivery-journal.log
(пусто)
```

Единственное упоминание файла в telegram-контуре — ноль. Вместо доставки зафиксирован
**локальный** фолбэк, который файл не отправляет:

```
2026-12-03 01:22:40,579 WARNING gateway.platforms.base: [Local] send_document fallback:
native file send unavailable for
/home/hermes/.hermes/kanban/workspaces/t_01ca29df/evidence/t_6d7aeebf/live-delivery-check.html
```
(`profiles/15-sre-qa/logs/gateway.log`, та же строка продублирована в `errors.log`)

### Подтверждение 2 — строка `[Telegram] kanban owner mirror delivered`: **НЕТ**

Зеркало не сработало вообще. Ни в одном профиле нет записи `owner-mirror:*` по `t_b83c12eb`
(последняя подобная строка по другим карточкам — 2026-12-02T12:29:23Z, `t_942578a3`).
Причина — в §3.

### Подтверждение 3 — запись в `delivery-journal`: **ЕСТЬ, но ложная**

```
$ grep -h 't_b83c12eb' /home/hermes/.hermes/profiles/15-sre-qa/logs/notify-delivery.jsonl
{"ts": "2026-12-02T22:22:40Z", "task_id": "t_b83c12eb", "platform": "local",
 "chat_id": "local-a58ad36f…b6914", "subject": "01-orchestrator", "event_kind": "completed",
 "verdict": "delivered", "reason": "recipient-on-card", "artifacts": 1}
```

Строка утверждает `verdict: delivered` для файла, который не покидал хост. Обратите внимание:
`platform: local`, адресат — локальная сессия дашборда, а не Telegram. В
`profiles/15-sre-qa/logs/delivery-journal.log` файла **нет вообще** (`record_delivered`
пишет туда только при успехе/отказе зеркала — `gateway/owner_delivery_policy.py:314–323`).

---

## 3. Причина: живой шлюз крутит старую ревизию

| Факт | Значение | Локатор |
|---|---|---|
| Шлюз стартовал | 2026-12-02 **22:12:43** MSK | `systemctl --user show hermes-gateway -p ExecMainStartTimestamp` |
| Коммит в памяти шлюза | `4620f8c2594c2` | `/api/health` → `"commit"` |
| Коммит в дереве (HEAD) | `32418162860a4` от **01:12:57** | `git log -1` |
| Исправляющий коммит | `32418162860a4` «a channel without a native file transport is an unconfirmed upload, not a delivery» | — |

Коммит `32418162860a4` появился **на 3 часа позже** старта процесса и в рантайм не попал:
`/api/health` продолжает отдавать `4620f8c2594c2`.

Механизм потери на ревизии `4620f8c` (обе строки — исполняемый код живого шлюза):

1. `gateway/kanban_watchers.py:262` — у локального канала вызывается
   `adapter.send_document(...)`, а базовый `BasePlatformAdapter.send_document`
   (`gateway/platforms/base.py:3238–3243`) вместо отправки постит текстовое уведомление и
   возвращает **результат этого уведомления**, то есть `success=True`.
2. `gateway/kanban_watchers.py:265–267` — проверка `if result.success is False` не срабатывает,
   `failed` остаётся 0 → возврат `delivered:1`.
3. `gateway/kanban_owner_mirror.py:486,500` — `confirmed = outcome.startswith(("delivered:",
   "refused:"))` → `return None`: зеркало в Telegram **подавляется** как «копия уже доставлена».

Итог: файл не ушёл ни в дашборд, ни в Telegram, а оба журнала записали успех. Это ровно тот
класс тихой потери, который карточка и должна была поймать.

### Доказательство RED/GREEN инструментом, а не рассуждением

Проба `evidence/t_6d7aeebf/probe_rev_outcome.py` грузит `_deliver_kanban_artifacts` из
**произвольной ревизии** и драйвит его настоящим десктопным адаптером
`gateway.session_local.LocalSessionAdapter`:

```
$ python3 evidence/t_6d7aeebf/probe_rev_outcome.py 4620f8c2594c2 <artifact>
rev=4620f8c2594c2
attachment_outcome = delivered:1
mirror_would_fire = False          ← exit 1: тихая потеря

$ python3 evidence/t_6d7aeebf/probe_rev_outcome.py 32418162860a4 <artifact>
rev=32418162860a4
attachment_outcome = unconfirmed:1/1; transport cannot attach files
mirror_would_fire = True           ← exit 0: зеркало срабатывает
```

Код `32418162860a4` действительно исправляет поведение — но **он не загружен**.

---

## 4. Побочный дефект, обнаруженный этим же прогоном: петля повторов нотификатора

Подписка `local` на завершённую карточку не имеет receipt в `state.db`
(`receipt_missing`, `local_receipt:408`), поэтому `deliver_wake` отклоняется, а notifier
**откатывает claim и повторяет каждые ~5 секунд**:

```
2026-12-03 01:22:40,642 WARNING gateway.session_local_recovery: Local session local-a58ad36f…:
  receipt refused: storage_unavailable field=receipt_missing detail=no receipt in
  /home/hermes/.hermes/profiles/15-sre-qa/state.db at local_receipt:408
2026-12-03 01:22:40,643 ERROR gateway.platforms.base: [Local] Dropping inbound message:
  no gateway message handler is installed on this adapter.
```

```
$ grep -c 'wake deferred for t_b83c12eb' /home/hermes/.hermes/logs/gateway.log
139
$ grep -h 'wake deferred for t_b83c12eb' /home/hermes/.hermes/logs/gateway.log | sed -n '1p;$p'
2026-12-03 01:22:40,643 … claim rewound
2026-12-03 01:34:47,449 … claim rewound
```

139 строк за 12 минут. Механизм ограничителя в живом коде есть: `receipt_missing` входит в
`PERMANENT_REFUSAL_FIELDS` (`gateway/wake.py:67`), и ветка
`kanban_watchers_notifier.py:1329–1333` должна уводить такой отказ в `_wake_failed`. Она не
включилась: отказ пришёл как `WakeNotAccepted(reason=None, field=None)` (это видно в самой
строке `reason=None field=None`), то есть поле отказа не доехало из `session_local_recovery`
до исключения — и `None not in PERMANENT_REFUSAL_FIELDS`, поэтому каждый тик уходит в
`rewind()`. Петлю я остановил снятием подписки
(`hermes kanban notify-unsubscribe t_b83c12eb --platform local --chat-id local-…` → rc 0);
после 01:34:47 новых строк нет (проверено в 01:39).

---

## 5. Что это значит по критерию приёмки

Критерий: «все три подтверждения есть и относятся к одной и той же карточке».
Фактически: 1 из 3 относится к карточке, и это подтверждение — ложное.
**Проверка не может быть помечена успешной.**

Дефект не в правке `741869f93e8` (механизм зеркала на месте и работает, см. RED/GREEN выше),
а в том, что **живой процесс не перезапущен на исправленную ревизию**, и в том, что
класс «канал без файлового транспорта» до `32418162860a4` считался доставкой.

## 6. Точный следующий шаг

1. Перезапустить шлюз на дереве с `32418162860a4` (тихое окно, полномочие оркестратора):
   `systemctl --user restart hermes-gateway`, затем `curl -s http://127.0.0.1:9120/api/health`
   → ожидается `"commit": "32418162860a4…"`.
2. Повторить этот же прогон. Ожидаемое: `[Telegram] kanban owner mirror delivered` в
   `profiles/<notifier>/logs/gateway.log` + `owner-mirror:delivered:1_artifact(s)` в
   `delivery-journal.log` + файл в чате владельца.
3. Отдельно (дефект §4): 139-кратный повтор при `receipt_missing` на `local`-подписке —
   должен уходить в `_wake_failed`, а не в `rewind`.

Карточка повторного живого прогона уже существует и ждёт: **t_c30bcd09** (todo, 01-orchestrator).

## Артефакты

- `evidence/t_6d7aeebf/live-run-snapshot.json` — снимок: карточка, подписка, события, health, старт шлюза
- `evidence/t_6d7aeebf/live-delivery-check.html` — артефакт, который не дошёл
- `evidence/t_6d7aeebf/probe_rev_outcome.py` — RED/GREEN по ревизиям (exit 1 / exit 0)
- `evidence/t_6d7aeebf/probe_local_outcome.py` — исход на рабочей (исправленной) ревизии
