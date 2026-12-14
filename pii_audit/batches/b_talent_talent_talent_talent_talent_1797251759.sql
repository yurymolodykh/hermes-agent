SET statement_timeout='90s';;;
/*T=talent.package_eventfinancing|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_eventfinancing";;;
/*T=talent.package_eventfinancing|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."package_eventfinancing" LIMIT 50) s;;;
/*T=talent.package_fileupload|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_fileupload";;;
/*T=talent.package_fileupload|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."package_fileupload" LIMIT 50) s;;;
/*T=talent.package_githubrepo|K=total*/ SELECT count(*) AS total, count(nullif(trim("full_name"::text),'')) AS c0_nn, count(nullif(trim("name"::text),'')) AS c1_nn FROM talent."package_githubrepo";;;
/*T=talent.package_githubrepo|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("full_name"::text),'')) AS c0_nn,
  count(*) filter (where "full_name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("full_name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("full_name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "full_name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "full_name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "full_name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("full_name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "full_name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where "full_name"::text like '%*%') AS c0_star,
  count(*) filter (where "full_name"::text like '%*%' and translate("full_name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("full_name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("full_name"::text),'') is not null) AS c0_mask,
  count(nullif(trim("name"::text),'')) AS c1_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c1_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c1_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c1_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c1_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c1_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c1_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c1_cyr,
  count(*) filter (where "name"::text like '%*%') AS c1_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c1_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c1_mask
FROM (SELECT * FROM talent."package_githubrepo" LIMIT 50) s;;;
/*T=talent.package_gitlabproject|K=total*/ SELECT count(*) AS total, count(nullif(trim("name"::text),'')) AS c0_nn FROM talent."package_gitlabproject";;;
/*T=talent.package_gitlabproject|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("name"::text),'')) AS c0_nn,
  count(*) filter (where "name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where "name"::text like '%*%') AS c0_star,
  count(*) filter (where "name"::text like '%*%' and translate("name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."package_gitlabproject" LIMIT 50) s;;;
/*T=talent.package_kaggleprofile|K=total*/ SELECT count(*) AS total, count(nullif(trim("display_name"::text),'')) AS c0_nn FROM talent."package_kaggleprofile";;;
/*T=talent.package_kaggleprofile|K=sample*/ SELECT
  count(*) AS sample_n,
  count(nullif(trim("display_name"::text),'')) AS c0_nn,
  count(*) filter (where "display_name"::text ~* '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$') AS c0_email,
  count(*) filter (where regexp_replace("display_name"::text,'[^0-9]','','g') ~ '^(7|8)?[4-9][0-9]{9}$') AS c0_phone,
  count(*) filter (where regexp_replace("display_name"::text,'[^0-9]','','g') ~ '^[0-9]{11}$') AS c0_snils,
  count(*) filter (where "display_name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$') AS c0_fio,
  count(*) filter (where "display_name"::text ~* '^[а-яёa-z][а-яёa-z'' -]{1,80}$' and "display_name"::text ~ '^[^ ]+( +[^ ]+)+$') AS c0_fio_multi,
  count(*) filter (where trim("display_name"::text) ~* '^[а-яёa-z][. ]?$') AS c0_init,
  count(*) filter (where "display_name"::text ~ '[А-Яа-яЁё]') AS c0_cyr,
  count(*) filter (where "display_name"::text like '%*%') AS c0_star,
  count(*) filter (where "display_name"::text like '%*%' and translate("display_name"::text, '0123456789+()-* .#@', '') = '') AS c0_masklike,
  min(left(translate("display_name"::text, E'\n\r\t|', '    '),3)||'***') filter (where nullif(trim("display_name"::text),'') is not null) AS c0_mask
FROM (SELECT * FROM talent."package_kaggleprofile" LIMIT 50) s