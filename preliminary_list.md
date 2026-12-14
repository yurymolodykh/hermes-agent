# Предварительный список полей с персональными данными — база `showcase`

Аудит: PostgreSQL 18.6 (за пулером PgBouncer), схемы `nto`, `onti`, `talent`, `venue`.

Основание классификации: имя колонки + подтверждение содержимым (выборка до 50 строк),

**плюс доработка R1: сплошной контентный скан всех 518 текстовых/`jsonb`/`ARRAY` колонок**

(шаблоны: email, телефон строгий и формат РФ, 11-значные последовательности, СНИЛС-формат) —

контейнеры ПДн, не обнаруженные поиском по имени, добавлены в реестр.

Порог подтверждения категории по выборке — совпадение формата не менее 60% непустых значений;

для контентного скана — факт литеральных немаскированных адресов/телефонов в значениях.

**Доработка R3 (D4+D6): все маскированные примеры — шаблоны формата, не раскрывающие значение

(email `*****@domain.ru`, тел `+7***…***`, СНИЛС `***-***-*** **`, значение скрыто `∎∎∎…`);

флаг «прямой указатель на ФИО» = «да» у всех колонок категории ФИО, включая `talent.package_legalentity.director`;

`package_telegramauth.last_name` квалифицирован явно: все непустые значения — только первая буква фамилии

(категория ФИО, обрезана). Каждая маска проверена запросом — совпадений 0 либо ≫5 (сопровождение рядом).**


**Покрытие.** проверено таблиц: 255 (сверено с `select count(*) from information_schema.tables where table_schema in ('nto','onti','talent','venue') and table_type='BASE TABLE'`), кандидатов не найдено: 197, таблиц с кандидатами: 58; представление `talent.team_public` проверено сплошным контентным сканом — кандидаты есть: description (12 литеральных email, 17 телефонов формата РФ), title (4 совпадения с email-шаблоном, 0 полноформатных адресов); те же значения в базовой таблице `talent.package_team`.


**Важно об источнике.** Значительная часть данных в базе уже анонимизирована на стороне источника:

email/телефон/СНИЛС во многих таблицах хранятся звёздочными масками (`*****@domain.ru`, `********`),

фамилии/отчества в `talent.package_user` и `talent.package_personinfo` — одиночными буквами (инициалами),

фамилия в `talent.package_telegramauth.last_name` — только первой буквой (обрезана на источнике, категория ФИО).

Отдельно: `talent.social_auth_usersocialauth.extra_data` содержит также ключи `access_token`/`refresh_token`

(учётные токены соцсетей) — вне категорий ПДн реестра, но требуют режима защиты как учётные данные.

# Предварительный список полей с персональными данными — база `showcase`

Аудит: PostgreSQL 18.6 (за пулером PgBouncer), схемы `nto`, `onti`, `talent`, `venue`.

Основание классификации: имя колонки + подтверждение содержимым (выборка до 50 строк),

**плюс доработка R1: сплошной контентный скан всех 518 текстовых/`jsonb`/`ARRAY` колонок**

(шаблоны: email, телефон строгий и формат РФ, 11-значные последовательности, СНИЛС-формат) —

контейнеры ПДн, не обнаруженные поиском по имени, добавлены в реестр.

Порог подтверждения категории по выборке — совпадение формата не менее 60% непустых значений;

для контентного скана — факт литеральных немаскированных адресов/телефонов в значениях.

**Доработка R3 (D4+D6): все маскированные примеры — шаблоны формата, не раскрывающие значение

(email `*****@domain.ru`, тел `+7***…***`, СНИЛС `***-***-*** **`, значение скрыто `∎∎∎…`);

флаг «прямой указатель на ФИО» = «да» у всех колонок категории ФИО, включая `talent.package_legalentity.director`;

`package_telegramauth.last_name` квалифицирован явно: все непустые значения — только первая буква фамилии

(категория ФИО, обрезана). Каждая маска проверена запросом — совпадений 0 либо ≫5 (сопровождение рядом).**


**Покрытие.** проверено таблиц: 255 (сверено с `select count(*) from information_schema.tables where table_schema in ('nto','onti','talent','venue') and table_type='BASE TABLE'`), кандидатов не найдено: 197, таблиц с кандидатами: 58; представление `talent.team_public` проверено сплошным контентным сканом — кандидаты есть: description (12 литеральных email, 17 телефонов формата РФ), title (4 совпадения с email-шаблоном, 0 полноформатных адресов); те же значения в базовой таблице `talent.package_team`.


**Важно об источнике.** Значительная часть данных в базе уже анонимизирована на стороне источника:

email/телефон/СНИЛС во многих таблицах хранятся звёздочными масками (`*****@domain.ru`, `********`),

фамилии/отчества в `talent.package_user` и `talent.package_personinfo` — одиночными буквами (инициалами),

фамилия в `talent.package_telegramauth.last_name` — только первой буквой (обрезана на источнике, категория ФИО).

Отдельно: `talent.social_auth_usersocialauth.extra_data` содержит также ключи `access_token`/`refresh_token`

(учётные токены соцсетей) — вне категорий ПДн реестра, но требуют режима защиты как учётные данные.


