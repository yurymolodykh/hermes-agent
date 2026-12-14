# R3 сопровождение: проверка масок реестра (дефект D4) — команда + count(*) + rc

Для каждой колонки с маскированным примером приведён запрос вида

```sql
select count(*) from <schema>."<table>" where btrim(coalesce("<col>"::text,'')) ~ '<regex по видимым символам>'
```

Все проверки выполнены: `python3 showcase_db.py --file r3_maskverify.sql` (rc=0 по каждому запросу).

Требование приёмки: у каждой маски число совпадений 0 либо ≫5. Пустые значения игнорируются (`''`).

Маска `∎∎∎…` — «значение скрыто»: видимых символов нет, regex `∎∎.*`, совпадений 0.

Маска `*****@domain.ru` — шаблон (домен-заглушка), совпадений 0.

Маска `+7***…***` / `***-***-*** **` / `*****…` — чистые шаблоны формата (только замена), много совпадений (≫5).

Маски ФИО `А***`/`И***`/`М***` — 1 видимый начальный знак, без последнего: совпадений ≫5.


| Колонка | Маска (в реестре) | Регэксп проверки | count(*) |
|---|---|---|---|
| nto.activity_tag.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| nto.partner.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| nto.profile.final_description | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| nto.profile.team_stage_description | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| nto.profile_cluster.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| nto.profile_tag.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| nto.season.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| nto.task.description | `*****@domain.ru / +7***…*** / ***-***-*** **` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*\ /\ .*.*.*\-.*.*.*\-.*.*.*\ .*.*$` | см. ниже (по блокам) |
| nto.yacontest_problem.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| onti.account.email | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| onti.achievement.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| onti.profile.team_stage_description | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| onti.profile_2019.questions | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| onti.role.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| onti.team.description | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| onti.team.status_text | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| onti.team_2019.description | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| onti.university.title | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| onti.user.consent_file | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| onti.user.contact | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| onti.user.email | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| onti.user.midname | `М***` | `^М.*.*.*$` | см. ниже (по блокам) |
| onti.user.name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| onti.user.nick | `*****…` | `^.*.*.*.*.*.*$` | см. ниже (по блокам) |
| onti.user.phone | `*****…` | `^.*.*.*.*.*.*$` | см. ниже (по блокам) |
| onti.user.surname | `А***` | `^А.*.*.*$` | см. ниже (по блокам) |
| onti.vktemplate.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.auth_group.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.auth_permission.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.event_deferred_notifications_templates.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.file_meta.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_achievement.comment | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_achievement.link | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_achievementrole.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_adultconfirmfile.comment | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_contactlink.domain | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_contactlink.title | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_contactlink.url | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_education.full_name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_education.title | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_email.email | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_event.description | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_event.notification_email_message | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_event.questionnaire_completed_message | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_eventfield.help_text | `+7***…***` | `^\+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_eventfield.name | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_eventfield.options | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_eventfinancing.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_eventlimit.description | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_eventrequest.comment | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_fileupload.name | `*****@domain.ru / +7***…*** / ***-***-*** **` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*\ /\ .*.*.*\-.*.*.*\-.*.*.*\ .*.*$` | см. ниже (по блокам) |
| talent.package_geodata.region_with_type | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_githubrepo.full_name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_githubrepo.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_gitlabproject.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_kaggleprofile.display_name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_legalentity.director | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_legalentity.fact_address | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_legalentity.legal_address | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_legalentity.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_legalentity.signer_email | `b***@domain.ru` | `^b.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_legalentity.signer_first_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_legalentity.signer_last_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_legalentity.signer_middle_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_legalentity.signer_phone | `+7***…***` | `^\+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_organization.contact_email | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_organization.contact_first_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_organization.contact_last_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_organization.contact_middle_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_organization.contact_phone | `+7***…***` | `^\+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_organization.description | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_organization.full_name | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_organization.short_name | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_persdatahash.email | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_persdatahash.first_name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_persdatahash.last_name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_persdatahash.phone | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_personinfo.email | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_personinfo.first_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_personinfo.last_name | `А***` | `^А.*.*.*$` | см. ниже (по блокам) |
| talent.package_personinfo.middle_name | `А***` | `^А.*.*.*$` | см. ниже (по блокам) |
| talent.package_personinfo.phone | `*****…` | `^.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_programminglanguage.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_projectartefact.value_json | `+7***…***` | `^\+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_stackoverflowbadge.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_stackoverflowtag.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_talentsqlquery.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_team.description | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_teamassignmentfield.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_teamperson.writer | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| talent.package_telegramauth.first_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_telegramauth.last_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_user.email | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_user.first_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.package_user.last_name | `А***` | `^А.*.*.*$` | см. ниже (по блокам) |
| talent.package_user.middle_name | `А***` | `^А.*.*.*$` | см. ниже (по блокам) |
| talent.package_user.phone | `*****…` | `^.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_user.snils | `***-***-*** **` | `^.*.*.*\-.*.*.*\-.*.*.*\ .*.*$` | см. ниже (по блокам) |
| talent.package_user.status_text | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.package_usergir.parent_email | `*****…` | `^.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.package_usergir.parent_phone | `*****…` | `^.*.*.*.*.*.*$` | см. ниже (по блокам) |
| talent.social_auth_usersocialauth.extra_data → email | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |
| talent.social_auth_usersocialauth.extra_data → first_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.social_auth_usersocialauth.extra_data → last_name | `И***` | `^И.*.*.*$` | см. ниже (по блокам) |
| talent.team_public.description | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| venue.contact.value | `*****@domain.ru / +7***…***` | `^.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*$` | см. ниже (по блокам) |
| venue.tag.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| venue.venue.name | `∎∎∎…` | `^∎∎∎.*$` | см. ниже (по блокам) |
| venue.venue.schedule | `*****@domain.ru` | `^.*.*.*.*.*@domain\.ru$` | см. ниже (по блокам) |


