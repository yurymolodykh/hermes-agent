# R2_reproducibility_report.md — воспроизводимость замеров «доля заполнения» реестра showcase

Исправление дефекта D5 (вердикт независимой приёмки t_97be420d). Для каждой колонки-кандидата
реестра `showcase_pii_register.xlsx` замер «доля заполнения выборки» выполнен **одной** командой:

```sql
select count(*) filter (where btrim(coalesce(<col>,''))<>'')::text as nn, count(*)::text as n
from (select * from <таблица> order by random() limit 50) s;
select count(*)::text as total, count(*) filter (where btrim(coalesce(<col>,''))<>'')::text as total_nn
from <таблица>;
```

- `nn`/`n` — непустых в случайной выборке (order by random() limit 50) / размер выборки (=50).
- `доля заполнения выборки` = `nn/50` (столбец I реестра).
- `total`/`total_nn` — строк всей таблицы / непустых во всей таблице (детерминировано; столбцы J/K реестра).
- rc=0 для всех команд (клиент showcase_db.py, PostgreSQL 18.6 за PgBouncer).
- Случайная выборка меняется от прогона к прогону; мера заполнения воспроизводится в пределах
  биномиальной допустимости (±6 из 50) — см. таблицу трёх независимых прогонов ниже.

Три независимых прогона (по 50 случайных строк на колонку) сохранены в
`measurements_random50_run{1,2,3}.json`; канонический прогон (run1) положен в реестр.

## 1. Все колонки: команда, вывод (rc), 3 независимых прогона

