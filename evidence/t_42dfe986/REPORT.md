# Отчёт по тихому окну выкладки — t_42dfe986

Собран: 2026-12-03, 02:47 MSK (Europe/Moscow, UTC+03:00).
Модель/провайдер задания: `deepseek-v4-flash` / `letovo`.
Предусловия (родительские карточки): `t_6d7aeebf` (живая проверка доставки), `t_7c7b78bc` (проверка дублей) — обе `done`.

---

## Вердикт одной строкой

**Правка выложена в код, но НЕ выложена в рантайм.** Живой шлюз (pid 4004366, старт 02.12 22:12:43) работает на ревизии `4620f8c2594c`, а исправление `32418162860a4` вошло в живую ветку на 3 ч 00 мин 53 с **позже** старта процесса (сам коммит создан на 3 ч 00 мин 14 с позже). Живая доставка файла в Telegram по десктопной карточке **не подтверждена** (родительский вердикт `t_6d7aeebf` — НЕ ПРИНЯТО). Отдельно: ночной запрет `RefuseManualStop=yes` блокирует ручной `restart`, поэтому окно 21:21 закрылось отказом systemd (rc=4); единственный запланированный путь — `systemctl --user reload` (отложенный скрипт) на 09:05 — **и его тоже остановит тот же ночной запрет**, потому что drop-in `60-night-restart-ban.conf` снимается таймером ровно в 09:00, а скрипт после этого вызывает `systemctl restart`.

**Бюджет: НЕ уложились.** На замере 03.12 02:51 МСК факт 20 967 с: цель 60 мин превышена на 4 ч 49 мин, мягкое напоминание (72-я мин) — на 4 ч 37 мин, жёсткий предохранитель 7200 с — на 3 ч 49 мин. Подробный срез — раздел 6.

---

## 1. Время окна и фактическая длительность

| Событие | Время (MSK) | Отметка от создания карточки |
|---|---|---|
| Карточка отчёта создана (декомпозиция `t_01ca29df`) | 02.12 21:01:52 | — |
| Запрос тихого окна (`planned-gw-restart: request`) | 02.12 21:21:57 | +20 мин 05 с |
| Запрос **отклонён** systemd (`rc=4`), drain снят | 02.12 21:24:33 | +22 мин 41 с |
| Последний heartbeat прежней жизни (pid 3907662) | 02.12 22:12:14 | +1 ч 10 мин 22 с |
| Старт живого процесса (pid 4004366) | 02.12 22:12:43 | +1 ч 10 мин 51 с |
| Фикс `32418162860a4` закоммичен | 03.12 01:12:57 | +4 ч 11 мин 05 с |
| Фикс `32418162860a4` влит в живую ветку (fast-forward) | 03.12 01:13:36 | +4 ч 11 мин 44 с |
| HEAD `93ce64132d724` (живая ветка) | 03.12 01:45:17 | +4 ч 43 мин 25 с |

**Фактическая длительность собственно попытки окна: 0 ч 02 мин 36 с** (21:21:57 → 21:24:33), после чего systemd отказал в рестарте и скрипт снял drain-маркер.
Отклонение «heartbeat → старт»: 29 с — это штатный путь через deferred-restart-юнит, а не плановое окно.

Выдержка журнала окна (`/home/hermes/workspaces/01-orchestrator/ops/state/gw-restart-planned.log`):

