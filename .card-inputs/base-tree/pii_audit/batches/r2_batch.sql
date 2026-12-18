SET statement_timeout='120s';;;
-- R2 sample nto.activity_tag|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from nto."activity_tag" order by random() limit 50) s;;;
-- R2 total nto.activity_tag|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from nto."activity_tag";;;
-- R2 sample nto.partner|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from nto."partner" order by random() limit 50) s;;;
-- R2 total nto.partner|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from nto."partner";;;
-- R2 sample nto.profile_cluster|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from nto."profile_cluster" order by random() limit 50) s;;;
-- R2 total nto.profile_cluster|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from nto."profile_cluster";;;
-- R2 sample nto.profile_tag|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from nto."profile_tag" order by random() limit 50) s;;;
-- R2 total nto.profile_tag|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from nto."profile_tag";;;
-- R2 sample nto.season|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from nto."season" order by random() limit 50) s;;;
-- R2 total nto.season|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from nto."season";;;
-- R2 sample nto.yacontest_problem|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from nto."yacontest_problem" order by random() limit 50) s;;;
-- R2 total nto.yacontest_problem|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from nto."yacontest_problem";;;
-- R2 sample onti.account|email
select count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."account" order by random() limit 50) s;;;
-- R2 total onti.account|email
select count(*)::text as total, count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as total_nn from onti."account";;;
-- R2 sample onti.achievement|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."achievement" order by random() limit 50) s;;;
-- R2 total onti.achievement|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from onti."achievement";;;
-- R2 sample onti.role|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."role" order by random() limit 50) s;;;
-- R2 total onti.role|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from onti."role";;;
-- R2 sample onti.user|nick
select count(*) filter (where btrim(coalesce("nick"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."user" order by random() limit 50) s;;;
-- R2 total onti.user|nick
select count(*)::text as total, count(*) filter (where btrim(coalesce("nick"::text,''))<>'')::text as total_nn from onti."user";;;
-- R2 sample onti.user|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."user" order by random() limit 50) s;;;
-- R2 total onti.user|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from onti."user";;;
-- R2 sample onti.user|surname
select count(*) filter (where btrim(coalesce("surname"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."user" order by random() limit 50) s;;;
-- R2 total onti.user|surname
select count(*)::text as total, count(*) filter (where btrim(coalesce("surname"::text,''))<>'')::text as total_nn from onti."user";;;
-- R2 sample onti.user|midname
select count(*) filter (where btrim(coalesce("midname"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."user" order by random() limit 50) s;;;
-- R2 total onti.user|midname
select count(*)::text as total, count(*) filter (where btrim(coalesce("midname"::text,''))<>'')::text as total_nn from onti."user";;;
-- R2 sample onti.user|phone
select count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."user" order by random() limit 50) s;;;
-- R2 total onti.user|phone
select count(*)::text as total, count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as total_nn from onti."user";;;
-- R2 sample onti.user|contact
select count(*) filter (where btrim(coalesce("contact"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."user" order by random() limit 50) s;;;
-- R2 total onti.user|contact
select count(*)::text as total, count(*) filter (where btrim(coalesce("contact"::text,''))<>'')::text as total_nn from onti."user";;;
-- R2 sample onti.user|email
select count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."user" order by random() limit 50) s;;;
-- R2 total onti.user|email
select count(*)::text as total, count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as total_nn from onti."user";;;
-- R2 sample onti.vktemplate|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from onti."vktemplate" order by random() limit 50) s;;;
-- R2 total onti.vktemplate|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from onti."vktemplate";;;
-- R2 sample talent.auth_group|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."auth_group" order by random() limit 50) s;;;
-- R2 total talent.auth_group|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."auth_group";;;
-- R2 sample talent.auth_permission|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."auth_permission" order by random() limit 50) s;;;
-- R2 total talent.auth_permission|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."auth_permission";;;
-- R2 sample talent.event_deferred_notifications_templates|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."event_deferred_notifications_templates" order by random() limit 50) s;;;
-- R2 total talent.event_deferred_notifications_templates|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."event_deferred_notifications_templates";;;
-- R2 sample talent.file_meta|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."file_meta" order by random() limit 50) s;;;
-- R2 total talent.file_meta|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."file_meta";;;
-- R2 sample talent.lock_namespace|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."lock_namespace" order by random() limit 50) s;;;
-- R2 total talent.lock_namespace|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."lock_namespace";;;
-- R2 sample talent.package_achievementrole|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_achievementrole" order by random() limit 50) s;;;
-- R2 total talent.package_achievementrole|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_achievementrole";;;
-- R2 sample talent.package_education|full_name
select count(*) filter (where btrim(coalesce("full_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_education" order by random() limit 50) s;;;
-- R2 total talent.package_education|full_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("full_name"::text,''))<>'')::text as total_nn from talent."package_education";;;
-- R2 sample talent.package_email|email
select count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_email" order by random() limit 50) s;;;
-- R2 total talent.package_email|email
select count(*)::text as total, count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as total_nn from talent."package_email";;;
-- R2 sample talent.package_eventfield|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_eventfield" order by random() limit 50) s;;;
-- R2 total talent.package_eventfield|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_eventfield";;;
-- R2 sample talent.package_eventfinancing|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_eventfinancing" order by random() limit 50) s;;;
-- R2 total talent.package_eventfinancing|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_eventfinancing";;;
-- R2 sample talent.package_fileupload|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_fileupload" order by random() limit 50) s;;;
-- R2 total talent.package_fileupload|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_fileupload";;;
-- R2 sample talent.package_githubrepo|full_name
select count(*) filter (where btrim(coalesce("full_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_githubrepo" order by random() limit 50) s;;;
-- R2 total talent.package_githubrepo|full_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("full_name"::text,''))<>'')::text as total_nn from talent."package_githubrepo";;;
-- R2 sample talent.package_githubrepo|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_githubrepo" order by random() limit 50) s;;;
-- R2 total talent.package_githubrepo|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_githubrepo";;;
-- R2 sample talent.package_gitlabproject|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_gitlabproject" order by random() limit 50) s;;;
-- R2 total talent.package_gitlabproject|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_gitlabproject";;;
-- R2 sample talent.package_kaggleprofile|display_name
select count(*) filter (where btrim(coalesce("display_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_kaggleprofile" order by random() limit 50) s;;;
-- R2 total talent.package_kaggleprofile|display_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("display_name"::text,''))<>'')::text as total_nn from talent."package_kaggleprofile";;;
-- R2 sample talent.package_legalentity|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_legalentity" order by random() limit 50) s;;;
-- R2 total talent.package_legalentity|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_legalentity";;;
-- R2 sample talent.package_legalentity|director
select count(*) filter (where btrim(coalesce("director"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_legalentity" order by random() limit 50) s;;;
-- R2 total talent.package_legalentity|director
select count(*)::text as total, count(*) filter (where btrim(coalesce("director"::text,''))<>'')::text as total_nn from talent."package_legalentity";;;
-- R2 sample talent.package_legalentity|signer_email
select count(*) filter (where btrim(coalesce("signer_email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_legalentity" order by random() limit 50) s;;;
-- R2 total talent.package_legalentity|signer_email
select count(*)::text as total, count(*) filter (where btrim(coalesce("signer_email"::text,''))<>'')::text as total_nn from talent."package_legalentity";;;
-- R2 sample talent.package_legalentity|signer_phone
select count(*) filter (where btrim(coalesce("signer_phone"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_legalentity" order by random() limit 50) s;;;
-- R2 total talent.package_legalentity|signer_phone
select count(*)::text as total, count(*) filter (where btrim(coalesce("signer_phone"::text,''))<>'')::text as total_nn from talent."package_legalentity";;;
-- R2 sample talent.package_legalentity|signer_first_name
select count(*) filter (where btrim(coalesce("signer_first_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_legalentity" order by random() limit 50) s;;;
-- R2 total talent.package_legalentity|signer_first_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("signer_first_name"::text,''))<>'')::text as total_nn from talent."package_legalentity";;;
-- R2 sample talent.package_legalentity|signer_last_name
select count(*) filter (where btrim(coalesce("signer_last_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_legalentity" order by random() limit 50) s;;;
-- R2 total talent.package_legalentity|signer_last_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("signer_last_name"::text,''))<>'')::text as total_nn from talent."package_legalentity";;;
-- R2 sample talent.package_legalentity|signer_middle_name
select count(*) filter (where btrim(coalesce("signer_middle_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_legalentity" order by random() limit 50) s;;;
-- R2 total talent.package_legalentity|signer_middle_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("signer_middle_name"::text,''))<>'')::text as total_nn from talent."package_legalentity";;;
-- R2 sample talent.package_organization|full_name
select count(*) filter (where btrim(coalesce("full_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_organization" order by random() limit 50) s;;;
-- R2 total talent.package_organization|full_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("full_name"::text,''))<>'')::text as total_nn from talent."package_organization";;;
-- R2 sample talent.package_organization|contact_email
select count(*) filter (where btrim(coalesce("contact_email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_organization" order by random() limit 50) s;;;
-- R2 total talent.package_organization|contact_email
select count(*)::text as total, count(*) filter (where btrim(coalesce("contact_email"::text,''))<>'')::text as total_nn from talent."package_organization";;;
-- R2 sample talent.package_organization|contact_phone
select count(*) filter (where btrim(coalesce("contact_phone"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_organization" order by random() limit 50) s;;;
-- R2 total talent.package_organization|contact_phone
select count(*)::text as total, count(*) filter (where btrim(coalesce("contact_phone"::text,''))<>'')::text as total_nn from talent."package_organization";;;
-- R2 sample talent.package_organization|contact_first_name
select count(*) filter (where btrim(coalesce("contact_first_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_organization" order by random() limit 50) s;;;
-- R2 total talent.package_organization|contact_first_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("contact_first_name"::text,''))<>'')::text as total_nn from talent."package_organization";;;
-- R2 sample talent.package_organization|contact_last_name
select count(*) filter (where btrim(coalesce("contact_last_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_organization" order by random() limit 50) s;;;
-- R2 total talent.package_organization|contact_last_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("contact_last_name"::text,''))<>'')::text as total_nn from talent."package_organization";;;
-- R2 sample talent.package_organization|contact_middle_name
select count(*) filter (where btrim(coalesce("contact_middle_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_organization" order by random() limit 50) s;;;
-- R2 total talent.package_organization|contact_middle_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("contact_middle_name"::text,''))<>'')::text as total_nn from talent."package_organization";;;
-- R2 sample talent.package_persdatahash|email
select count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_persdatahash" order by random() limit 50) s;;;
-- R2 total talent.package_persdatahash|email
select count(*)::text as total, count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as total_nn from talent."package_persdatahash";;;
-- R2 sample talent.package_persdatahash|first_name
select count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_persdatahash" order by random() limit 50) s;;;
-- R2 total talent.package_persdatahash|first_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as total_nn from talent."package_persdatahash";;;
-- R2 sample talent.package_persdatahash|last_name
select count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_persdatahash" order by random() limit 50) s;;;
-- R2 total talent.package_persdatahash|last_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as total_nn from talent."package_persdatahash";;;
-- R2 sample talent.package_persdatahash|phone
select count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_persdatahash" order by random() limit 50) s;;;
-- R2 total talent.package_persdatahash|phone
select count(*)::text as total, count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as total_nn from talent."package_persdatahash";;;
-- R2 sample talent.package_personinfo|first_name
select count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_personinfo" order by random() limit 50) s;;;
-- R2 total talent.package_personinfo|first_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as total_nn from talent."package_personinfo";;;
-- R2 sample talent.package_personinfo|last_name
select count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_personinfo" order by random() limit 50) s;;;
-- R2 total talent.package_personinfo|last_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as total_nn from talent."package_personinfo";;;
-- R2 sample talent.package_personinfo|middle_name
select count(*) filter (where btrim(coalesce("middle_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_personinfo" order by random() limit 50) s;;;
-- R2 total talent.package_personinfo|middle_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("middle_name"::text,''))<>'')::text as total_nn from talent."package_personinfo";;;
-- R2 sample talent.package_personinfo|email
select count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_personinfo" order by random() limit 50) s;;;
-- R2 total talent.package_personinfo|email
select count(*)::text as total, count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as total_nn from talent."package_personinfo";;;
-- R2 sample talent.package_personinfo|phone
select count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_personinfo" order by random() limit 50) s;;;
-- R2 total talent.package_personinfo|phone
select count(*)::text as total, count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as total_nn from talent."package_personinfo";;;
-- R2 sample talent.package_programminglanguage|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_programminglanguage" order by random() limit 50) s;;;
-- R2 total talent.package_programminglanguage|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_programminglanguage";;;
-- R2 sample talent.package_stackoverflowbadge|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_stackoverflowbadge" order by random() limit 50) s;;;
-- R2 total talent.package_stackoverflowbadge|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_stackoverflowbadge";;;
-- R2 sample talent.package_stackoverflowtag|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_stackoverflowtag" order by random() limit 50) s;;;
-- R2 total talent.package_stackoverflowtag|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_stackoverflowtag";;;
-- R2 sample talent.package_talentsqlquery|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_talentsqlquery" order by random() limit 50) s;;;
-- R2 total talent.package_talentsqlquery|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_talentsqlquery";;;
-- R2 sample talent.package_teamassignmentfield|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_teamassignmentfield" order by random() limit 50) s;;;
-- R2 total talent.package_teamassignmentfield|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from talent."package_teamassignmentfield";;;
-- R2 sample talent.package_teamperson|writer
select count(*) filter (where btrim(coalesce("writer"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_teamperson" order by random() limit 50) s;;;
-- R2 total talent.package_teamperson|writer
select count(*)::text as total, count(*) filter (where btrim(coalesce("writer"::text,''))<>'')::text as total_nn from talent."package_teamperson";;;
-- R2 sample talent.package_telegramauth|first_name
select count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_telegramauth" order by random() limit 50) s;;;
-- R2 total talent.package_telegramauth|first_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as total_nn from talent."package_telegramauth";;;
-- R2 sample talent.package_telegramauth|last_name
select count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_telegramauth" order by random() limit 50) s;;;
-- R2 total talent.package_telegramauth|last_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as total_nn from talent."package_telegramauth";;;
-- R2 sample talent.package_user|first_name
select count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_user" order by random() limit 50) s;;;
-- R2 total talent.package_user|first_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("first_name"::text,''))<>'')::text as total_nn from talent."package_user";;;
-- R2 sample talent.package_user|last_name
select count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_user" order by random() limit 50) s;;;
-- R2 total talent.package_user|last_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("last_name"::text,''))<>'')::text as total_nn from talent."package_user";;;
-- R2 sample talent.package_user|email
select count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_user" order by random() limit 50) s;;;
-- R2 total talent.package_user|email
select count(*)::text as total, count(*) filter (where btrim(coalesce("email"::text,''))<>'')::text as total_nn from talent."package_user";;;
-- R2 sample talent.package_user|phone
select count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_user" order by random() limit 50) s;;;
-- R2 total talent.package_user|phone
select count(*)::text as total, count(*) filter (where btrim(coalesce("phone"::text,''))<>'')::text as total_nn from talent."package_user";;;
-- R2 sample talent.package_user|middle_name
select count(*) filter (where btrim(coalesce("middle_name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_user" order by random() limit 50) s;;;
-- R2 total talent.package_user|middle_name
select count(*)::text as total, count(*) filter (where btrim(coalesce("middle_name"::text,''))<>'')::text as total_nn from talent."package_user";;;
-- R2 sample talent.package_user|snils
select count(*) filter (where btrim(coalesce("snils"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_user" order by random() limit 50) s;;;
-- R2 total talent.package_user|snils
select count(*)::text as total, count(*) filter (where btrim(coalesce("snils"::text,''))<>'')::text as total_nn from talent."package_user";;;
-- R2 sample talent.package_usergir|parent_phone
select count(*) filter (where btrim(coalesce("parent_phone"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_usergir" order by random() limit 50) s;;;
-- R2 total talent.package_usergir|parent_phone
select count(*)::text as total, count(*) filter (where btrim(coalesce("parent_phone"::text,''))<>'')::text as total_nn from talent."package_usergir";;;
-- R2 sample talent.package_usergir|parent_email
select count(*) filter (where btrim(coalesce("parent_email"::text,''))<>'')::text as nn, count(*)::text as n from (select * from talent."package_usergir" order by random() limit 50) s;;;
-- R2 total talent.package_usergir|parent_email
select count(*)::text as total, count(*) filter (where btrim(coalesce("parent_email"::text,''))<>'')::text as total_nn from talent."package_usergir";;;
-- R2 sample venue.tag|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from venue."tag" order by random() limit 50) s;;;
-- R2 total venue.tag|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from venue."tag";;;
-- R2 sample venue.venue|name
select count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as nn, count(*)::text as n from (select * from venue."venue" order by random() limit 50) s;;;
-- R2 total venue.venue|name
select count(*)::text as total, count(*) filter (where btrim(coalesce("name"::text,''))<>'')::text as total_nn from venue."venue"