## 1. Поля с персональными данными (подтверждены)

| Таблица | Поле(я) | Категория | Прямой указатель на ФИО | Замер (непустых/выборка, всего строк) | Маскированный пример | Комментарий |
|---|---|---|---|---|---|---|
| nto.profile | `final_description` | email | нет | 299/299, всего 299 | *****@domain.ru | nto.profile |
| nto. | `team_stage_description` | email | нет | 299/299, всего 299 | *****@domain.ru |  |
| nto.task | `description` | комбинированная (email + телефон + СНИЛС-формат) | нет | 13172/13584, всего 13584 | *****@domain.ru / +7***…*** / ***-***-*** ** | nto.task |
| onti.account | `email` | email | нет | 50/50, всего 91940 | *****@domain.ru | onti.account |
| onti.profile | `team_stage_description` | email | нет | 36/48, всего 48 | *****@domain.ru | onti.profile |
| onti.profile_2019 | `questions` | email | нет | 120/129, всего 129 | *****@domain.ru | onti.profile_2019 |
| onti.team | `description` | комбинированная (email + телефон) | нет | 1168/3441, всего 3441 | *****@domain.ru / +7***…*** | onti.team |
| onti. | `status_text` | email | нет | 1329/3441, всего 3441 | *****@domain.ru |  |
| onti.team_2019 | `description` | комбинированная (email + телефон) | нет | 1605/4846, всего 4846 | *****@domain.ru / +7***…*** | onti.team_2019 |
| onti.university | `title` | email | нет | 63676/63676, всего 63676 | *****@domain.ru | onti.university |
| onti.user | `consent_file` | email | нет | 15792/205258, всего 205258 | *****@domain.ru | onti.user |
| onti. | `contact` | комбинированная (email + телефон) | нет | 1847/205258, всего 205258 | *****@domain.ru / +7***…*** |  |
| onti. | `email` | email | нет | 50/50, всего 205258 | *****@domain.ru |  |
| onti. | `midname` | ФИО | да | 17/50, всего 205258 | М*** |  |
| onti. | `name` | ФИО | да | 31/50, всего 205258 | И*** |  |
| onti. | `phone` | телефон | нет | 50/50, всего 205258 | *****… |  |
| onti. | `surname` | ФИО | да | 35/50, всего 205258 | А*** |  |
| talent.package_achievement | `comment` | email | нет | 17751/1565242, всего 1565242 | *****@domain.ru | talent.package_achievement |
| talent. | `link` | комбинированная (email + телефон) | нет | 1565242/1565242, всего 1565242 | *****@domain.ru / +7***…*** |  |
| talent.package_adultconfirmfile | `comment` | email | нет | 431745/431745, всего 431745 | *****@domain.ru | talent.package_adultconfirmfile |
| talent.package_contactlink | `domain` | email | нет | 8399/8399, всего 8399 | *****@domain.ru | talent.package_contactlink |
| talent. | `title` | комбинированная (email + телефон) | нет | 8399/8399, всего 8399 | *****@domain.ru / +7***…*** |  |
| talent. | `url` | email | нет | 8399/8399, всего 8399 | *****@domain.ru |  |
| talent.package_education | `title` | email | нет | 580097/580097, всего 580097 | *****@domain.ru | talent.package_education |
| talent.package_email | `email` | email | нет | 50/50, всего 1533 | *****@domain.ru | talent.package_email |
| talent.package_event | `description` | комбинированная (email + телефон) | нет | 10421/13168, всего 13168 | *****@domain.ru / +7***…*** | talent.package_event |
| talent. | `notification_email_message` | комбинированная (email + телефон) | нет | 13168/13168, всего 13168 | *****@domain.ru / +7***…*** |  |
| talent. | `questionnaire_completed_message` | комбинированная (email + телефон) | нет | 13168/13168, всего 13168 | *****@domain.ru / +7***…*** |  |
| talent.package_eventfield | `help_text` | телефон | нет | 19134/19134, всего 19134 | +7***…*** | talent.package_eventfield |
| talent. | `name` | комбинированная (email + телефон) | нет | 19134/19134, всего 19134 | *****@domain.ru / +7***…*** |  |
| talent. | `options` | email | нет | 19134/19134, всего 19134 | *****@domain.ru |  |
| talent.package_eventlimit | `description` | email | нет | 8172/8172, всего 8172 | *****@domain.ru | talent.package_eventlimit |
| talent.package_eventrequest | `comment` | комбинированная (email + телефон) | нет | 24354/1610917, всего 1610917 | *****@domain.ru / +7***…*** | talent.package_eventrequest |
| talent.package_fileupload | `name` | комбинированная (email + телефон + СНИЛС-формат) | нет | 102158/102158, всего 102158 | *****@domain.ru / +7***…*** / ***-***-*** ** | talent.package_fileupload |
| talent.package_geodata | `region_with_type` | email | нет | 2456291/2456291, всего 2456291 | *****@domain.ru | talent.package_geodata |
| talent.package_legalentity | `director` | ФИО | да | 30/50, всего 6955 | И*** | talent.package_legalentity |
| talent. | `fact_address` | email | нет | 6955/6955, всего 6955 | *****@domain.ru |  |
| talent. | `legal_address` | email | нет | 6955/6955, всего 6955 | *****@domain.ru |  |
| talent. | `signer_email` | email | нет | 16/50, всего 6955 | b***@domain.ru |  |
| talent. | `signer_first_name` | ФИО | да | 16/50, всего 6955 | И*** |  |
| talent. | `signer_last_name` | ФИО | да | 13/50, всего 6955 | И*** |  |
| talent. | `signer_middle_name` | ФИО | да | 16/50, всего 6955 | И*** |  |
| talent. | `signer_phone` | телефон | нет | 20/50, всего 6955 | +7***…*** |  |
| talent.package_organization | `contact_email` | email | нет | 12/50, всего 29027 | *****@domain.ru | talent.package_organization |
| talent. | `contact_first_name` | ФИО | да | 12/50, всего 29027 | И*** |  |
| talent. | `contact_last_name` | ФИО | да | 6/50, всего 29027 | И*** |  |
| talent. | `contact_middle_name` | ФИО | да | 11/50, всего 29027 | И*** |  |
| talent. | `contact_phone` | телефон | нет | 21/50, всего 29027 | +7***…*** |  |
| talent. | `description` | email | нет | 29027/29027, всего 29027 | *****@domain.ru |  |
| talent. | `full_name` | email | нет | 29027/29027, всего 29027 | *****@domain.ru |  |
| talent. | `short_name` | email | нет | 29027/29027, всего 29027 | *****@domain.ru |  |
| talent.package_personinfo | `email` | email | нет | 50/50, всего 435320 | *****@domain.ru | talent.package_personinfo |
| talent. | `first_name` | ФИО | да | 44/50, всего 435320 | И*** |  |
| talent. | `last_name` | ФИО | да | 45/50, всего 435320 | А*** |  |
| talent. | `middle_name` | ФИО | да | 19/50, всего 435320 | А*** |  |
| talent. | `phone` | телефон | нет | 50/50, всего 435320 | *****… |  |
| talent.package_projectartefact | `value_json` | телефон | нет | 4687/4743, всего 4743 | +7***…*** | talent.package_projectartefact |
| talent.package_team | `description` | комбинированная (email + телефон) | нет | 18863/53684, всего 53684 | *****@domain.ru / +7***…*** | talent.package_team |
| talent.package_telegramauth | `first_name` | ФИО | да | 50/50, всего 8692 | И*** | talent.package_telegramauth |
| talent. | `last_name` | ФИО | да | 25/50, всего 8692 | И*** |  |
| talent.package_user | `email` | email | нет | 50/50, всего 947946 | *****@domain.ru | talent.package_user |
| talent. | `first_name` | ФИО | да | 41/50, всего 947946 | И*** |  |
| talent. | `last_name` | ФИО | да | 44/50, всего 947946 | А*** |  |
| talent. | `middle_name` | ФИО | да | 38/50, всего 947946 | А*** |  |
| talent. | `phone` | телефон | нет | 50/50, всего 947946 | *****… |  |
| talent. | `snils` | СНИЛС | нет | 50/50, всего 947946 | ***-***-*** ** |  |
| talent. | `status_text` | email | нет | 947946/947946, всего 947946 | *****@domain.ru |  |
| talent.package_usergir | `parent_phone` | телефон | нет | 50/50, всего 81840 | *****… | talent.package_usergir |
| talent.social_auth_usersocialauth | `extra_data → email` | email | нет | 102827/294734, всего 294734 | *****@domain.ru | talent.social_auth_usersocialauth |
| talent. | `extra_data → first_name` | ФИО | да | 14319/294734, всего 294734 | И*** |  |
| talent. | `extra_data → last_name` | ФИО | да | 14278/294734, всего 294734 | И*** |  |
| talent.team_public | `description` | комбинированная (email + телефон) | нет | 18863/53684, всего 53684 | *****@domain.ru / +7***…*** | talent.team_public |
| venue.contact | `value` | комбинированная (email + телефон) | нет | 8460/8460, всего 8460 | *****@domain.ru / +7***…*** | venue.contact |
| venue.venue | `schedule` | email | нет | 4605/4605, всего 4605 | *****@domain.ru | venue.venue |