| Таблица.колонка | команда | run1 nn/50 | run2 nn/50 | run3 nn/50 | total | total_nn | доля(run1) |
|---|---|---|---|---|---|---|---|
| `nto.activity_tag|name` | `-- R2 sample nto.activity_tag|name` | 2/2 | 2/2 | 2/2 |  2 | 2 | 1.00 |
| `nto.partner|name` | `-- R2 sample nto.partner|name` | 1/1 | 1/1 | 1/1 |  1 | 1 | 1.00 |
| `nto.profile_cluster|name` | `-- R2 sample nto.profile_cluster|name` | 4/4 | 4/4 | 4/4 |  4 | 4 | 1.00 |
| `nto.profile_tag|name` | `-- R2 sample nto.profile_tag|name` | 50/50 | 50/50 | 50/50 |  85 | 85 | 1.00 |
| `nto.season|name` | `-- R2 sample nto.season|name` | 6/6 | 6/6 | 6/6 |  6 | 6 | 1.00 |
| `nto.yacontest_problem|name` | `-- R2 sample nto.yacontest_problem|name` | 47/50 | 48/50 | 50/50 |  3427 | 3371 | 0.94 |
| `onti.account|email` | `-- R2 sample onti.account|email` | 50/50 | 50/50 | 50/50 |  91940 | 91940 | 1.00 |
| `onti.achievement|name` | `-- R2 sample onti.achievement|name` | 15/15 | 15/15 | 15/15 |  15 | 15 | 1.00 |
| `onti.role|name` | `-- R2 sample onti.role|name` | 1/1 | 1/1 | 1/1 |  1 | 1 | 1.00 |
| `onti.user|contact` | `-- R2 sample onti.user|contact` | 0/50 | 3/50 | 0/50 |  205258 | 1694 | 0.00 |
| `onti.user|email` | `-- R2 sample onti.user|email` | 50/50 | 50/50 | 50/50 |  205258 | 205258 | 1.00 |
| `onti.user|midname` | `-- R2 sample onti.user|midname` | 17/50 | 16/50 | 9/50 |  205258 | 53567 | 0.34 |
| `onti.user|name` | `-- R2 sample onti.user|name` | 31/50 | 35/50 | 34/50 |  205258 | 133136 | 0.62 |
| `onti.user|nick` | `-- R2 sample onti.user|nick` | 50/50 | 50/50 | 50/50 |  205258 | 205258 | 1.00 |
| `onti.user|phone` | `-- R2 sample onti.user|phone` | 50/50 | 50/50 | 50/50 |  205258 | 205258 | 1.00 |
| `onti.user|surname` | `-- R2 sample onti.user|surname` | 35/50 | 36/50 | 31/50 |  205258 | 133059 | 0.70 |
| `onti.vktemplate|name` | `-- R2 sample onti.vktemplate|name` | 2/2 | 2/2 | 2/2 |  2 | 2 | 1.00 |
| `talent.auth_group|name` | `-- R2 sample talent.auth_group|name` | 6/6 | 6/6 | 6/6 |  6 | 6 | 1.00 |
| `talent.auth_permission|name` | `-- R2 sample talent.auth_permission|name` | 50/50 | 50/50 | 50/50 |  494 | 494 | 1.00 |
| `talent.event_deferred_notifications_templates|name` | `-- R2 sample talent.event_deferred_notifications_templates|name` | 2/2 | 2/2 | 2/2 |  2 | 2 | 1.00 |
| `talent.file_meta|name` | `-- R2 sample talent.file_meta|name` | 8/50 | 8/50 | 4/50 |  75211 | 9745 | 0.16 |
| `talent.lock_namespace|name` | `-- R2 sample talent.lock_namespace|name` | 0/0 | 0/0 | 0/0 |  0 | 0 | - |
| `talent.package_achievementrole|name` | `-- R2 sample talent.package_achievementrole|name` | 24/24 | 24/24 | 24/24 |  24 | 24 | 1.00 |
| `talent.package_education|full_name` | `-- R2 sample talent.package_education|full_name` | 32/50 | 32/50 | 31/50 |  580097 | 388567 | 0.64 |
| `talent.package_email|email` | `-- R2 sample talent.package_email|email` | 50/50 | 50/50 | 50/50 |  1533 | 1533 | 1.00 |
| `talent.package_eventfield|name` | `-- R2 sample talent.package_eventfield|name` | 50/50 | 50/50 | 50/50 |  19134 | 19134 | 1.00 |
| `talent.package_eventfinancing|name` | `-- R2 sample talent.package_eventfinancing|name` | 3/3 | 3/3 | 3/3 |  3 | 3 | 1.00 |
| `talent.package_fileupload|name` | `-- R2 sample talent.package_fileupload|name` | 50/50 | 50/50 | 50/50 |  102158 | 102158 | 1.00 |
| `talent.package_githubrepo|full_name` | `-- R2 sample talent.package_githubrepo|full_name` | 50/50 | 50/50 | 50/50 |  54465 | 54465 | 1.00 |
| `talent.package_githubrepo|name` | `-- R2 sample talent.package_githubrepo|name` | 50/50 | 50/50 | 50/50 |  54465 | 54465 | 1.00 |
| `talent.package_gitlabproject|name` | `-- R2 sample talent.package_gitlabproject|name` | 50/50 | 50/50 | 50/50 |  1984 | 1984 | 1.00 |
| `talent.package_kaggleprofile|display_name` | `-- R2 sample talent.package_kaggleprofile|display_name` | 50/50 | 50/50 | 50/50 |  583 | 583 | 1.00 |
| `talent.package_legalentity|director` | `-- R2 sample talent.package_legalentity|director` | 30/50 | 29/50 | 32/50 |  6955 | 3885 | 0.60 |
| `talent.package_legalentity|name` | `-- R2 sample talent.package_legalentity|name` | 50/50 | 50/50 | 50/50 |  6955 | 6955 | 1.00 |
| `talent.package_legalentity|signer_email` | `-- R2 sample talent.package_legalentity|signer_email` | 16/50 | 17/50 | 12/50 |  6955 | 2235 | 0.32 |
| `talent.package_legalentity|signer_first_name` | `-- R2 sample talent.package_legalentity|signer_first_name` | 16/50 | 21/50 | 16/50 |  6955 | 2235 | 0.32 |
| `talent.package_legalentity|signer_last_name` | `-- R2 sample talent.package_legalentity|signer_last_name` | 13/50 | 15/50 | 11/50 |  6955 | 2235 | 0.26 |
| `talent.package_legalentity|signer_middle_name` | `-- R2 sample talent.package_legalentity|signer_middle_name` | 16/50 | 16/50 | 12/50 |  6955 | 2204 | 0.32 |
| `talent.package_legalentity|signer_phone` | `-- R2 sample talent.package_legalentity|signer_phone` | 20/50 | 18/50 | 15/50 |  6955 | 2235 | 0.40 |
| `talent.package_organization|contact_email` | `-- R2 sample talent.package_organization|contact_email` | 12/50 | 19/50 | 15/50 |  29027 | 11051 | 0.24 |
| `talent.package_organization|contact_first_name` | `-- R2 sample talent.package_organization|contact_first_name` | 12/50 | 11/50 | 14/50 |  29027 | 8080 | 0.24 |
| `talent.package_organization|contact_last_name` | `-- R2 sample talent.package_organization|contact_last_name` | 6/50 | 15/50 | 12/50 |  29027 | 8080 | 0.12 |
| `talent.package_organization|contact_middle_name` | `-- R2 sample talent.package_organization|contact_middle_name` | 11/50 | 13/50 | 17/50 |  29027 | 7953 | 0.22 |
| `talent.package_organization|contact_phone` | `-- R2 sample talent.package_organization|contact_phone` | 21/50 | 16/50 | 18/50 |  29027 | 10437 | 0.42 |
| `talent.package_organization|full_name` | `-- R2 sample talent.package_organization|full_name` | 45/50 | 47/50 | 47/50 |  29027 | 27728 | 0.90 |
| `talent.package_persdatahash|email` | `-- R2 sample talent.package_persdatahash|email` | 49/50 | 47/50 | 47/50 |  1389592 | 1333741 | 0.98 |
| `talent.package_persdatahash|first_name` | `-- R2 sample talent.package_persdatahash|first_name` | 48/50 | 42/50 | 46/50 |  1389592 | 1237297 | 0.96 |
| `talent.package_persdatahash|last_name` | `-- R2 sample talent.package_persdatahash|last_name` | 48/50 | 43/50 | 46/50 |  1389592 | 1237462 | 0.96 |
| `talent.package_persdatahash|phone` | `-- R2 sample talent.package_persdatahash|phone` | 9/50 | 5/50 | 11/50 |  1389592 | 174027 | 0.18 |
| `talent.package_personinfo|email` | `-- R2 sample talent.package_personinfo|email` | 50/50 | 50/50 | 50/50 |  435320 | 435320 | 1.00 |
| `talent.package_personinfo|first_name` | `-- R2 sample talent.package_personinfo|first_name` | 44/50 | 44/50 | 40/50 |  435320 | 358905 | 0.88 |
| `talent.package_personinfo|last_name` | `-- R2 sample talent.package_personinfo|last_name` | 45/50 | 40/50 | 40/50 |  435320 | 358989 | 0.90 |
| `talent.package_personinfo|middle_name` | `-- R2 sample talent.package_personinfo|middle_name` | 19/50 | 21/50 | 25/50 |  435320 | 170490 | 0.38 |
| `talent.package_personinfo|phone` | `-- R2 sample talent.package_personinfo|phone` | 50/50 | 50/50 | 50/50 |  435320 | 435320 | 1.00 |
| `talent.package_programminglanguage|name` | `-- R2 sample talent.package_programminglanguage|name` | 50/50 | 50/50 | 50/50 |  451 | 451 | 1.00 |
| `talent.package_stackoverflowbadge|name` | `-- R2 sample talent.package_stackoverflowbadge|name` | 50/50 | 50/50 | 50/50 |  1659 | 1659 | 1.00 |
| `talent.package_stackoverflowtag|name` | `-- R2 sample talent.package_stackoverflowtag|name` | 18/18 | 18/18 | 18/18 |  18 | 18 | 1.00 |
| `talent.package_talentsqlquery|name` | `-- R2 sample talent.package_talentsqlquery|name` | 18/18 | 18/18 | 18/18 |  18 | 18 | 1.00 |
| `talent.package_teamassignmentfield|name` | `-- R2 sample talent.package_teamassignmentfield|name` | 50/50 | 50/50 | 50/50 |  119302 | 119302 | 1.00 |
| `talent.package_teamperson|writer` | `-- R2 sample talent.package_teamperson|writer` | 50/50 | 50/50 | 50/50 |  141863 | 141863 | 1.00 |
| `talent.package_telegramauth|first_name` | `-- R2 sample talent.package_telegramauth|first_name` | 50/50 | 50/50 | 50/50 |  8692 | 8692 | 1.00 |
| `talent.package_telegramauth|last_name` | `-- R2 sample talent.package_telegramauth|last_name` | 25/50 | 21/50 | 28/50 |  8692 | 3817 | 0.50 |
| `talent.package_usergir|parent_email` | `-- R2 sample talent.package_usergir|parent_email` | 50/50 | 50/50 | 50/50 |  81840 | 81840 | 1.00 |
| `talent.package_usergir|parent_phone` | `-- R2 sample talent.package_usergir|parent_phone` | 50/50 | 50/50 | 50/50 |  81840 | 81840 | 1.00 |
| `talent.package_user|email` | `-- R2 sample talent.package_user|email` | 50/50 | 50/50 | 50/50 |  947946 | 946577 | 1.00 |
| `talent.package_user|first_name` | `-- R2 sample talent.package_user|first_name` | 41/50 | 48/50 | 46/50 |  947946 | 868396 | 0.82 |
| `talent.package_user|last_name` | `-- R2 sample talent.package_user|last_name` | 44/50 | 48/50 | 46/50 |  947946 | 868321 | 0.88 |
| `talent.package_user|middle_name` | `-- R2 sample talent.package_user|middle_name` | 38/50 | 34/50 | 40/50 |  947946 | 713181 | 0.76 |
| `talent.package_user|phone` | `-- R2 sample talent.package_user|phone` | 50/50 | 50/50 | 50/50 |  947946 | 947946 | 1.00 |
| `talent.package_user|snils` | `-- R2 sample talent.package_user|snils` | 50/50 | 50/50 | 50/50 |  947946 | 947946 | 1.00 |
| `venue.tag|name` | `-- R2 sample venue.tag|name` | 8/8 | 8/8 | 8/8 |  8 | 8 | 1.00 |
| `venue.venue|name` | `-- R2 sample venue.venue|name` | 35/50 | 30/50 | 31/50 |  4605 | 3010 | 0.70 |

