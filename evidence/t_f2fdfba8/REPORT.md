# t_f2fdfba8 — зеркало в Telegram больше не шлёт служебные файлы десктопной карточки

Исправлен дефект приёмки `t_c608971e` (критерий 4, ПРОВАЛ): правка `741869f93e8` чинила доставку
итогового артефакта десктопной карточки в Telegram владельца, но обходила правило владельца
(`t_bb0b19fc`) — вместе с `report.html` уходили `side.py/.json/.md/.sh/.log/.slice`.

## Корень (подтверждён кодом, не по описанию)

Гейт артефактов был привязан к платформе подписки-**источника**:
`kanban_watchers_notifier.py:940` → `policy_active = owner_policy.covers(self.platform_str)`,
а `OwnerDeliveryConfig.platforms = ("telegram",)`. На `local`-подписке `policy_active=False`,
`_policy_artifact_payload` не вызывается, payload не сужается — и зеркало
(`kanban_owner_mirror.py:510 _artifact_paths(...)`) отправляло набор целиком.

Смысл правила — «что попадает в Telegram владельца», значит гейт принадлежит платформе
**назначения** (зеркало всегда шлёт в Telegram), а не источнику.

## Что изменено

`gateway/kanban_owner_mirror.py`
- новый `_apply_owner_artifact_gate(...)`: сужает набор тем же
  `owner_delivery_policy.deliverable_artifacts(entries, config.artifact_extensions, payload=...)`,
  сохраняя escape hatch `final: true`;
- каждый отсечённый файл журналируется `record_suppressed(..., reason="service:extension:<ext>")`
  в тот же `delivery-policy-suppressed.log` с `platform="telegram"`;
- вызов гейта стоит после дедупликации и до `send_document`; если после сужения ничего не
  осталось — `owner-mirror:skipped:no-deliverable-artifact` (не пустая «доставка»);
- журнальная строка доставки теперь печатает число подавленных служебных файлов;
- шапка модуля больше не утверждает обратное («extension list не трогается»).

`gateway/owner_delivery_policy.py`
- `owner_delivery_config()` — чтение `kanban.owner_delivery_policy` на каждом вызове (живой
  откат `enabled: false`; нечитаемый конфиг → дефолты, а не сбой доставки).

`tests/gateway/test_kanban_owner_mirror.py` (+4 теста) и
`tests/gateway/test_kanban_owner_mirror_notifier.py` (+2 теста):
десктопная карточка с `report.html + tool.py + data.json` → `telegram.documents == [report.html]`,
подавленные — `service:extension:.py` / `.json`; `final: true` проходит; «только служебные файлы» →
журналируемый skip; откат политики (`enabled: false`) возвращает прежнее поведение.

`gateway/session_local.py` не тронут; telegram-гейт не ослаблен (контрольный probe ниже).

## Приёмка (фактические прогоны)

### 1. Probe дефекта — теперь exit 0

```
$ PYTHONPATH=. TZ=UTC python3 evidence/t_c608971e/probe_c4_desktop_service_extensions.py
task: t_1bc30a75   # id генерируется пробой заново на каждом прогоне
доставлено в Telegram: ['report.html']
служебных файлов в Telegram: []
delivery-journal.log:
  {..., "platform": "telegram", "chat_id": "125805788", "reason": "owner-mirror:delivered:1_artifact(s)"}
delivery-policy-suppressed.log:
  {..., "reason": "service:extension:.py"}
  {..., "reason": "service:extension:.json"}
  {..., "reason": "service:extension:.md"}
  {..., "reason": "service:extension:.sh"}
  {..., "reason": "service:extension:.log"}
  {..., "reason": "service:extension:.slice"}

КРИТЕРИЙ 4 (десктопная карточка): ПРОЙДЕНО
probe_exit=0
```
Полный вывод: `evidence/t_f2fdfba8/c4-desktop-fixed.txt`.

### 2. Контроль telegram-гейта не сломан