## 2. Спорные случаи / требуют ручной проверки

Колонки с подходящим именем, но пустые, с несоответствующим содержимым, хеш-значениями или значениями,
замаскированными в источнике так, что категорию подтвердить нельзя; а также совпадения контентного
скана, не подтверждённые как ПДн (указано в обосновании). Вердикт «наугад» не выносился.

| Таблица | Колонка | Обоснование |
|---|---|---|
| nto.activity_tag | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: теги активностей |
| nto.partner | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия партнёров |
| nto.profile_cluster | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия кластеров профилей |
| nto.profile_tag | `name` | формат совпадает с ФИО (0.66), но таблица не персональная — содержимое: теги профилей |
| nto.season | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия сезонов |
| nto.yacontest_problem | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.37, email=0.00, тел=0.00); содержимое: названия задач Яндекс.Контеста |
| onti.achievement | `name` | формат совпадает с ФИО (0.73), но таблица не персональная — содержимое: названия достижений |
| onti.role | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия ролей |
| onti.team_2019 | `title` | 5 совпадений с email-шаблоном аудита, из них 0 полноформатных адресов (нет доменной зоны). Контейнером ПДн не является. |
| onti.user | `nick` | значения замаскированы звёздочками в источнике (форма: *****…); категорию по содержимому подтвердить нельзя |
| onti.vktemplate | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.50, email=0.00, тел=0.00); содержимое: названия шаблонов ВК |
| talent.auth_group | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия групп прав (Django) |
| talent.auth_permission | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия прав (Django, «Can ...») |
| talent.event_deferred_notifications_templates | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия шаблонов отложенных уведомлений |
| talent.file_meta | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: технические имена файлов (hex-подобные) |
| talent.lock_namespace | `name` | таблица пуста (0 строк) |
| talent.package_achievementrole | `name` | формат совпадает с ФИО (0.88), но таблица не персональная — содержимое: названия ролей достижений |
| talent.package_education | `full_name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия учебных заведений (аббревиатуры) |
| talent.package_eventfinancing | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: статьи финансирования событий; пример: ИЦ *** |
| talent.package_githubrepo | `full_name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия GitHub-репозиториев (owner/repo) |
| talent.package_githubrepo | `name` | формат совпадает с ФИО (0.72), но таблица не персональная — содержимое: названия GitHub-репозиториев (owner/repo) |
| talent.package_gitlabproject | `name` | формат совпадает с ФИО (0.64), но таблица не персональная — содержимое: названия проектов GitLab; пример: 07 *** |
| talent.package_kaggleprofile | `display_name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.14, email=0.00, тел=0.00); содержимое: профили Kaggle |
| talent.package_legalentity | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.06, email=0.00, тел=0.00); содержимое: юридические лица (подписанты документов) |
| talent.package_persdatahash | `email` | значения — hex-хеши (49/49 выборки), сырые персональные данные не хранятся |
| talent.package_persdatahash | `first_name` | значения — hex-хеши (45/45 выборки), сырые персональные данные не хранятся |
| talent.package_persdatahash | `last_name` | значения — hex-хеши (45/45 выборки), сырые персональные данные не хранятся |
| talent.package_persdatahash | `phone` | значения — hex-хеши (7/7 выборки), сырые персональные данные не хранятся |
| talent.package_programminglanguage | `name` | формат совпадает с ФИО (0.94), но таблица не персональная — содержимое: названия языков программирования |
| talent.package_stackoverflowbadge | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия бейджей StackOverflow |
| talent.package_stackoverflowtag | `name` | формат совпадает с ФИО (0.83), но таблица не персональная — содержимое: теги StackOverflow |
| talent.package_talentsqlquery | `name` | формат совпадает с ФИО (0.89), но таблица не персональная — содержимое: названия SQL-запросов |
| talent.package_team | `title` | 4 совпадения с email-шаблоном аудита, из них 0 полноформатных адресов (нет доменной зоны); 2 телефона формата РФ — ниже порога. Контейнером ПДн не является. |
| talent.package_teamassignmentfield | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия полей назначений команд |
| talent.package_teamperson | `writer` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: enum ролей участника команды (unknown/writer/...) |
| talent.package_usergir | `parent_email` | значения замаскированы звёздочками в источнике (форма: *****…); категорию по содержимому подтвердить нельзя |
| talent.team_public | `title` | 4 совпадения с email-шаблоном аудита, из них 0 полноформатных адресов (нет доменной зоны); те же значения, что в talent.package_team.title. Контейнером ПДн не является. |
| venue.tag | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: теги площадок |
| venue.venue | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.28, email=0.00, тел=0.00); содержимое: названия площадок; пример: IT *** |

# Предварительный список полей с персональными данными — база `showcase`

Аудит: PostgreSQL 18.6 (за пулером PgBouncer), схемы `nto`, `onti`, `talent`, `venue`.

Основание классификации: имя колонки + подтверждение содержимым (выборка до 50 строк),

**плюс доработка R1: сплошной контентный скан всех 518 текстовых/`jsonb`/`ARRAY` колонок**

(шаблоны: email, телефон строгий и формат РФ, 11-значные последовательности, СНИЛС-формат) —

контейнеры ПДн, не обнаруженные поиском по имени, добавлены в реестр.

Порог подтверждения категории по выборке — совпадение формата не менее 60% непустых значений;

для контентного скана — факт литеральных немаскированных адресов/телефонов в значениях.

**Доработка R3 (D4+D6): все маскированные примеры — шаблоны формата, не раскрывающие значение

(email `*****@domain.ru`, тел `+7***…***`, СНИЛС `***-***-*** **`, значение скрыто `∎∎∎…`);

флаг «прямой указатель на ФИО» = «да» у всех колонок категории ФИО, включая `talent.package_legalentity.director`;

`package_telegramauth.last_name` квалифицирован явно: все непустые значения — только первая буква фамилии

(категория ФИО, обрезана). Каждая маска проверена запросом — совпадений 0 либо ≫5 (сопровождение рядом).**


**Покрытие.** проверено таблиц: 255 (сверено с `select count(*) from information_schema.tables where table_schema in ('nto','onti','talent','venue') and table_type='BASE TABLE'`), кандидатов не найдено: 197, таблиц с кандидатами: 58; представление `talent.team_public` проверено сплошным контентным сканом — кандидаты есть: description (12 литеральных email, 17 телефонов формата РФ), title (4 совпадения с email-шаблоном, 0 полноформатных адресов); те же значения в базовой таблице `talent.package_team`.


**Важно об источнике.** Значительная часть данных в базе уже анонимизирована на стороне источника:

email/телефон/СНИЛС во многих таблицах хранятся звёздочными масками (`*****@domain.ru`, `********`),

фамилии/отчества в `talent.package_user` и `talent.package_personinfo` — одиночными буквами (инициалами),

фамилия в `talent.package_telegramauth.last_name` — только первой буквой (обрезана на источнике, категория ФИО).

Отдельно: `talent.social_auth_usersocialauth.extra_data` содержит также ключи `access_token`/`refresh_token`

(учётные токены соцсетей) — вне категорий ПДн реестра, но требуют режима защиты как учётные данные.


## 1. Поля с персональными данными (подтверждены)

| Таблица | Поле(я) | Категория | Прямой указатель на ФИО | Замер (непустых/выборка, всего строк) | Маскированный пример | Комментарий |
|---|---|---|---|---|---|---|
| nto.profile | `final_description` | email | нет | 299/299, всего 299 | *****@domain.ru | nto.profile |
| nto. | `team_stage_description` | email | нет | 299/299, всего 299 | *****@domain.ru |  |
| nto.task | `description` | комбинированная (email + телефон + СНИЛС-формат) | нет | 13172/13584, всего 13584 | *****@domain.ru / +7***…*** / ***-***-*** ** | nto.task |
| onti.account | `email` | email | нет | 50/50, всего 91940 | *****@domain.ru | onti.account |
| onti.profile | `team_stage_description` | email | нет | 36/48, всего 48 | *****@domain.ru | onti.profile |
| onti.profile_2019 | `questions` | email | нет | 120/129, всего 129 | *****@domain.ru | onti.profile_2019 |
| onti.team | `description` | комбинированная (email + телефон) | нет | 1168/3441, всего 3441 | *****@domain.ru / +7***…*** | onti.team |
| onti. | `status_text` | email | нет | 1329/3441, всего 3441 | *****@domain.ru |  |
| onti.team_2019 | `description` | комбинированная (email + телефон) | нет | 1605/4846, всего 4846 | *****@domain.ru / +7***…*** | onti.team_2019 |
| onti.university | `title` | email | нет | 63676/63676, всего 63676 | *****@domain.ru | onti.university |
| onti.user | `consent_file` | email | нет | 15792/205258, всего 205258 | *****@domain.ru | onti.user |
| onti. | `contact` | комбинированная (email + телефон) | нет | 1847/205258, всего 205258 | *****@domain.ru / +7***…*** |  |
| onti. | `email` | email | нет | 50/50, всего 205258 | *****@domain.ru |  |
| onti. | `midname` | ФИО | да | 17/50, всего 205258 | М*** |  |
| onti. | `name` | ФИО | да | 31/50, всего 205258 | И*** |  |
| onti. | `phone` | телефон | нет | 50/50, всего 205258 | *****… |  |
| onti. | `surname` | ФИО | да | 35/50, всего 205258 | А*** |  |
| talent.package_achievement | `comment` | email | нет | 17751/1565242, всего 1565242 | *****@domain.ru | talent.package_achievement |
| talent. | `link` | комбинированная (email + телефон) | нет | 1565242/1565242, всего 1565242 | *****@domain.ru / +7***…*** |  |
| talent.package_adultconfirmfile | `comment` | email | нет | 431745/431745, всего 431745 | *****@domain.ru | talent.package_adultconfirmfile |
| talent.package_contactlink | `domain` | email | нет | 8399/8399, всего 8399 | *****@domain.ru | talent.package_contactlink |
| talent. | `title` | комбинированная (email + телефон) | нет | 8399/8399, всего 8399 | *****@domain.ru / +7***…*** |  |
| talent. | `url` | email | нет | 8399/8399, всего 8399 | *****@domain.ru |  |
| talent.package_education | `title` | email | нет | 580097/580097, всего 580097 | *****@domain.ru | talent.package_education |
| talent.package_email | `email` | email | нет | 50/50, всего 1533 | *****@domain.ru | talent.package_email |
| talent.package_event | `description` | комбинированная (email + телефон) | нет | 10421/13168, всего 13168 | *****@domain.ru / +7***…*** | talent.package_event |
| talent. | `notification_email_message` | комбинированная (email + телефон) | нет | 13168/13168, всего 13168 | *****@domain.ru / +7***…*** |  |
| talent. | `questionnaire_completed_message` | комбинированная (email + телефон) | нет | 13168/13168, всего 13168 | *****@domain.ru / +7***…*** |  |
| talent.package_eventfield | `help_text` | телефон | нет | 19134/19134, всего 19134 | +7***…*** | talent.package_eventfield |
| talent. | `name` | комбинированная (email + телефон) | нет | 19134/19134, всего 19134 | *****@domain.ru / +7***…*** |  |
| talent. | `options` | email | нет | 19134/19134, всего 19134 | *****@domain.ru |  |
| talent.package_eventlimit | `description` | email | нет | 8172/8172, всего 8172 | *****@domain.ru | talent.package_eventlimit |
| talent.package_eventrequest | `comment` | комбинированная (email + телефон) | нет | 24354/1610917, всего 1610917 | *****@domain.ru / +7***…*** | talent.package_eventrequest |
| talent.package_fileupload | `name` | комбинированная (email + телефон + СНИЛС-формат) | нет | 102158/102158, всего 102158 | *****@domain.ru / +7***…*** / ***-***-*** ** | talent.package_fileupload |
| talent.package_geodata | `region_with_type` | email | нет | 2456291/2456291, всего 2456291 | *****@domain.ru | talent.package_geodata |
| talent.package_legalentity | `director` | ФИО | да | 30/50, всего 6955 | И*** | talent.package_legalentity |
| talent. | `fact_address` | email | нет | 6955/6955, всего 6955 | *****@domain.ru |  |
| talent. | `legal_address` | email | нет | 6955/6955, всего 6955 | *****@domain.ru |  |
| talent. | `signer_email` | email | нет | 16/50, всего 6955 | b***@domain.ru |  |
| talent. | `signer_first_name` | ФИО | да | 16/50, всего 6955 | И*** |  |
| talent. | `signer_last_name` | ФИО | да | 13/50, всего 6955 | И*** |  |
| talent. | `signer_middle_name` | ФИО | да | 16/50, всего 6955 | И*** |  |
| talent. | `signer_phone` | телефон | нет | 20/50, всего 6955 | +7***…*** |  |
| talent.package_organization | `contact_email` | email | нет | 12/50, всего 29027 | *****@domain.ru | talent.package_organization |
| talent. | `contact_first_name` | ФИО | да | 12/50, всего 29027 | И*** |  |
| talent. | `contact_last_name` | ФИО | да | 6/50, всего 29027 | И*** |  |
| talent. | `contact_middle_name` | ФИО | да | 11/50, всего 29027 | И*** |  |
| talent. | `contact_phone` | телефон | нет | 21/50, всего 29027 | +7***…*** |  |
| talent. | `description` | email | нет | 29027/29027, всего 29027 | *****@domain.ru |  |
| talent. | `full_name` | email | нет | 29027/29027, всего 29027 | *****@domain.ru |  |
| talent. | `short_name` | email | нет | 29027/29027, всего 29027 | *****@domain.ru |  |
| talent.package_personinfo | `email` | email | нет | 50/50, всего 435320 | *****@domain.ru | talent.package_personinfo |
| talent. | `first_name` | ФИО | да | 44/50, всего 435320 | И*** |  |
| talent. | `last_name` | ФИО | да | 45/50, всего 435320 | А*** |  |
| talent. | `middle_name` | ФИО | да | 19/50, всего 435320 | А*** |  |
| talent. | `phone` | телефон | нет | 50/50, всего 435320 | *****… |  |
| talent.package_projectartefact | `value_json` | телефон | нет | 4687/4743, всего 4743 | +7***…*** | talent.package_projectartefact |
| talent.package_team | `description` | комбинированная (email + телефон) | нет | 18863/53684, всего 53684 | *****@domain.ru / +7***…*** | talent.package_team |
| talent.package_telegramauth | `first_name` | ФИО | да | 50/50, всего 8692 | И*** | talent.package_telegramauth |
| talent. | `last_name` | ФИО | да | 25/50, всего 8692 | И*** |  |
| talent.package_user | `email` | email | нет | 50/50, всего 947946 | *****@domain.ru | talent.package_user |
| talent. | `first_name` | ФИО | да | 41/50, всего 947946 | И*** |  |
| talent. | `last_name` | ФИО | да | 44/50, всего 947946 | А*** |  |
| talent. | `middle_name` | ФИО | да | 38/50, всего 947946 | А*** |  |
| talent. | `phone` | телефон | нет | 50/50, всего 947946 | *****… |  |
| talent. | `snils` | СНИЛС | нет | 50/50, всего 947946 | ***-***-*** ** |  |
| talent. | `status_text` | email | нет | 947946/947946, всего 947946 | *****@domain.ru |  |
| talent.package_usergir | `parent_phone` | телефон | нет | 50/50, всего 81840 | *****… | talent.package_usergir |
| talent.social_auth_usersocialauth | `extra_data → email` | email | нет | 102827/294734, всего 294734 | *****@domain.ru | talent.social_auth_usersocialauth |
| talent. | `extra_data → first_name` | ФИО | да | 14319/294734, всего 294734 | И*** |  |
| talent. | `extra_data → last_name` | ФИО | да | 14278/294734, всего 294734 | И*** |  |
| talent.team_public | `description` | комбинированная (email + телефон) | нет | 18863/53684, всего 53684 | *****@domain.ru / +7***…*** | talent.team_public |
| venue.contact | `value` | комбинированная (email + телефон) | нет | 8460/8460, всего 8460 | *****@domain.ru / +7***…*** | venue.contact |
| venue.venue | `schedule` | email | нет | 4605/4605, всего 4605 | *****@domain.ru | venue.venue |

## 2. Спорные случаи / требуют ручной проверки

Колонки с подходящим именем, но пустые, с несоответствующим содержимым, хеш-значениями или значениями,
замаскированными в источнике так, что категорию подтвердить нельзя; а также совпадения контентного
скана, не подтверждённые как ПДн (указано в обосновании). Вердикт «наугад» не выносился.

| Таблица | Колонка | Обоснование |
|---|---|---|
| nto.activity_tag | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: теги активностей |
| nto.partner | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия партнёров |
| nto.profile_cluster | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия кластеров профилей |
| nto.profile_tag | `name` | формат совпадает с ФИО (0.66), но таблица не персональная — содержимое: теги профилей |
| nto.season | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия сезонов |
| nto.yacontest_problem | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.37, email=0.00, тел=0.00); содержимое: названия задач Яндекс.Контеста |
| onti.achievement | `name` | формат совпадает с ФИО (0.73), но таблица не персональная — содержимое: названия достижений |
| onti.role | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия ролей |
| onti.team_2019 | `title` | 5 совпадений с email-шаблоном аудита, из них 0 полноформатных адресов (нет доменной зоны). Контейнером ПДн не является. |
| onti.user | `nick` | значения замаскированы звёздочками в источнике (форма: *****…); категорию по содержимому подтвердить нельзя |
| onti.vktemplate | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.50, email=0.00, тел=0.00); содержимое: названия шаблонов ВК |
| talent.auth_group | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия групп прав (Django) |
| talent.auth_permission | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия прав (Django, «Can ...») |
| talent.event_deferred_notifications_templates | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия шаблонов отложенных уведомлений |
| talent.file_meta | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: технические имена файлов (hex-подобные) |
| talent.lock_namespace | `name` | таблица пуста (0 строк) |
| talent.package_achievementrole | `name` | формат совпадает с ФИО (0.88), но таблица не персональная — содержимое: названия ролей достижений |
| talent.package_education | `full_name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия учебных заведений (аббревиатуры) |
| talent.package_eventfinancing | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: статьи финансирования событий; пример: ИЦ *** |
| talent.package_githubrepo | `full_name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.00, email=0.00, тел=0.00); содержимое: названия GitHub-репозиториев (owner/repo) |
| talent.package_githubrepo | `name` | формат совпадает с ФИО (0.72), но таблица не персональная — содержимое: названия GitHub-репозиториев (owner/repo) |
| talent.package_gitlabproject | `name` | формат совпадает с ФИО (0.64), но таблица не персональная — содержимое: названия проектов GitLab; пример: 07 *** |
| talent.package_kaggleprofile | `display_name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.14, email=0.00, тел=0.00); содержимое: профили Kaggle |
| talent.package_legalentity | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.06, email=0.00, тел=0.00); содержимое: юридические лица (подписанты документов) |
| talent.package_persdatahash | `email` | значения — hex-хеши (49/49 выборки), сырые персональные данные не хранятся |
| talent.package_persdatahash | `first_name` | значения — hex-хеши (45/45 выборки), сырые персональные данные не хранятся |
| talent.package_persdatahash | `last_name` | значения — hex-хеши (45/45 выборки), сырые персональные данные не хранятся |
| talent.package_persdatahash | `phone` | значения — hex-хеши (7/7 выборки), сырые персональные данные не хранятся |
| talent.package_programminglanguage | `name` | формат совпадает с ФИО (0.94), но таблица не персональная — содержимое: названия языков программирования |
| talent.package_stackoverflowbadge | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия бейджей StackOverflow |
| talent.package_stackoverflowtag | `name` | формат совпадает с ФИО (0.83), но таблица не персональная — содержимое: теги StackOverflow |
| talent.package_talentsqlquery | `name` | формат совпадает с ФИО (0.89), но таблица не персональная — содержимое: названия SQL-запросов |
| talent.package_team | `title` | 4 совпадения с email-шаблоном аудита, из них 0 полноформатных адресов (нет доменной зоны); 2 телефона формата РФ — ниже порога. Контейнером ПДн не является. |
| talent.package_teamassignmentfield | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: названия полей назначений команд |
| talent.package_teamperson | `writer` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: enum ролей участника команды (unknown/writer/...) |
| talent.package_usergir | `parent_email` | значения замаскированы звёздочками в источнике (форма: *****…); категорию по содержимому подтвердить нельзя |
| talent.team_public | `title` | 4 совпадения с email-шаблоном аудита, из них 0 полноформатных адресов (нет доменной зоны); те же значения, что в talent.package_team.title. Контейнером ПДн не является. |
| venue.tag | `name` | формат совпадает с ФИО (1.00), но таблица не персональная — содержимое: теги площадок |
| venue.venue | `name` | содержимое не подтверждает ни одну категорию ПДн (ФИО-формат=0.28, email=0.00, тел=0.00); содержимое: названия площадок; пример: IT *** |

