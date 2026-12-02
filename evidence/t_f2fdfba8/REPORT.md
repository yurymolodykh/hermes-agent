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
$ HERMES_PYTHON=…/t86-final2/.venv/bin/python3 scripts/run_tests.sh \
    tests/gateway/test_kanban_owner_mirror.py tests/gateway/test_kanban_owner_mirror_notifier.py \
    tests/gateway/test_owner_delivery_policy.py tests/gateway/test_kanban_artifact_recipient.py \
    tests/gateway/test_kanban_changes_requested_notifier.py tests/gateway/test_kanban_notifier.py
=== Summary: 6 files, 119 tests passed, 0 failed (100% complete) ===
```
(`evidence/t_f2fdfba8/kanban-suite-fixed.txt`; прогон выполнен каноническим раннером
`scripts/run_tests.sh`, как требует `tests/AGENTS.md`). Прямой `pytest -q` на тех же шести файлах
даёт тот же результат: 119 passed. Было 113 passed (до правки), стало 119 — шесть новых тестов.

### 4. RED до правки (доказательство, что тест ловит дефект)

Тот же новый тест на коде без правки (`gateway/*.py` из `741869f93e8`, тесты — рабочие):

```
E  AssertionError: only the deliverable may reach the owner's Telegram; service files must stay on the board
E  assert ['report.html', 'tool.py', 'data.json'] == ['report.html']
1 failed
```
(`evidence/t_f2fdfba8/red-before-fix.txt`)

### 5. Границы прогона: падения — среда, не правка (сверка поимённо)

Полный набор `tests/gateway/*kanban*.py` (30 файлов) в этой ветке: **193 passed, 35 failed,
7 errors** (`evidence/t_f2fdfba8/kanban-suite-rerun.txt`).

Контроль: тот же набор из девяти падающих файлов прогнан на **чистой базе `741869f93e8`**
(`git archive` в отдельное дерево, `evidence/t_f2fdfba8/baseline-failfiles.txt`):
**22 passed, 35 failed, 7 errors** — ровно те же 42 записи.

Поимённая сверка множеств (списки нормализованы снятием сообщения после ` - `):

```
$ diff base-fails.txt fixed-fails.txt
FAILURE SETS IDENTICAL          # 42 = 42, ни одного нового имени
```
(`evidence/t_f2fdfba8/base-fails.txt`, `fixed-fails.txt`). Ни один падающий тест правку не
трогает: ни один из девяти файлов не импортирует `kanban_owner_mirror` / `owner_delivery_policy`.

Причины падений вне правки (обе среды, разобраны по телам из `kanban-suite-rerun.txt`):

- 27 падений и все 7 setup-ошибок — `TEST BUG: file I/O against the REAL hermes home`
  (`tests/home_io_guard.py:160`): гард срабатывает на путь воркtree
  (`…/.git/worktrees/t_f2fdfba8/hermes-update-pull`) — артефакт запуска из worktree, не кода;
- 8 падений — `PermissionError: [Errno 13] error while attempting to bind on address
  ('127.0.0.1', 0)`: ACL профиля запрещает bind сокета (`test_kanban_recovery.py`,
  `test_session_kanban.py::test_real_dispatcher_lifecycle`).

Других причин нет: 27 + 8 = 35 падений и 7 setup-ошибок, разбор по телам — 35/35 блоков
попали в две эти категории.

Прежняя запись о «10 падениях» относилась к узкому `-k kanban` без файлов, падающих на
worktree-пути; здесь набор расширен до всех 30 файлов и сверен с базой поимённо.

## Ревизия

Правка в ветке `wt/t_f2fdfba8` (worktree `.worktrees/t_f2fdfba8`), коммиты `wip(auto)` подхватывает
ops-autocommit на каждом шаге. Проверенная ревизия — **`e2df57288ad03edf1c0ada8637d30e49243cb8ee`**
(HEAD на момент сдачи; gateway-код в ней тот же, что в `a11e154f`), коммит, внёсший саму правку
зеркала, — `f25ebfa8fe5f`; база — `741869f93e8` (через merge `58d51d027c1c`).
Контроль содержимого HEAD: `git show HEAD:gateway/kanban_owner_mirror.py | grep -c _apply_owner_artifact_gate`
→ 2; `git show HEAD:gateway/owner_delivery_policy.py | grep -c 'def owner_delivery_config'` → 1;
`git diff --quiet a11e154f..HEAD -- gateway/` → без вывода (код с момента первого прогона не менялся,
изменения после — только тесты-формат и evidence).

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
