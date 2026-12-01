<!-- hermes:auto-progress:begin -->
## Авто-след прогона (пишется процессом воркера, без участия модели)

- прогон: `2223` (pid 2268864), шаг: `151`, начат: 2026-12-02 02:55:59
- последний завершённый шаг: 2026-12-02 02:55:59 — `(ещё не было вызовов инструментов)`
- продолжение с: `шаг 151 прогона 2217`
- дерево: дерево чистое (незакоммиченных изменений нет)
- обновлено: 2026-12-02 02:55:59 (каждые 600 с или 5 шагов)
<!-- hermes:auto-progress:end -->

## t_5457afb8 — предохранитель читает текст сдачи (эта карточка)

Полный отчёт: `REPORT-t_5457afb8.md` (раздел «Круг 2» — текущий).

### Состояние: круг 2 готов, ждёт повторного ревью
Круг 1 принят по критериям 1–6, вердикт вернул один дефект ложного отказа — исправлен.

- `hermes_cli/kanban_db_code_guards.py`: `reported_prose_commits()` + разбор текста сдачи
  в `verify_reported_commits(result=, summary=)`, только для код-профилей.
  **Круг 2:** `_object_exists()` = `git cat-file -e <sha>` без `^{commit}` — tree/blob/tag
  считаются существующими (ложный отказ на «merge-коммит X, дерево Y» устранён);
  строгий «достижимый коммит» остался у `metadata`; маркер `хед` → `\bхед\b`.
- `hermes_cli/kanban_db.py`: `_gate_reported_commit` и вызов в `complete_task` пробрасывают
  `result`/`summary` (круг 1).
- `tests/hermes_cli/test_kanban_code_card_guards.py`: 10 → **18 passed**
  (+tree/merge, +blob, +«в хедере», +3 круга 1: фантом, контекст, короткий, не-код, парсер).
- Критерий 4 (`scratch_acceptance_prose_board_copy.py`): `CRIT4a: True` (t_f73bae50 →
  ReportedCommitError, running, событие), `CRIT4b: True` (t_e7b45598 → done).
  Добавочно `scratch_acceptance_prose_objects.py`: `CRIT4c: True` (merge-коммит+дерево),
  `CRIT4d: True` (blob).
- Мутации: «проза выключена» 2 failed / 16 passed (`test_prose_claim_of_missing_commit_is_refused`,
  `test_prose_parser_takes_only_marked_full_hashes`) + доска `CRIT4a: False`;
  «только коммит» 2 failed / 16 passed (`test_prose_tree_beside_the_merge_commit_closes_the_card`,
  `test_prose_blob_sha_is_not_a_lost_claim`), тест фантома зелёный.
- Ложные отказы: 586 карточек код-профилей, 9 с заявкой в тексте, **0** отказов.
- Соседние наборы (empty_completion/live_claim/pr_acceptance/review_lifecycle): 38 passed.

### Осталось вне объёма
- Вливание в живое дерево — волной оркестратора (карточкой запрещено).
- `manual_review`: живая проверка после волны.

```
cd /home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard
env -u INVOCATION_ID /home/hermes/.hermes/hermes-agent/.venv/bin/python -m pytest \
  tests/hermes_cli/test_kanban_code_card_guards.py -q
env -u INVOCATION_ID /home/hermes/.hermes/hermes-agent/.venv/bin/python scratch_acceptance_prose_board_copy.py
env -u INVOCATION_ID /home/hermes/.hermes/hermes-agent/.venv/bin/python scratch_acceptance_prose_objects.py
env -u INVOCATION_ID /home/hermes/.hermes/hermes-agent/.venv/bin/python scratch_sweep_prose_false_refusals.py
```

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