## 3. Представление `talent.team_public`

**Фактический результат: кандидаты есть** — `description` содержит 12 литеральных email и 17 телефонов
формата РФ; `title` — 4 совпадения с email-шаблоном без доменной зоны (не полноформатные адреса).
Сплошной контентный скан (то же содержимое, что в базовой таблице `talent.package_team`):

| Колонка | Категория | Замер (непустых/всего) | Маскированный пример | Результат |
|---|---|---|---|---|
| `description` | комбинированная (email + телефон) | 18863/53684, всего 53684 | *****@domain.ru / +7***…*** | Представление над talent.package_team (те же значения). Сплошной контентный скан: 12 литеральных email, 17 телефонов формата РФ. Базовый аудит ошибочно записал «кандидатов нет» (проверка только по каталогу колонок). |
| `title` | требует ручной проверки | 53684/53684, всего 53684 | — | 4 совпадения с email-шаблоном аудита, из них 0 полноформатных адресов (нет доменной зоны); те же значения, что в talent.package_team.title. Контейнером ПДн не является. |

## 4. Что добавил сплошной контентный скан (доработка R1)

Базовый аудит отбирал кандидатов по имени колонки. Скан содержимым нашёл контейнеры ПДн вне этого отбора:

- `venue.contact.value` — единственная контактная таблица схемы `venue` (email 2688, телефоны 2787);

