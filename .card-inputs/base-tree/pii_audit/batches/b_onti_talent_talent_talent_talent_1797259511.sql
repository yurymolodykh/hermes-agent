SET statement_timeout='90s';;;
/*T=onti.vktemplate|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM onti."vktemplate";;;
/*T=onti.vktemplate|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("name"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM onti."vktemplate" ORDER BY random() LIMIT 50) s;;;
/*T=talent.auth_group|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."auth_group";;;
/*T=talent.auth_group|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("name"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."auth_group" ORDER BY random() LIMIT 50) s;;;
/*T=talent.auth_permission|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."auth_permission";;;
/*T=talent.auth_permission|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("name"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."auth_permission" ORDER BY random() LIMIT 50) s;;;
/*T=talent.event_deferred_notifications_templates|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."event_deferred_notifications_templates";;;
/*T=talent.event_deferred_notifications_templates|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("name"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."event_deferred_notifications_templates" ORDER BY random() LIMIT 50) s;;;
/*T=talent.file_meta|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."file_meta";;;
/*T=talent.file_meta|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("name"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."file_meta" ORDER BY random() LIMIT 50) s