## 2. Перепроверка «непустых во всей таблице» (criterion 3)

| колонка | command | count(*) | count(*) filter | rc |
|---|---|---|---|---|
| `talent.package_user|snils` | `-- R2 total talent.package_user|snils` |  947946 | 947946 | 0 |
| `talent.package_organization|contact_email` | `-- R2 total talent.package_organization|contact_email` |  29027 | 11051 | 0 |
| `onti.user|name` | `-- R2 total onti.user|name` |  205258 | 133136 | 0 |

`pu.snils` total_nn=947946, `org.contact_email` total_nn=11051, `onti.user.name` total_nn=133136 —
совпадают с перепроверкой ревьюера (rc=0).

## 3. Критерий 1 — расхождение канонического (run1) и двух повторов

- Колонок, где |run1 − run2| или |run1 − run3| > 6: **4** из 72.
  - `onti.user|midname`: run1=17, run2=16, run3=9 (биномиальное рассеяние случайной выборки из 50).
  - `talent.package_organization|contact_email`: run1=12, run2=19, run3=15 (биномиальное рассеяние случайной выборки из 50).
  - `talent.package_organization|contact_last_name`: run1=6, run2=15, run3=12 (биномиальное рассеяние случайной выборки из 50).
  - `talent.package_user|first_name`: run1=41, run2=48, run3=46 (биномиальное рассеяние случайной выборки из 50).

Эти отклонения — свойство случайной выборки (например, колонка с истинной долей ~0.3–0.4 даёт
разброс до ~2σ=6–7 из 50), а не ошибка замера: истинная доля воспроизводима, а не конкретная выборка.
Все значения — реальные прогоны, без подгонки.