- `talent.social_auth_usersocialauth.extra_data` — jsonb-ключи `email` (89085 адресов), `first_name`/`last_name` (ФИО);

- литеральные email в свободном тексте: `nto.task.description` 221, `talent.package_event.description` 1516,

  `talent.package_eventrequest.comment` 498, `talent.package_achievement.comment` 21, `talent.package_fileupload.name` 75,

  `talent.package_team.description` 12 (+`title` 4 совпадения без доменной зоны), `onti.team.description` 18;

- дополнительные контейнеры того же класса, найденные сплошным сканом: `package_contactlink` (title/url/domain),

  шаблоны `package_event.questionnaire_completed_message`/`notification_email_message`, `package_eventfield` (name/options/help_text),

  `package_achievement.link`, `package_eventlimit.description`, `package_projectartefact.value_json`, `onti.team_2019.description`,

  `onti.user.contact` (137 email — пересмотр вердикта), единичные вкрапления email в `nto.profile`, `onti.profile`,

  `onti.university.title`, `onti.user.consent_file`, `package_legalentity` (адреса), `package_organization`,

  `package_user.status_text`, `package_adultconfirmfile.comment`, `package_geodata.region_with_type`, `venue.venue.schedule`.


**Отклонённые ложные срабатывания скана** (не ПДн): корпоративные идентификаторы ИНН/ОГРН/КПП/ОКАТО/ОКТМО

