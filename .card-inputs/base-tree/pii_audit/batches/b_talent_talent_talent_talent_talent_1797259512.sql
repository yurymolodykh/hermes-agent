SET statement_timeout='90s';;;
/*T=talent.lock_namespace|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."lock_namespace";;;
/*T=talent.lock_namespace|K=sample*/ SELECT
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
FROM (SELECT * FROM talent."lock_namespace" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_achievementrole|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_achievementrole";;;
/*T=talent.package_achievementrole|K=sample*/ SELECT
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
FROM (SELECT * FROM talent."package_achievementrole" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_education|K=total*/ SELECT count(*) AS total, count(nullif(trim("full_name"::text),'')) AS c0_nn FROM talent."package_education";;;
/*T=talent.package_education|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("full_name"::text),'')) AS c0_nn,
  count(*) filter (where "full_name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("full_name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("full_name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "full_name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "full_name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "full_name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("full_name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "full_name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("full_name"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "full_name"::text like '%*%') AS c0_star,
  count(*) filter (where "full_name"::text like '%*%' and translate("full_name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("full_name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("full_name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."package_education" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_email|K=total*/ SELECT count(*) AS total, count(nullif(trim("email"::text),'')) AS c0_nn FROM talent."package_email";;;
/*T=talent.package_email|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("email"::text),'')) AS c0_nn,
  count(*) filter (where "email"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("email"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("email"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "email"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "email"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "email"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("email"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "email"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("email"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "email"::text like '%*%') AS c0_star,
  count(*) filter (where "email"::text like '%*%' and translate("email"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(case when position('@' in "email"::text)>0 then left(translate(split_part("email"::text,'@',1),'|/','//'),1)||'***@domain.ru' else left(translate("email"::text, E'\n\r\t|', '    '),3)||'***' end) filter (where nullif(trim("email"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."package_email" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_eventfield|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_eventfield";;;
/*T=talent.package_eventfield|K=sample*/ SELECT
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
FROM (SELECT * FROM talent."package_eventfield" ORDER BY random() LIMIT 50) s