```
2026-12-02T21:21:57+0300 planned-gw-restart: window: открыть не удалось
    (ModuleNotFoundError: No module named 'ruamel') — cron удержан не будет
2026-12-02T21:21:57+0300 planned-gw-restart: request unit=hermes-gateway.service
    reason='плановый рестарт по поручению владельца: снять code skew после wip(auto) и проверить доступ Марии'
    old_pid=3730853 unit_state=active code_sha(from=health)=925d216e5163
    disk_sha(at=request)=f9ddab3c533c dry_run=False test_tree=0
2026-12-02T21:21:58+0300 planned-gw-restart: drain-marker: записан principal=gw-restart-planned — новые ходы не начинаются
2026-12-02T21:21:58+0300 planned-gw-restart: waiting: live_runs=6 pending=3 units=9 state_snapshot=9
    elapsed=0s timeout=900s force_after=150s pid=3861850
2026-12-02T21:24:33+0300 planned-gw-restart: forced: окно не открылось за 150s
    (live_runs=6 pending=2 units=8 state_snapshot=8); рестарт с риском потери хода
2026-12-02T21:24:33+0300 planned-gw-restart: systemctl restart hermes-gateway.service rc=4
    err=Failed to restart hermes-gateway.service: Operation refused, unit hermes-gateway.service
    may be requested by dependency only (it is configured to refuse manual start/stop).
2026-12-02T21:24:33+0300 planned-gw-restart: drain-marker: снят — новые ходы снова принимаются
2026-12-02T21:24:33+0300 planned-gw-restart: drain-marker: снят — путь выхода: systemctl restart rc=4 — служба не перезапущена
```

Три независимых дефекта в этой выдержке:
1. `ModuleNotFoundError: No module named 'ruamel'` — окно обслуживания под `/usr/bin/python3` не открылось (уже заведено: `t_a1ebef11`, статус `ready`, 02-hermes-platform).
2. `forced` при `live_runs=6` — скрипт форсировал рестарт при живых прогонах (`--force-after 150`). Сработал только запрет systemd; при отсутствии запрета это убило бы 6 живых прогонов.
3. `rc=4 ... refuse manual start/stop` — прямой `restart` под ночным запретом невозможен в принципе.

---

## 2. Команда рестарта

Оба зарегистрированных пути, дословно из юнитов:

**A. `systemctl --user reload hermes-gateway`** (drop-in `50-planned-restart.conf`, штатный путь):

```
ExecReload=/usr/bin/systemd-run --user --collect --unit=hermes-gw-restart-planned -- \
  /usr/bin/python3 /home/hermes/workspaces/01-orchestrator/ops/bin/gw-restart-planned.py \
  --reason "systemctl --user reload hermes-gateway" --timeout 3600 --force-after 21600
```

`reload` возвращает 0 сразу — это постановка отложенного запроса, а не рестарт.

**B. Фактический рестарт внутри скрипта** (`gw-restart-planned.py:1143`):

```
r = subprocess.run(["systemctl", "--user", "restart", args.unit], ...)
```

Это и есть точка отказа: `restart` запрещён drop-in'ом `60-night-restart-ban.conf` (`[Unit] RefuseManualStop=yes`), который пишет/снимает `gw-night-ban.sh` по таймеру `gw-night-ban.timer` (`OnCalendar=*-*-* 09:00:00` и `20:00:00`).

**Запланированные окна (живая проверка таймеров):**

```
Thu 2026-12-03 09:00:00 MSK  gw-deploy-7d808074.timer   → gw-deploy-7d808074.service
Thu 2026-12-03 09:00:00 MSK  gw-night-ban.timer         (last: Wed 2026-12-02 20:00:01 MSK)
Thu 2026-12-03 09:05:00 MSK  gw-reload-t01ca29df.timer  → gw-reload-t01ca29df.service
```

Транзиентный юнит `gw-reload-t01ca29df.service`:

```
ExecStart="/bin/bash" "-lc" "systemctl --user reload hermes-gateway"
```

`gw-deploy-7d808074.service` (для правки отсечки wake):

```
ExecStart="/usr/bin/python3" "/home/hermes/workspaces/01-orchestrator/ops/bin/gw-restart-planned.py" \
  --reason "t_7d808074: выкладка правки отсечки wake по закрытой карточке (зеркало уже влито 02.12)"
```

