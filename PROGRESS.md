<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `2197` (pid 1801963), шаг: `11`, начат: 2026-12-01 22:38:35
- последний завершённый шаг: 2026-12-01 22:44:10 — `terminal`
- продолжение с: `шаг 6 прогона 2197`
- дерево: дерево чистое (незакоммиченных изменений нет)
- обновлено: 2026-12-01 22:44:10 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

## Ход работы t_fdc3b66c

### Сделано
- `_session_acl.py`: второй уровень шва — `transcript_scope()` (свои штампы, машинное плечо снято;
  host owner → None; ACL off → None), `transcript_outside()`, `require_transcript()` (тот же 404
  «Session not found»), `strip_foreign_previews()` (копирует строку, не мутирует — кэш слайсов).
- `sessions.py`: list → strip_foreign_previews; search → `user_id=transcript_scope(...)`;
  id-хиты поиска → snippet/preview по `transcript_outside`; messages → `require_transcript`;
  timeline `_timeline_session_id` → `transcript_outside`; export → `require_transcript`.
  `GET /api/sessions/{id}` остался на `require_row` (карточка остаётся).
- `files.py`: `_fs_owned_session` → `require_transcript` (песочница сессии = тело).
- `profiles.py`: `/api/profiles/sessions`, sidebar `_window`, projects/tree → strip previews.
- Новый тест `tests/hermes_cli/test_shared_profile_transcript_scope.py`.

### Итог (всё выполнено)
1. Три файла критерия: **61 passed**, 1 warning (9 с).
2. Мутация: `transcript_scope` → `return row_scope(scope, profile)` даёт **14 failed / 17 passed**
   (`TestTranscriptScope`, `TestTranscriptOutside`, `TestRequireTranscript`, `TestStripForeignPreviews`,
   `TestSurfacesUseTheTranscriptRule`, `TestHttpSurfaces::test_the_messages_page_refuses_with_the_not_found_body`
   и др.); возврат гейта → **61 passed**.
3. Замер по 13 общим хранилищам: **984 сессии / 4 198 сообщений скрыто**, средняя длина ≈18,5 тыс. знаков;
   человеческих сообщений 57 средней длиной 268,8 → `REPORT.md`.
4. Коммиты в ветку `wt/t_fdc3b66c`: код `65ee635380d8`, замер+`REPORT.md` `da857e732745`,
   шапка отчёта `d89579c79c07`; `git status --porcelain` пусто.

### Побочно исправлено при финальном чтении
- `profiles.py` `get_profiles_sessions` и `projects/tree` отбрасывали результат `strip_foreign_previews`
  (функция возвращает копии) — теперь присваивается обратно.
- `.probe/measure.py` — read-only замер, закоммичен как воспроизводимый артефакт.

### Осталось (вне объёма карточки)
- `manual_review`: живой вход вторым пользователем в браузере.
- Вливание — общей волной `t_b977e2c7`.

```
cd /home/hermes/.hermes/hermes-agent/.worktrees/t_fdc3b66c
env -u INVOCATION_ID /home/hermes/.hermes/hermes-agent/.venv/bin/python -m pytest \
  tests/hermes_cli/test_shared_profile_transcript_scope.py \
  tests/hermes_cli/test_shared_profile_row_scope.py \
  tests/hermes_cli/test_acl_enabled_inheritance.py -q
```
