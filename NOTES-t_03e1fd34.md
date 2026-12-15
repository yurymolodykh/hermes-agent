# t_03e1fd34 — Батчинг флешей состояния в окно ≤30 с — рабочие заметки

Worktree: `/home/hermes/.hermes/hermes-agent/.worktrees/t_03e1fd34` (branch `wt/t_03e1fd34`)
Test venv: `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/testvenv/bin/python`
Bench: `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/flush_bench.py`
Sampler: `/home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/sample_writes.py`

## Замер ДО (bench-реплей 10 tool-round по 3 с, реальный SessionDB, tmp HERMES_HOME)

```
commits total = 42  (4.20 на раунд)
  append_messages_batch <- append_messages_batch   21   50.0%
  update_token_counts   <- _insert_session_row     10   23.8%
  update_token_counts   <- update_token_counts     10   23.8%
  create_session        <- create_session           1    2.4%
write events (1 Hz) = 21 за 30 с
```
Токен-учёт = 47.6 % всех коммитов; половина него — no-op upsert `_insert_session_row`.

## Реализовано (правки в дереве карточки, НЕ закоммичены — git в worktree закрыт ACL)

1. `hermes_state.py`
   - `_TOKEN_WRITER_BATCH_WINDOW_SECONDS = 30.0` (константа класса SessionDB, рядом с `_TOKEN_WRITER_IDLE_SECONDS`)
   - init: `self._token_queue_since = None`, `self._token_flush_requested = False`
2. `hermes_state_usage.py`
   - `queue_token_counts`: ставит `_token_queue_since` при переходе очереди empty→non-empty
   - `_token_accumulation_wait_locked()` + `_claim_token_batch_locked()` — новые хелперы
   - `_token_writer_loop`: держит очередь до конца окна, `continue` после wait (барьер/стоп = сразу claim)
   - `flush_token_counts(timeout>0)`: ставит `_token_flush_requested` + `notify_all()` → окно обрывается
     барьером; `timeout=0` (`flush_for_read`) окно НЕ обрывает
3. `agent/session_persistence.py`
   - `import time`; константа `STATE_FLUSH_WINDOW_SECONDS = 30.0` с обоснованием бюджета потери
   - `_flush_messages_to_session_db(..., *, force=True)` — гейт окна; при deferral возвращает True
   - `_state_flush_window_defers()`
4. `agent/tool_executor.py`
   - `_flush_session_db_after_tool_progress`: `force=False` (единственный deferrable сайт)
   - комментарий у `tool.completed` про ослабленный fence
5. `agent/turn_tool_round.py:152` — явный `force=True` (fence перед side effects)

## Что ЕЩЁ НЕ СДЕЛАНО (следующий шаг по порядку)

1. Прогнать bench ПОСЛЕ и зафиксировать % (цель ≥50 % по write events и по коммитам).
   ```
   cd /home/hermes/.hermes/hermes-agent/.worktrees/t_03e1fd34 && \
     timeout 300 /home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/testvenv/bin/python \
     /home/hermes/.hermes/profiles/03-software-engineer/cache/scratch/flush_bench.py 10 3.0
   ```
   ВАЖНО: cwd обязан быть worktree (ACL выдаёт права по cwd общего дерева), иначе ModuleNotFoundError.
2. Тесты (новые, `tests/hermes_state/`):
   - токен-писатель батчит N дельт в 1 запись внутри окна; барьер `flush_token_counts` обрывает окно;
     `flush_for_read`/`timeout=0` НЕ обрывает; при `window=0` поведение как раньше
   - `_flush_messages_to_session_db(force=False)` внутри окна не пишет и возвращает True;
     по истечении окна пишет; `force=True` пишет всегда; отложенные rows дописывает следующий flush
   - `wal_autocheckpoint=4000` + `synchronous=NORMAL` пере-применяются на reopen (уже есть в
     `tests/hermes_state/test_wal_checkpoint_strategy.py` — расширить)
3. `python -m py_compile` + pytest затронутых файлов.
4. Обновить родительский отчёт `/home/hermes/.hermes/profiles/01-orchestrator/durable/disk-write/w13-state-flush.md`
   (ACL: чтение чужих профилей закрыто — проверять доступ; если закрыто, приложить текст отчёта в handoff).
5. Замер `state_flush_canonical.py` против `state_flush_obs.csv` — файл профиля 02-hermes-platform,
   ACL закрыт. Живой замер требует рестарта шлюза (санкция владельца) → manual_review.

## Обоснование потери ≤30 с (для критерия 2)

Коммиченное не теряется: WAL + `synchronous=NORMAL` не менялись. Окно задерживает только НЕзакоммиченный
хвост. Границы окна: pre-tool fence (`force=True`) пишет до любых side effects инструментов, конец хода /
компрессия / ротация сессии — forced, токен-барьеры (`flush_token_counts`, `close`, atexit) обрывают окно.
Худший случай: падение процесса между записью результата инструмента и следующим forced flush → теряется
хвост хода не длиннее окна. Совпадает с бюджетом, зафиксированным в теле карточки.

## Ограничения среды

- `git` в worktree не работает: ACL закрывает `.git/config` основного репозитория (exit 128).
  WIP припаркован в `refs/hermes-wip/t_03e1fd34`.
- Чтение `/home/hermes/.hermes/profiles/02-hermes-platform/**` и `01-orchestrator/**` — ACL закрыт.
- py-spy на PID шлюза — Permission Denied.

## Финальное состояние (03-software-engineer, 15.12 дозавершение)
- Слои 1+2 реализованы и слиты в main: `4fa4cc0478` (чекпойнт-анкор) + `1d5c35449d`/`36d5ca984d` (окно ≤30 с), merge `0044daec6a` (по отчёту w13). 
- Стендовый замер: 42→14 коммитов (−66.7%), 21→11 write-events (−47.6%); ручных чекпойнтов 80→1 (−98.8%).
- Тесты зелёные: test_state_flush_batching=9, test_wal_checkpoint_strategy=8, test_async_token_accounting=15, test_tool_call_incremental_persistence=24, + identity/flush/persistence — все rc=0.
- Остаток (незакоммичено, вне моего ACL): правка `tests/agent/test_tool_call_incremental_persistence.py` (pin окна 0 + `force` в подписях + «занято») — оркестратору в commit/merge.
- Живой ≥50% замер + живость на проде — 02-hermes-platform (деплой-гэп, t_8cf21327).
- Parent-отчёт w13 уже содержит слои 1+2 и деплой-гэп (обновлён platform-воркером); прямой аппенд от меня в durable-область оркестратора ACL-закрыт.