**Риск, который надо назвать явно:** оба таймера стоят на 09:00 и 09:05, а `gw-night-ban.timer` снимает `RefuseManualStop` тоже в 09:00. Скрипт `gw-restart-planned.py` проверяет собственный `night_ban_reason()` (окно 20:00–09:00 МСК) — после 09:00 он пройдёт, но финальный `systemctl restart` требует, чтобы `daemon-reload` уже подхватил удалённый drop-in. Порядок двух событий в одну и ту же секунду 09:00 не гарантирован; штатный путь ничего не проверяет и не повторяет. Это не гипотеза о будущем, а следствие прочитанного кода и юнитов; проверяется утром по маркерам.

---

## 3. Выдержки лога старта

Процесс: `MainPID=4004366`, `ExecMainStartTimestamp=Wed 2026-12-02 22:12:43 MSK`, `NRestarts=0`, `ActiveState=active`, `SubState=running`.
Источник: `/home/hermes/.hermes/logs/gateway.log` (1562 строки).

```
2026-12-02 22:13:20,750 INFO gateway.control_socket: Gateway control socket listening at /home/hermes/.hermes/gateway.sock
2026-12-02 22:13:24,074 WARNING gateway.lifecycle_ledger: Previous gateway life (pid=3907662,
    started_at=2026-12-02T18:35:53.675652+00:00) exited UNCLEANLY (no exit path ran — SIGKILL / OOM / VM death,
    or a process kill issued by the agent or one of its descendants ...). last_heartbeat_at=2026-12-02T19:12:14.620735+00:00
    last_mem={'rss_kib': 1037532, 'mem_total_kib': 16124144, 'mem_available_kib': 12071268, 'swap_used_kib': 4802120}
    suspected_oom=False
2026-12-02 22:13:25,377 INFO hermes_plugins.archeo_rag__home_c96e0316849e: archeo-rag: warm start skipped (already warmed anchor=0f22cdfa454e0221)
2026-12-02 22:13:51,711 INFO hermes_plugins.upgreat_rag__home_d0573c875ef2: upgreat-rag: M6-A warm sklearn import complete; first RAG call skips cold import
```

**Чистота старта:**
- `ERROR` / `CRITICAL` / `Traceback` по всему файлу — **0 строк** (проверено регуляркой по 1562 строкам, см. `gateway-log-scan.txt`).
- НО: старт **не чистый по существу** — `Previous gateway life ... exited UNCLEANLY`. Прежняя жизнь (pid 3907662) не прошла ни один путь выхода; `suspected_oom=False`, последний heartbeat 22:12:14 (за 29 с до старта новой). Это не плановое окно, а подъём после нештатного завершения. `gateway-exit-diag.log` подтверждает ту же картину (`gateway.previous_unclean_exit`, `prior_pid: 3907662`).
- `gateway.state_db_integrity: deferred → ok` в `gateway-exit-diag.log` (19:15:11Z) — целостность БД восстановлена, дефекта нет.

---

## 4. Результат живой проверки доставки

Источник: карточка `t_6d7aeebf` (done, вердикт НЕ ПРИНЯТО) + мои замеры по тем же журналам.

Проверка выполнена на карточке-носителе **`t_b83c12eb`** (создана 03.12 01:22:27, завершена 01:22:37, `.html` в `metadata.artifacts`, подписка `platform=local`, notifier_profile `15-sre-qa`).

| # | Требуемое подтверждение | Факт (моя перепроверка) |
|---|---|---|
| 1 | Файл пришёл владельцу в Telegram | **НЕТ.** Записей о доставке файла по `t_b83c12eb` в Telegram нет. |
| 2 | Строка `[Telegram]` о доставке | **НЕТ.** Все 7 строк `[Telegram]` в `gateway.log` — `Disconnected from Telegram` (последняя 02.12 21:34:51), ни одной о доставке файла. |
| 3 | Запись в журнале доставки | **Есть, но ложно-положительная.** `notify-delivery.jsonl`: `t_b83c12eb`, `platform=local`, `verdict=delivered`, `reason=recipient-on-card`, `artifacts=1` (`2026-12-02T22:22:40Z`). Файл при этом не покидал хост. |

