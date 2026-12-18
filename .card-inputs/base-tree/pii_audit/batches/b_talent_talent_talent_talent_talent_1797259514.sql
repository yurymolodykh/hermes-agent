SET statement_timeout='90s';;;
/*T=talent.package_stackoverflowbadge|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_stackoverflowbadge";;;
/*T=talent.package_stackoverflowbadge|K=sample*/ SELECT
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
FROM (SELECT * FROM talent."package_stackoverflowbadge" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_stackoverflowtag|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_stackoverflowtag";;;
/*T=talent.package_stackoverflowtag|K=sample*/ SELECT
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
FROM (SELECT * FROM talent."package_stackoverflowtag" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_talentsqlquery|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_talentsqlquery";;;
/*T=talent.package_talentsqlquery|K=sample*/ SELECT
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
FROM (SELECT * FROM talent."package_talentsqlquery" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_teamassignmentfield|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_teamassignmentfield";;;
/*T=talent.package_teamassignmentfield|K=sample*/ SELECT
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
FROM (SELECT * FROM talent."package_teamassignmentfield" ORDER BY random() LIMIT 50) s;;;
/*T=talent.package_teamperson|K=total*/ SELECT count(*) AS total, count(nullif(trim("writer"::text),'')) AS c0_nn FROM talent."package_teamperson";;;
/*T=talent.package_teamperson|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("writer"::text),'')) AS c0_nn,
  count(*) filter (where "writer"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("writer"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("writer"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "writer"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "writer"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "writer"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("writer"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "writer"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where trim("writer"::text) ~* '^[0-9a-f]{16,64}$') AS c0_hex,
  count(*) filter (where "writer"::text like '%*%') AS c0_star,
  count(*) filter (where "writer"::text like '%*%' and translate("writer"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("writer"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("writer"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."package_teamperson" ORDER BY random() LIMIT 50) s