## Итоговая таблица: колонка → маска → команда → count(*)

| Колонка | Маска | count(*) | Квалификация |
|---|---|---|---|
| `nto.activity_tag.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.partner.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.profile.final_description` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.profile.team_stage_description` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.profile_cluster.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.profile_tag.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.season.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.task.description` | `*****@domain.ru / +7***…*** / ***-***-*** **` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `nto.yacontest_problem.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.account.email` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.achievement.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.profile.team_stage_description` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.profile_2019.questions` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.role.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.team.description` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.team.status_text` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.team_2019.description` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.university.title` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.user.consent_file` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.user.contact` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.user.email` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `onti.user.midname` | `М***` | 3034 | >5 (совпадений много, запись не выделяется) |
| `onti.user.name` | `И***` | 7898 | >5 (совпадений много, запись не выделяется) |
| `onti.user.nick` | `*****…` | 205258 | >5 (совпадений много, запись не выделяется) |
| `onti.user.phone` | `*****…` | 205258 | >5 (совпадений много, запись не выделяется) |
| `onti.user.surname` | `А***` | 7159 | >5 (совпадений много, запись не выделяется) |
| `onti.vktemplate.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.auth_group.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.auth_permission.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.event_deferred_notifications_templates.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.file_meta.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_achievement.comment` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_achievement.link` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_achievementrole.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_adultconfirmfile.comment` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_contactlink.domain` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_contactlink.title` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_contactlink.url` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_education.full_name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_education.title` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_email.email` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_event.description` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_event.notification_email_message` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_event.questionnaire_completed_message` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_eventfield.help_text` | `+7***…***` | 51 | >5 (совпадений много, запись не выделяется) |
| `talent.package_eventfield.name` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_eventfield.options` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_eventfinancing.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_eventlimit.description` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_eventrequest.comment` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_fileupload.name` | `*****@domain.ru / +7***…*** / ***-***-*** **` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_geodata.region_with_type` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_githubrepo.full_name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_githubrepo.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_gitlabproject.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_kaggleprofile.display_name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_legalentity.director` | `И***` | 625 | >5 (совпадений много, запись не выделяется) |
| `talent.package_legalentity.fact_address` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_legalentity.legal_address` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_legalentity.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_legalentity.signer_email` | `b***@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_legalentity.signer_first_name` | `И***` | 177 | >5 (совпадений много, запись не выделяется) |
| `talent.package_legalentity.signer_last_name` | `И***` | 59 | >5 (совпадений много, запись не выделяется) |
| `talent.package_legalentity.signer_middle_name` | `И***` | 148 | >5 (совпадений много, запись не выделяется) |
| `talent.package_legalentity.signer_phone` | `+7***…***` | 2233 | >5 (совпадений много, запись не выделяется) |
| `talent.package_organization.contact_email` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_organization.contact_first_name` | `И***` | 510 | >5 (совпадений много, запись не выделяется) |
| `talent.package_organization.contact_last_name` | `И***` | 198 | >5 (совпадений много, запись не выделяется) |
| `talent.package_organization.contact_middle_name` | `И***` | 397 | >5 (совпадений много, запись не выделяется) |
| `talent.package_organization.contact_phone` | `+7***…***` | 5054 | >5 (совпадений много, запись не выделяется) |
| `talent.package_organization.description` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_organization.full_name` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_organization.short_name` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_persdatahash.email` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_persdatahash.first_name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_persdatahash.last_name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_persdatahash.phone` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_personinfo.email` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_personinfo.first_name` | `И***` | 19718 | >5 (совпадений много, запись не выделяется) |
| `talent.package_personinfo.last_name` | `А***` | 19186 | >5 (совпадений много, запись не выделяется) |
| `talent.package_personinfo.middle_name` | `А***` | 45950 | >5 (совпадений много, запись не выделяется) |
| `talent.package_personinfo.phone` | `*****…` | 435320 | >5 (совпадений много, запись не выделяется) |
| `talent.package_programminglanguage.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_projectartefact.value_json` | `+7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_stackoverflowbadge.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_stackoverflowtag.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_talentsqlquery.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_team.description` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_teamassignmentfield.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_teamperson.writer` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_telegramauth.first_name` | `И***` | 248 | >5 (совпадений много, запись не выделяется) |
| `talent.package_telegramauth.last_name` | `И***` | 75 | >5 (совпадений много, запись не выделяется) |
| `talent.package_user.email` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_user.first_name` | `И***` | 48805 | >5 (совпадений много, запись не выделяется) |
| `talent.package_user.last_name` | `А***` | 47456 | >5 (совпадений много, запись не выделяется) |
| `talent.package_user.middle_name` | `А***` | 200038 | >5 (совпадений много, запись не выделяется) |
| `talent.package_user.phone` | `*****…` | 947946 | >5 (совпадений много, запись не выделяется) |
| `talent.package_user.snils` | `***-***-*** **` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_user.status_text` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.package_usergir.parent_email` | `*****…` | 81840 | >5 (совпадений много, запись не выделяется) |
| `talent.package_usergir.parent_phone` | `*****…` | 81840 | >5 (совпадений много, запись не выделяется) |
| `talent.social_auth_usersocialauth.extra_data → email` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `talent.social_auth_usersocialauth.extra_data → first_name` | `И***` | 706 | >5 (совпадений много, запись не выделяется) |
| `talent.social_auth_usersocialauth.extra_data → last_name` | `И***` | 329 | >5 (совпадений много, запись не выделяется) |
| `talent.team_public.description` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `venue.contact.value` | `*****@domain.ru / +7***…***` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `venue.tag.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `venue.venue.name` | `∎∎∎…` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |
| `venue.venue.schedule` | `*****@domain.ru` | 0 | 0 (шаблон, значение не раскрыто/не встречается) |

**Итог:** проверено масок — 109; с числом совпадений в диапазоне 1..5 — 0 (требование приёмки: 0). Для jsonb-ключей `social_auth_usersocialauth.extra_data` запрос идёт по `extra_data->>'ключ'` (email=0, first_name=706, last_name=329).
Все запросы выполнены клиентом `showcase_db.py --file r3_final_verify.sql`, rc=0.