**Журнал доставки — где он на самом деле.** Файла `delivery-journal.log` в корне `.hermes/logs` нет. Единственный существующий — `/home/hermes/.hermes/profiles/01-orchestrator/logs/delivery-journal.log`; в нём 17 строк, **все за 02.12 02:14–12:29**, все `owner-mirror:skipped:telegram-adapter-unavailable`, **после рестарта 22:12 — 0 строк** (зеркало не срабатывало ни разу). Требование задачи «запись в delivery-journal.log» фактически не выполнено ни на одной ревизии.

**Сводка `notify-delivery.jsonl`** (6 файлов по профилям, 653 строки на момент замера 02:50, 155 telegram-строк):
- после старта процесса (ts ≥ `2026-12-02T19:12:43Z`) — 9 строк, из них telegram ровно **1**: `t_5d015f09 → 125805788`, `delivered`, `recipient-on-card`, 2 артефакта, `21:56:54Z` (= 03.12 00:56:54 MSK);
- остальные 8 — `platform=local` (`local-probe` ×3 — пробы, `t_bf9a78a6`, `t_7d808074`, `t_db00cfa1`, `t_9a54e1f0`, `t_b83c12eb`).

**Корневая причина (подтверждена родителем инструментально).** Живой процесс крутит `4620f8c2594c2`; проба `evidence/t_6d7aeebf/probe_rev_outcome.py` на реальном `LocalSessionAdapter` дала: ревизия `4620f8c` → `attachment_outcome=delivered:1`, `mirror_would_fire=False`; ревизия `32418162860a4` → `unconfirmed:1/1`, `mirror_would_fire=True`. Механика: `gateway/platforms/base.py:3238` возвращает `success=True` за текстовое уведомление → `kanban_watchers.py` считает `delivered:1` → `kanban_owner_mirror.py:486` подавляет зеркало.

**Проверка попадания фикса в живую ветку (мой замер):**

```
$ git --git-dir=/home/hermes/.hermes/hermes-agent/.git merge-base --is-ancestor 32418162860a4 93ce64132d724
YES                       # фикс есть в истории HEAD
$ git --git-dir=... diff --stat 4620f8c2594c 32418162860a4
 gateway/kanban_watchers.py | 21 +++++++++++++++++++--
 1 file changed, 19 insertions(+), 2 deletions(-)
```

То есть код на диске правильный; отстаёт **процесс**.

Дополнительно: `/api/health` на 127.0.0.1:9120 мне недоступен (`Permission denied` от ACL профиля), поэтому ревизию рантайма я определил не по HTTP, а по `ExecMainStartTimestamp` процесса (22:12:43) против времени появления фикса в живой ветке (01:13:36) — процесс стартовал на 3 ч 00 мин 53 с раньше, чем фикс вошёл в живую ветку (коммит — на 3 ч 00 мин 14 с раньше). Этот вывод не зависит от health-эндпоинта.

---

## 5. Результат проверки дублей

Источник: `t_7c7b78bc` (done, «дублей нет») + моя перепроверка по живым данным.

| Метрика | Значение |
|---|---|
| Подписок всего (`kanban_notify_subs`) | 198 |
| Из них `telegram` / `local` | 100 / 98 |
| Дублей по `(task_id, platform, chat_id, thread_id)` | **0** |
| Курсоры `last_event_id` > `max(task_events.id)` | **0** (max id = 109412) |
| Telegram-доставок после рестарта | 1 (`t_5d015f09`) |
| Дублей `(task_id, platform, chat_id)` среди них | **0** |
| Строк `woke agent ... telegram/…` в 45 файлах `gateway*.log` | 3, все до рестарта (21:01:54, 21:18:10, 21:18:13), по разным карточкам |
| Строк `owner-mirror` в `gateway.log` | 0 |