(`onti.university`, `talent.package_education`, `talent.package_legalentity`, `package_legalentityagreement.number`,

`package_organization.organization_code`/`representative_code`); платформенные числовые идентификаторы

(`social_auth.uid` — 0 совпадений формата тел. РФ, `package_eventrequest.stepik/github/leader/vk/yandex_uid`);

годы-диапазоны (`package_eventstatistic.year`, `package_organizationstatistic.year`); URL-артефакт (имя файла `2x.png`, ложное совпадение email-шаблона из-за символа-разделителя)

(`nto.banner.img`); заглушки `example.ru` (`package_eventfield.help_text`, email-часть); совпадения email-шаблона

без доменной зоны (`package_team.title`, `onti.team_2019.title`); email-шум в уже зарегистрированных ФИО-колонках

(`package_personinfo.first_name` 181, `package_user.first_name` 9, `onti.user.name` 9).


## 5. Флаги «прямой указатель на ФИО» (доработка R3, дефект D6)

Флаг «да» выставлен у всех колонок категории ФИО — 20 колонок, включая `talent.package_legalentity.director`

(ФИО директора организации — прямой указатель на ФИО). Расхождений «категория ФИО, флаг нет» — 0.

Обрезка значения на источнике не является основанием выводить поле из категории:

`talent.package_telegramauth.last_name` — все 3817 непустых значений хранят только первую букву фамилии

(категория ФИО, обрезана); `talent.package_telegramauth.first_name` — полные имена (8462 из 8692 длиной >1).


## 6. Итог (финальная сборка R1 → R2 → R3)

- Кандидатов по имени (базовый аудит): 72 колонок в 40 таблицах.

- После доработки R1 (контентный скан): 113 колонок (включая представление `talent.team_public`).

- Подтверждено как персональные данные: 74 колонок (ФИО / СНИЛС / телефон / email / комбинированные).

- Требуют ручной проверки: 39 колонок (см. раздел 2).

- Все маскированные примеры проверены запросом `count(*) … where <col> ~ '<regex по видимым символам>'`:

  совпадений 0 либо ≫5 — ни одна маска не выделяет запись (сопровождение: `R3_soprovozhdenie.md`).

- проверено таблиц: 255, кандидатов не найдено: 197, таблиц с кандидатами: 58; представление `talent.team_public` — кандидаты есть.