```
$ PYTHONPATH=. python3 evidence/probe_c4_extension_gate.py   → exit 0
{"artifacts": ["/tmp/report.html"]}
```
(`evidence/t_f2fdfba8/c4-telegram-control.txt`) — из четырёх файлов уходит только `report.html`.

### 3. Обязательный набор pytest — 119 passed, 0 failed

```
$ PYTHONPATH=. TZ=UTC pytest tests/gateway/test_kanban_owner_mirror.py \
    tests/gateway/test_kanban_owner_mirror_notifier.py tests/gateway/test_owner_delivery_policy.py \
    tests/gateway/test_kanban_artifact_recipient.py tests/gateway/test_kanban_changes_requested_notifier.py \
    tests/gateway/test_kanban_notifier.py -q
119 passed in 37.15s
```
Было 113 passed (до правки), стало 119 — шесть новых тестов.

### 4. RED до правки (доказательство, что тест ловит дефект)

Тот же новый тест на коде без правки (`gateway/*.py` из `741869f93e8`, тесты — рабочие):

```
E  AssertionError: only the deliverable may reach the owner's Telegram; service files must stay on the board
E  assert ['report.html', 'tool.py', 'data.json'] == ['report.html']
1 failed
```
(`evidence/t_f2fdfba8/red-before-fix.txt`)

### 5. Границы прогона: 10 падений — среда, не правка

`tests/gateway -k kanban` в стволе: **237 passed, 10 failed** (`evidence/t_f2fdfba8/kanban-suite-fixed.txt`).
Те же 10 падают на нефиксированном коде `741869f93e8` (7 passed / 10 failed,
`baseline-env-failures.txt`) — регрессии нет. Причины падений вне правки:

- `test_kanban_recovery.py` (3), `test_session_kanban.py::test_real_dispatcher_lifecycle` (5) —
  `PermissionError: [Errno 13]` при `bind(('127.0.0.1', 0))`: ACL профиля запрещает bind сокета;
- `test_kanban_wake_acceptance.py` (1), `test_kanban_multiplex_served_profile_parity.py` (1) —
  `TEST BUG: file I/O against the REAL hermes home` (гард теста против живого `~/.hermes`).
- 3 файла `test_feishu_*` не собираются (`ValueError: lark_oapi.__spec__ is not set`) — исключены
  из прогона, к правке отношения не имеют.

## Ревизия

Правка в ветке `wt/t_f2fdfba8` (worktree `.worktrees/t_f2fdfba8`), коммиты `wip(auto)` подхвачены
реестр подхватывает каждый шаг ops-autocommit; проверенная ревизия — **`a11e154fb2053c4dd399cc5ee038255049b8c38c`**
(2026-12-02 18:22 MSK), на ней выполнены оба прогона приёмки ниже. Коммит, внёсший саму правку
зеркала, — `f25ebfa8fe5f`; база — `741869f93e8` (через merge `58d51d027c1c`).
`git show HEAD:gateway/kanban_owner_mirror.py | grep -c _apply_owner_artifact_gate` → 2,
`git show HEAD:gateway/owner_delivery_policy.py | grep -c 'def owner_delivery_config'` → 1,
оба новых теста присутствуют в `HEAD`.

Файлы правки (относительно `741869f93e8`, только нужные):

```
gateway/kanban_owner_mirror.py
gateway/owner_delivery_policy.py
tests/gateway/test_kanban_owner_mirror.py
tests/gateway/test_kanban_owner_mirror_notifier.py
evidence/t_f2fdfba8/  (этот отчёт и выводы прогонов)
```

## Ограничения / ручная проверка

- `git commit`/`git checkout` из-под профиля падают на `index.lock` (ACL не пускает запись в общий
  `.git`); коммиты делает ops-autocommit. На содержимое и на приёмку это не влияет.
- Наблюдение «файл пришёл в личный Telegram владельца» агенту недоступно: доставка подтверждена
  транспортом адаптера и журналами (`owner-mirror:delivered:1_artifact(s)`), не экраном
  пользователя → `manual_review` после выкладки.
- Слияние в основную ветку и рестарт гейтвея — карточки `t_01ca29df` / `t_e2d2169c`, не эта.