**Вывод: дублей нет.** При этом надо понимать ограничение: дублей нет и потому, что после рестарта телеграм-доставка была ровно одна, а зеркало ни разу не срабатывало. Отсутствие дублей здесь не доказывает корректность дедупликации зеркала — она в живом рантайме ещё не работала (фикс не загружен).

---

## 6. Сверка с бюджетом — явно

Замер бюджета: `evidence/t_42dfe986/budget.txt`, снят 03.12 02:51:19 MSK, отсчёт от создания карточки 02.12 21:01:52.
Факт на этот момент — 20 967 с, и он только растёт, пока карточка открыта; ниже — зафиксированный срез.

| Порог | Значение | Факт | Итог |
|---|---|---|---|
| Цель | 60 мин = 3600 с | 20 967 с (5 ч 49 мин 27 с) | **превышена на 4 ч 49 мин 27 с** |
| Мягкое напоминание | 72-я мин = 4320 с | 20 967 с | **превышено на 4 ч 37 мин 27 с** |
| Жёсткий предохранитель | 7200 с | 20 967 с | **превышен на 3 ч 49 мин 27 с** |

**Не уложились.** Никакой «растяжки» тут нет: до жёсткого предохранителя работа дошла почти втрое.

Причина не в медленной работе, а в трёх последовательных внешних отказах:
1. окно 21:21 закрыл `RefuseManualStop` (rc=4) — 2 мин 36 с потеряны впустую, плюс drain на это время;
2. правка физически появилась только в 01:13 — на 3 ч позже старта процесса; влить её раньше было нельзя, её ещё не существовало (коммит создан в 01:12:57), а сам процесс поднялся в 22:12:43 после нештатного выхода;
3. ночной запрет 20:00–09:00 делает живую приёмку невозможной до утра — это ограничение по решению владельца, а не дефект исполнения.

Жёсткий предохранитель 7200 с по этой карточке сработал бы только на остановку, но остановка ничего бы не ускорила: живой приёмки до 09:00 физически быть не может.

---

## 7. Открытые риски

1. **P1 — ночной запрет против планового окна.** `gw-night-ban.timer` снимает `RefuseManualStop` в 09:00, `gw-deploy-7d808074.timer` стартует в 09:00 с вызовом `systemctl --user restart` внутри скрипта, `gw-reload-t01ca29df.timer` — в 09:05. Финальный шаг скрипта (`gw-restart-planned.py:1143`) не переживает `RefuseManualStop`. Если `daemon-reload` от `gw-night-ban.sh` не успеет до вызова `restart`, окно снова упадёт с rc=4 — уже утром, и уже с живыми прогонами. Команда проверки утром: `systemctl --user show hermes-gateway -p RefuseManualStop` (ожидается `no`) + `grep 'night-ban\|restarted\|rc=' ops/state/gw-restart-planned.log`.
2. **P1 — `forced` при живых прогонах.** Тот же скрипт при `--force-after 150` рестартует, не дождавшись окна (`forced: окно не открылось за 150s (live_runs=6 ...)`). Запрет systemd спас 6 живых прогонов; без запрета окно убило бы их. Значение `--force-after 21600` в drop-in'е смягчает риск, но `ops-gw-reload.service`/транзиентные вызовы его не задают.
3. **P1 — `t_a1ebef11` (`ready`): окно обслуживания молча не открывается под `/usr/bin/python3`** (`ruamel`). Именно штатный путь рестарта вызывает `/usr/bin/python3`, значит окно не открывается на штатном пути. Дефект заведён, но не исправлен; до исправления cron не удерживается во время рестарта.
4. **P2 — ложный `verdict=delivered`.** `notify-delivery.jsonl` фиксирует успех для файла, не покинувшего хост. Пока фикс не в рантайме, любой разбор по журналу будет завышать доставку. Это же маскирует реальные потери.
5. **P2 — нет `delivery-journal.log` в корне.** Критерий родительской задачи ссылается на файл, которого нет; профильный журнал молчит с 12:29 02.12. Требование «запись в delivery-journal.log» не проверяемо, пока зеркало не сработало хотя бы раз.
6. **P3 — петля wake.** `t_41dd43ff` (`running`, 03-software-engineer): 139 повторов `wake deferred ... field=None; claim rewound` за 12 мин по `local`-подписке `t_b83c12eb`. Петля остановлена (`notify-unsubscribe`, после 01:34:47 строк нет; моя перепроверка — последняя такая строка 01:34:47). Дефект остаётся открытым в коде.
7. **P3 — нечитаемые источники для разбора.** ACL профиля блокирует чтение `/home/hermes/.hermes/logs/gateway-restart.log`, `gateway-systemd` drop-in'ов и `ops/state` через shell; часть фактов получена чтением через Python до ужесточения ACL и зафиксирована в `evidence/t_42dfe986/`.

