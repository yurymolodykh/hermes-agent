# t_5d015f09 — GO/NO-GO по выкладке правки зеркала итоговых артефактов

Дата сведения: 2026-12-03 00:55 MSK. Исполнитель: 15-sre-qa.
Объект проверки: правка `e2df57288ad0` (ветка `wt/t_f2fdfba8`, база `741869f93e8`),
файлы `gateway/kanban_owner_mirror.py`, `gateway/owner_delivery_policy.py`, + 6 тестов.
Живое дерево `/home/hermes/.hermes/hermes-agent` (HEAD `4620f8c2594c`, `feature/multiuser-access`)
содержит ровно эту версию файлов — сверено хешем:

```
git show e2df57288ad0:gateway/kanban_owner_mirror.py | sha256sum
34e57158483fcf24…   == sha256sum gateway/kanban_owner_mirror.py
git show e2df57288ad0:gateway/owner_delivery_policy.py | sha256sum
a5e475eca05b03d3…   == sha256sum gateway/owner_delivery_policy.py
```

## РЕШЕНИЕ: NO-GO

Два условия карточки не выполнены.

## Блокер 1 — вердикта независимой ревизии по текущей правке нет

- Ревизии подлежала правка `741869f93e8`; независимый ревьюер (09-independent-reviewer) выдал по ней
  «нужны правки (revision_required)» — `REVIEW-t_b0433326.md` в рабочем дереве карточки
  (карточка `t_b0433326`, завершена 2026-12-02 08:32 MSK). Блокер Б1 того вердикта —
  «зеркало обходит гейт служебных расширений на desktop-пути» — и стал карточкой `t_f2fdfba8`.
- По **исправленной** ревизии `e2df57288ad0` независимой ревизии нет: в `kanban.db` ноль карточек
  с assignee 09-independent-reviewer, созданных после 2026-12-02 18:20 MSK (проверено запросом по
  `tasks.created_at`); карточка `t_f2fdfba8` (done 19:10) имеет только два дочерних звена —
  `t_01ca29df` и `t_e2d2169c`, ни одного ревью-звена; единственная «ревью-подобная» карточка после
  19:10 — сама `t_5d015f09`.
- Значит вердикт «одобрено» по актуальной ревизии отсутствует. Собственная приёмка исполнителя
  (мой прогон ниже) ревизию не заменяет: на этой доске вердикт выносит независимый ревьюер.

## Блокер 2 — регресс не зелёный (падения средовые, но прогон красный)

- Мой прогон 2026-12-03 00:36–00:38 MSK на копии живого дерева
  (`.../cache/scratch/t_5d015f09/livehead`, хеши файлов зеркала совпадают с живым деревом),
  те же 9 файлов `tests/gateway/*kanban*`/`test_session_kanban*`, что в отчёте исполнителя:
  **10 failed, 54 passed** (pytest, `-p no:randomly`, TZ=UTC, python 3.14.9):
  ```
  test_kanban_multiplex_served_profile_parity::test_worker_for_served_profile_gets_its_own_env_and_toolset_pin
  test_kanban_recovery::test_owner_board_recovery[custom|cross_profile|restart]
  test_kanban_wake_acceptance::test_push_receipt_requires_real_admission_without_displacing_user[True]
  test_session_kanban::test_real_dispatcher_lifecycle[complete|timeout|rate_limit|billing|crash]
  ```
- Причины падений — среда, не правка: 9× `PermissionError: [Errno 13] … bind on ('127.0.0.1', 0)`
  (ACL профиля запрещает bind сокета: recovery ×3, wake_acceptance ×1, session_kanban ×5),
  1× `TEST BUG: file I/O against the REAL hermes home` (`tests/home_io_guard.py:160`, parity ×1).
- Сверка поимённая: все 10 падений присутствуют в базовом списке
  `.worktrees/t_f2fdfba8/evidence/t_f2fdfba8/base-fails.txt` (42 записи: 35 failed + 7 errors
  на базе `741869f93e8`) → новых падений правка не даёт (регрессий нет).
- Тем не менее по формулировке карточки («регресс зелёный») состояние — **красное**: 10 failed.
  Отчёт исполнителя по всем 30 файлам: 35 failed/7 errors, с той же сверкой на базе.
  Чистого прогона регресс-набора без падений нет ни у него, ни у меня.
- Целевой набор правки зелёный и воспроизводим (два независимых прогона в этом заходе):
  ```
  scripts/run_tests.sh tests/gateway/test_kanban_owner_mirror.py … test_kanban_notifier.py
  === Summary: 6 files, 119 tests passed, 0 failed ===
  ```
  логи: `evidence/t_5d015f09/target-suite-livehead.txt`, копия исполнителя
  `.worktrees/t_f2fdfba8/evidence/t_f2fdfba8/kanban-suite-fixed.txt`.

## Что подтверждено инструментом (не отменяет NO-GO, но фиксируется)

- Проба критерия 4 на коде живого дерева:
  `evidence/t_c608971e/probe_c4_desktop_service_extensions.py` → `PROBE_EXIT=0`,
  «доставлено в Telegram: ['report.html']», «служебных файлов в Telegram: []»,
  журнал `owner-mirror:delivered:1_artifact(s)`, шесть строк `service:extension:.py/.json/.md/.sh/.log/.slice`.
  Лог: `evidence/t_5d015f09/probe-c4-livehead.txt`.
- Гейт стоит на платформе назначения: `gateway/kanban_owner_mirror.py:531-540`
  (`_apply_owner_artifact_gate` вызывается после дедупликации, до `send_document`).

## Остаточные замечания прошлой ревизии, живые в коде (не блокеры, но не закрыты)

Из `REVIEW-t_b0433326.md` (severity «желательно»):
- Ж2 отсечение ACL-фильтром по-прежнему журналируется как `no-artifacts` (`:473`, `:487`) — тихая причина;
- Ж4 `confirmed = outcome.startswith(("delivered:", "refused:"))` (`:486`) — отказ чужому получателю
  всё ещё считается подтверждением доставки;
- Ж3 подпись картинок пустая — `batch = [(f"file://…", "") …]` (`:572`), id карточки в подписи медиагруппы нет.

## Что НЕ делалось по этому решению

Дальнейшие шаги выкладки этой карточкой не выполняются: ни merge, ни рестарт, ни смена конфигурации.
Замечание по факту: карточка выкладки `t_e2d2169c` закрыта оркестратором со ссылкой на рестарт
2026-12-02 20:04:33 MSK; наблюдаемое состояние сейчас — процесс `hermes-gateway` MainPID 4004366,
`ExecMainStartTimestamp=Wed 2026-12-02 22:12:43 MSK`, `NRestarts=0` (то есть перезапуски этой ночью
были), живая приёмка ведётся в `t_6d7aeebf`. Это не меняет
вердикт: подтверждения ревизии и зелёного регресса всё равно нет.
Живой health-эндпоинт `127.0.0.1:9120` из профиля недоступен (ACL: «Отказано в доступе»),
поэтому commit живого процесса свёркой не проверялся — сверено только содержимое файлов на диске.
