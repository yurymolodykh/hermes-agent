# t_fdc3b66c — карточка видна, тело прогона — нет

**Ветка `wt/t_fdc3b66c`.** Коммит правки кода — `65ee635380d8`, замер и отчёт — `da857e732745`;
за этой шапкой идут только правки самого `REPORT.md`. `git status --porcelain` — пусто.

## Замер по 13 общим хранилищам (read-only, `mode=ro`)

Источник: `/home/hermes/.hermes/acl/profile-bindings.json`, `persons[].shared == true` → 13 профилей.
Скрипт: `.probe/measure.py`. Машинные источники — `MACHINE_SOURCES` (`cron`, `kanban`).

| профиль | скрытых сессий | скрытых user-сообщений | ср. длина | человеческих сообщений | ср. длина |
|---|---:|---:|---:|---:|---:|
| 02-hermes-platform | 286 | 1446 | 16 775 | 11 | 932 |
| 03-software-engineer | 237 | 961 | 16 376 | 23 | 120 |
| 04-web-researcher | 7 | 39 | 60 550 | 0 | 0 |
| 05-rag-knowledge-engineer | 56 | 181 | 16 957 | 0 | 0 |
| 06-contest-methodologist | 2 | 7 | 75 023 | 0 | 0 |
| 07-document-producer | 4 | 16 | 21 702 | 0 | 0 |
| 08-visual-media-designer | 26 | 60 | 12 854 | 1 | 120 |
| 09-independent-reviewer | 148 | 715 | 25 396 | 0 | 0 |
| 10-skill-librarian | 61 | 257 | 12 356 | 0 | 0 |
| 12-archaeologist | 0 | 0 | — | 0 | 0 |
| 13-uas-expert | 3 | 15 | 9 899 | 22 | 100 |
| 14-space-systems-engineer | 0 | 0 | — | 0 | 0 |
| 15-sre-qa | 154 | 501 | 19 540 | 0 | 0 |
| **итого** | **984** | **4 198** | **≈18 500** | **57** | **268.8** |

Скрывается 984 прогона и 4 198 человеческих промптов средней длиной ≈18,5 тыс. знаков — та же
величина, что в первой карточке (4 185 сообщений по ~18,5 тыс. знаков). Собственных человеческих
сообщений в общих профилях всего 57 средней длиной 268,8 знака: они остаются читаемыми —
правило режет только машинное плечо.

## Что изменено

Шов `hermes_cli/web_routers/_session_acl.py` — два уровня на одной границе:

- `require_row` / `visible_row` (карточка) — как раньше: свои штампы **или** машинная строка.
- `transcript_scope` / `transcript_outside` / `require_transcript` (тело) — только свои штампы,
  машинное плечо снято. `None` (ACL выключен), личный профиль и хостовый владелец общего профиля
  получают ровно прежнее поведение.
- `strip_foreign_previews` — гасит `preview` (первый промпт = тело) у строки, оставляя саму карточку;
  работает на копиях, не мутирует вход.

Поверхности:

| поверхность | файл | правило |
|---|---|---|
| `GET /api/sessions` (list, preview) | `sessions.py` | `strip_foreign_previews` |
| `GET /api/sessions/search` (content hits) | `sessions.py` | `user_id=transcript_scope(...)` |
| lineage-хиты (snippet/preview) | `sessions.py` | `body_readable` → `Session ID: <sid>` без тела |
| `GET /api/sessions/{id}/messages` | `sessions.py` | `require_transcript` |
| `GET .../messages/timeline` и `.../around` | `sessions.py` | `transcript_outside` в `_timeline_session_id` |
| `GET .../export` | `sessions.py` | `require_transcript` |
| файловые маршруты сессии | `files.py` | `require_transcript` в `_fs_owned_session` |
| `/api/profiles/sessions` | `profiles.py` | `strip_foreign_previews` |
| сайдбар `_window` | `profiles.py` | `strip_foreign_previews` |
| `projects/tree` (`previewSessions`, `repos→groups→sessions`) | `profiles.py` | `strip_foreign_previews` |
| `GET /api/sessions/{id}` (карточка) | — | не тронуто: карточка остаётся |

Отказ везде — `404` с тем же телом `Session not found`, что и у несуществующего id: справочником
существующих id ответ не становится.

## Тесты

`tests/hermes_cli/test_shared_profile_transcript_scope.py` (новый, 388 строк): юнит-уровень на шов +
`TestHttpSurfaces` через настоящие роутеры, `TestClient`, реальный shared `state.db`, зарегистрированный
shared-профиль, строки `sessions`/`messages` вставлены прямым INSERT (писатель `append_messages_batch`
тянет цепочку импорта лаунчера).

- три файла критерия: **61 passed**, 1 warning, 8,95 s.
- смежный набор 12 файлов (`session_*`, `profile_*`, `foreign_sessions*`, `web_server_files`,
  `web_server_session_search`, `session_export`, `profiles_sidebar_scope`,
  `session_search_context_batch`): **29 падений, идентичный набор на чистом дереве `/home/hermes/.hermes/hermes-agent`** — падения
  средовые (`hermes_bootstrap._settle_interrupted_update` упирается в `home_io_guard` на пути
  `.git/worktrees/.../hermes-update-pull`), не регрессия этой правки.

Мутация: `transcript_scope` сведён к `return row_scope(scope, profile)` → **14 failed / 17 passed**,
красные: `TestTranscriptScope::test_a_colleague_gets_own_stamps_only`,
`::test_an_empty_scope_reads_no_transcript_at_all`,
`TestTranscriptOutside::test_a_machine_run_whose_card_is_visible_has_no_readable_body`,
`::test_a_cron_run_whose_card_is_visible_has_no_readable_body`,
`TestRequireTranscript::test_a_visible_card_with_a_foreign_body_answers_the_not_found_404`,
`TestStripForeignPreviews::test_the_card_stays_and_only_the_preview_goes`,
`::test_the_row_own_profile_stamp_is_used_when_none_is_passed`,
`TestSurfacesUseTheTranscriptRule::test_the_files_seam_refuses_a_foreign_body`,
`TestHttpSurfaces::test_the_listing_shows_the_card_of_a_foreign_machine_run`,
`::test_the_messages_page_refuses_with_the_not_found_body`,
`::test_the_timeline_refuses`, `::test_the_around_window_refuses`, `::test_the_export_refuses`,
`::test_full_text_search_never_returns_the_body`. Возврат гейта → снова **61 passed**.

## Остаток

- `manual_review`: живая проверка в браузере от лица второго пользователя (агент не имеет второй
  учётной записи) — вне объёма инженерной поставки.
- Вливание в общую ветку — общей волной `t_b977e2c7`, не отдельным рестартом.