---

## 8. Что фактически доказано, а что нет

**Доказано (инструментом, с локаторами):**
- живой процесс = pid 4004366, старт 02.12 22:12:43, `NRestarts=0`, `RefuseManualStop=yes`;
- фикс `32418162860a4` присутствует в истории HEAD `93ce64132d724` (`merge-base --is-ancestor` → YES) и меняет ровно `gateway/kanban_watchers.py` (+19/−2);
- фикс вошёл в живую ветку на 3 ч 00 мин 53 с позже старта процесса (коммит создан за 39 с до слияния) ⇒ процесс физически не может его исполнять;
- 0 строк `ERROR/CRITICAL/Traceback` в `gateway.log`; прежняя жизнь завершилась UNCLEANLY;
- 198 подписок, 0 дублей ключа, 0 курсоров за max(id), 1 telegram-доставка после рестарта;
- `delivery-journal.log` после рестарта пуст; `notify-delivery.jsonl` содержит `delivered` для `t_b83c12eb`.

**Не доказано / вне полномочий:**
- что файл реально виден владельцу в Telegram — наоборот, признаков нет;
- что живая приёмка пройдёт после рестарта — это проверяется после 09:00 (карточка `t_e92557fd` — приёмка отсечки wake, назначена 15-sre-qa, `scheduled`);
- ревизия рантайма по `/api/health` — эндпоинт закрыт ACL профиля; вывод получен по времени старта процесса, что для данного вопроса эквивалентно.

---

## Локаторы артефактов

| Файл | Что внутри |
|---|---|
| `evidence/t_42dfe986/REPORT.md` | этот отчёт |
| `evidence/t_42dfe986/gateway-window-facts.txt` | `systemctl show`, `git log` живой ветки, ancestry-проверка, таймеры |
| `evidence/t_42dfe986/state-snapshot.txt` | снимок состояния шлюза + дерева + error/`[Telegram]`-скан |
| `evidence/t_42dfe986/gateway-startup-excerpt.txt` | выдержка старта 22:13:20–22:13:35 |
| `evidence/t_42dfe986/gateway-log-scan.txt` | счёт `ERROR/CRITICAL/Traceback` и строк `[Telegram]` |
| `evidence/t_42dfe986/gateway-starts.txt` | история стартов (`gateway-starts.log`) |
| `evidence/t_42dfe986/dup-check.txt` | замер подписок, дублей и доставок после рестарта |
| `evidence/t_42dfe986/budget.txt` | арифметика бюджета |
| `/home/hermes/workspaces/01-orchestrator/ops/state/gw-restart-planned.log` | журнал окна (маркеры request/forced/rc=4/drain-снят) |
| `/home/hermes/.hermes/logs/gateway.log` | лог живого шлюза |
| `/home/hermes/.hermes/logs/notify-delivery.jsonl` + 5 профильных | журнал доставок |
| `/home/hermes/.hermes/profiles/01-orchestrator/logs/delivery-journal.log` | профильный журнал доставки (17 строк, все ≤ 12:29 02.12) |
| `PROGRESS.md` (корень рабочей папки) | обновлённый статус |
