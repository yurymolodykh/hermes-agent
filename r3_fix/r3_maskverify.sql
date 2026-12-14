SET statement_timeout='120s';;;
-- nto.activity_tag.name
select count(*) from nto."activity_tag" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- nto.partner.name
select count(*) from nto."partner" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- nto.profile_cluster.name
select count(*) from nto."profile_cluster" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- nto.profile_tag.name
select count(*) from nto."profile_tag" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- nto.season.name
select count(*) from nto."season" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- nto.yacontest_problem.name
select count(*) from nto."yacontest_problem" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- onti.account.email
select count(*) from onti."account" where btrim(coalesce("email"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- onti.achievement.name
select count(*) from onti."achievement" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- onti.role.name
select count(*) from onti."role" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- onti.user.contact
select count(*) from onti."user" where btrim(coalesce("contact"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- onti.user.email
select count(*) from onti."user" where btrim(coalesce("email"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- onti.user.midname
select count(*) from onti."user" where btrim(coalesce("midname"::text,'')) ~ 'М.*.*.*';;;
-- onti.user.name
select count(*) from onti."user" where btrim(coalesce("name"::text,'')) ~ 'И.*.*.*';;;
-- onti.user.nick
select count(*) from onti."user" where btrim(coalesce("nick"::text,'')) ~ '.*.*.*.*.*.*';;;
-- onti.user.phone
select count(*) from onti."user" where btrim(coalesce("phone"::text,'')) ~ '.*.*.*.*.*.*';;;
-- onti.user.surname
select count(*) from onti."user" where btrim(coalesce("surname"::text,'')) ~ 'А.*.*.*';;;
-- onti.vktemplate.name
select count(*) from onti."vktemplate" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.auth_group.name
select count(*) from talent."auth_group" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.auth_permission.name
select count(*) from talent."auth_permission" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.event_deferred_notifications_templates.name
select count(*) from talent."event_deferred_notifications_templates" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.file_meta.name
select count(*) from talent."file_meta" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_achievementrole.name
select count(*) from talent."package_achievementrole" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_education.full_name
select count(*) from talent."package_education" where btrim(coalesce("full_name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_email.email
select count(*) from talent."package_email" where btrim(coalesce("email"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_eventfield.name
select count(*) from talent."package_eventfield" where btrim(coalesce("name"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.package_eventfinancing.name
select count(*) from talent."package_eventfinancing" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_fileupload.name
select count(*) from talent."package_fileupload" where btrim(coalesce("name"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*\ /\ .*.*.*\-.*.*.*\-.*.*.*\ .*.*';;;
-- talent.package_githubrepo.full_name
select count(*) from talent."package_githubrepo" where btrim(coalesce("full_name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_githubrepo.name
select count(*) from talent."package_githubrepo" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_gitlabproject.name
select count(*) from talent."package_gitlabproject" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_kaggleprofile.display_name
select count(*) from talent."package_kaggleprofile" where btrim(coalesce("display_name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_legalentity.director
select count(*) from talent."package_legalentity" where btrim(coalesce("director"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_legalentity.name
select count(*) from talent."package_legalentity" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_legalentity.signer_email
select count(*) from talent."package_legalentity" where btrim(coalesce("signer_email"::text,'')) ~ 'b.*.*.*@domain\.ru';;;
-- talent.package_legalentity.signer_first_name
select count(*) from talent."package_legalentity" where btrim(coalesce("signer_first_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_legalentity.signer_last_name
select count(*) from talent."package_legalentity" where btrim(coalesce("signer_last_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_legalentity.signer_middle_name
select count(*) from talent."package_legalentity" where btrim(coalesce("signer_middle_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_legalentity.signer_phone
select count(*) from talent."package_legalentity" where btrim(coalesce("signer_phone"::text,'')) ~ '\+7.*.*.*.*.*.*.*';;;
-- talent.package_organization.contact_email
select count(*) from talent."package_organization" where btrim(coalesce("contact_email"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_organization.contact_first_name
select count(*) from talent."package_organization" where btrim(coalesce("contact_first_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_organization.contact_last_name
select count(*) from talent."package_organization" where btrim(coalesce("contact_last_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_organization.contact_middle_name
select count(*) from talent."package_organization" where btrim(coalesce("contact_middle_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_organization.contact_phone
select count(*) from talent."package_organization" where btrim(coalesce("contact_phone"::text,'')) ~ '\+7.*.*.*.*.*.*.*';;;
-- talent.package_organization.full_name
select count(*) from talent."package_organization" where btrim(coalesce("full_name"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_persdatahash.email
select count(*) from talent."package_persdatahash" where btrim(coalesce("email"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_persdatahash.first_name
select count(*) from talent."package_persdatahash" where btrim(coalesce("first_name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_persdatahash.last_name
select count(*) from talent."package_persdatahash" where btrim(coalesce("last_name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_persdatahash.phone
select count(*) from talent."package_persdatahash" where btrim(coalesce("phone"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_personinfo.email
select count(*) from talent."package_personinfo" where btrim(coalesce("email"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_personinfo.first_name
select count(*) from talent."package_personinfo" where btrim(coalesce("first_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_personinfo.last_name
select count(*) from talent."package_personinfo" where btrim(coalesce("last_name"::text,'')) ~ 'А.*.*.*';;;
-- talent.package_personinfo.middle_name
select count(*) from talent."package_personinfo" where btrim(coalesce("middle_name"::text,'')) ~ 'А.*.*.*';;;
-- talent.package_personinfo.phone
select count(*) from talent."package_personinfo" where btrim(coalesce("phone"::text,'')) ~ '.*.*.*.*.*.*';;;
-- talent.package_programminglanguage.name
select count(*) from talent."package_programminglanguage" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_stackoverflowbadge.name
select count(*) from talent."package_stackoverflowbadge" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_stackoverflowtag.name
select count(*) from talent."package_stackoverflowtag" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_talentsqlquery.name
select count(*) from talent."package_talentsqlquery" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_teamassignmentfield.name
select count(*) from talent."package_teamassignmentfield" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_teamperson.writer
select count(*) from talent."package_teamperson" where btrim(coalesce("writer"::text,'')) ~ '∎∎∎.*';;;
-- talent.package_telegramauth.first_name
select count(*) from talent."package_telegramauth" where btrim(coalesce("first_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_telegramauth.last_name
select count(*) from talent."package_telegramauth" where btrim(coalesce("last_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_user.email
select count(*) from talent."package_user" where btrim(coalesce("email"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_user.first_name
select count(*) from talent."package_user" where btrim(coalesce("first_name"::text,'')) ~ 'И.*.*.*';;;
-- talent.package_user.last_name
select count(*) from talent."package_user" where btrim(coalesce("last_name"::text,'')) ~ 'А.*.*.*';;;
-- talent.package_user.middle_name
select count(*) from talent."package_user" where btrim(coalesce("middle_name"::text,'')) ~ 'А.*.*.*';;;
-- talent.package_user.phone
select count(*) from talent."package_user" where btrim(coalesce("phone"::text,'')) ~ '.*.*.*.*.*.*';;;
-- talent.package_user.snils
select count(*) from talent."package_user" where btrim(coalesce("snils"::text,'')) ~ '.*.*.*\-.*.*.*\-.*.*.*\ .*.*';;;
-- talent.package_usergir.parent_email
select count(*) from talent."package_usergir" where btrim(coalesce("parent_email"::text,'')) ~ '.*.*.*.*.*.*';;;
-- talent.package_usergir.parent_phone
select count(*) from talent."package_usergir" where btrim(coalesce("parent_phone"::text,'')) ~ '.*.*.*.*.*.*';;;
-- venue.tag.name
select count(*) from venue."tag" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- venue.venue.name
select count(*) from venue."venue" where btrim(coalesce("name"::text,'')) ~ '∎∎∎.*';;;
-- venue.contact.value
select count(*) from venue."contact" where btrim(coalesce("value"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.social_auth_usersocialauth.extra_data → email
select count(*) from talent."social_auth_usersocialauth" where btrim(coalesce(extra_data->>'email'::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.social_auth_usersocialauth.extra_data → first_name
select count(*) from talent."social_auth_usersocialauth" where btrim(coalesce(extra_data->>'first_name'::text,'')) ~ 'И.*.*.*';;;
-- talent.social_auth_usersocialauth.extra_data → last_name
select count(*) from talent."social_auth_usersocialauth" where btrim(coalesce(extra_data->>'last_name'::text,'')) ~ 'И.*.*.*';;;
-- nto.task.description
select count(*) from nto."task" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*\ /\ .*.*.*\-.*.*.*\-.*.*.*\ .*.*';;;
-- talent.package_event.description
select count(*) from talent."package_event" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.package_eventrequest.comment
select count(*) from talent."package_eventrequest" where btrim(coalesce("comment"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.package_achievement.comment
select count(*) from talent."package_achievement" where btrim(coalesce("comment"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_team.description
select count(*) from talent."package_team" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- onti.team.description
select count(*) from onti."team" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- onti.team.status_text
select count(*) from onti."team" where btrim(coalesce("status_text"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- onti.team_2019.description
select count(*) from onti."team_2019" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- nto.profile.team_stage_description
select count(*) from nto."profile" where btrim(coalesce("team_stage_description"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- nto.profile.final_description
select count(*) from nto."profile" where btrim(coalesce("final_description"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- onti.profile.team_stage_description
select count(*) from onti."profile" where btrim(coalesce("team_stage_description"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- onti.profile_2019.questions
select count(*) from onti."profile_2019" where btrim(coalesce("questions"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- onti.university.title
select count(*) from onti."university" where btrim(coalesce("title"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- onti.user.consent_file
select count(*) from onti."user" where btrim(coalesce("consent_file"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_event.questionnaire_completed_message
select count(*) from talent."package_event" where btrim(coalesce("questionnaire_completed_message"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.package_event.notification_email_message
select count(*) from talent."package_event" where btrim(coalesce("notification_email_message"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.package_achievement.link
select count(*) from talent."package_achievement" where btrim(coalesce("link"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.package_contactlink.title
select count(*) from talent."package_contactlink" where btrim(coalesce("title"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*';;;
-- talent.package_contactlink.url
select count(*) from talent."package_contactlink" where btrim(coalesce("url"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_contactlink.domain
select count(*) from talent."package_contactlink" where btrim(coalesce("domain"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_education.title
select count(*) from talent."package_education" where btrim(coalesce("title"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_eventfield.options
select count(*) from talent."package_eventfield" where btrim(coalesce("options"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_eventfield.help_text
select count(*) from talent."package_eventfield" where btrim(coalesce("help_text"::text,'')) ~ '\+7.*.*.*.*.*.*.*';;;
-- talent.package_eventlimit.description
select count(*) from talent."package_eventlimit" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_legalentity.legal_address
select count(*) from talent."package_legalentity" where btrim(coalesce("legal_address"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_legalentity.fact_address
select count(*) from talent."package_legalentity" where btrim(coalesce("fact_address"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_organization.description
select count(*) from talent."package_organization" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_organization.short_name
select count(*) from talent."package_organization" where btrim(coalesce("short_name"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_user.status_text
select count(*) from talent."package_user" where btrim(coalesce("status_text"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_adultconfirmfile.comment
select count(*) from talent."package_adultconfirmfile" where btrim(coalesce("comment"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_geodata.region_with_type
select count(*) from talent."package_geodata" where btrim(coalesce("region_with_type"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.package_projectartefact.value_json
select count(*) from talent."package_projectartefact" where btrim(coalesce("value_json"::text,'')) ~ '\+7.*.*.*.*.*.*.*';;;
-- venue.venue.schedule
select count(*) from venue."venue" where btrim(coalesce("schedule"::text,'')) ~ '.*.*.*.*.*@domain\.ru';;;
-- talent.team_public.description
select count(*) from talent."team_public" where btrim(coalesce("description"::text,'')) ~ '.*.*.*.*.*@domain\.ru\ /\ \+7.*.*.*.*.*.*.*'