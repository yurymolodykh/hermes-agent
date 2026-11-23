# VERDICT-1 — Единственный писатель

**Статус: ПОДТВЕРЖДЕНО.**

## Что проверено
Все места, проходящие через оффлоад-шов, собраны AST-разбором (не grep по тексту) по 7 роутерам:

| файл | мест `off_loop` |
|---|---|
| files.py | 6 |
| ops.py | 7 |
| local_models.py | 3 |
| profiles.py | 2 (+2 `_read_off_loop` через `run_in_threadpool`) |
| status.py | 1 |
| dashboard_ui.py | 1 |
| chat_ws.py | 1 |

Транзитивное замыкание всех переданных callable (12 функций: `_fs_write_text_blocking`,
`_media_stat`, `_fs_git_root_start`, `_fs_find_git_root`, `_variant_files_on_disk`,
`_model_id_for`, `_unlink_all`, `_sideload_link`, `_resolve_backup_targets`,
`_open_terminal_for_profile`, `_profile_setup_command`, `_linux_terminal_commands`)
прогнано регуляркой по
`state.db|shared-state|shared_state|session_db|get_state_db|SessionDB|sqlite3|.execute(|.executemany(|.commit(|INSERT|UPDATE|DELETE` — **0 попаданий.**

Остальные вызовы — методы `pathlib`/`os.path`/`zipfile`/`shutil` (`mkdir`, `unlink`, `is_file`,
`os.path.isfile`, `zipfile.is_zipfile`, `Path.exists`), т.е. файловые операции, не БД.

Дополнительно проверены транзитивные зависимости:
- `bootstrap.models_dir()` / `assets_dir()` (`hermes_cli/local_runtime/bootstrap.py:57,65`) —
  `get_default_hermes_root() / "models"`, чистая арифметика путей.
- `catalog.find_entry_for_model()` (`local_runtime/catalog.py:407`) — линейный проход по
  `CATALOG` (список в памяти).
- `grep -rn "sqlite3|state.db|session_db" hermes_cli/local_runtime/` — пусто.

## Вывод
Ни один оффлоаднутый путь не пишет и не читает `state.db`/`shared-state.db` из рабочего потока.
Потоки пула касаются только файловой системы профиля/моделей и `subprocess`. Владелец БД
не задействован, гонки за БД через пул невозможны by construction.

## Ограничение проверки
Проверка статическая (AST + grep по замыканию), не динамическая трассировка sqlite-соединений.
Файловые записи в потоках — намеренные (это и есть предмет выноса) и защищены уникальным
staging-именем `secrets.token_hex(6)` (`files.py:1163-1172`), покрытым
`test_fs_write_text_offload.py`.

## Команда воспроизведения
См. `probe-single-writer.py` в каталоге карточки.
