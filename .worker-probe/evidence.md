# Доказательства: кандидат -P-запуска управляемого воркера (t_6fef1a07)

Прогон: 5899, 2026-12-18, профиль 03-software-engineer, изолированный scratch.
Кандидат: gateway/session_managed_worker.py, SHA-256 2c30e7029917e3f368cd31579eb0713f2cb90a5ac7285568285c799e110c5a08
Python: 3.14.9, install 5df5ee3435487653, env 01756424aba3495785a58ef930f2c2dd.
Спawn-строка (точная, gateway/session_managed_worker.py:669):
  [sys.executable, '-P', '-c', _WORKER_ENTRY, str(cwd)]  cwd = родительское дерево
  _WORKER_ENTRY (строки 36-45): sys.path.insert(0, sys.argv.pop(1)) + try/except, при
  ошибке импорта печатает {"type":"error","reason":"managed_worker_import_failed"}.

## Случай A — нормальный импорт, -P, независимая папка (подключение воркера)
argv: [<python 5df5.../venv/bin/python3>, '-P', '-c', <ENTRY>, <worktree>]
first-frame: {"type":"hello","pid":308953,"birth":2302401.21,"ancestors":[...]}
rc: 1 (воркер дошёл до main(), stdin=EOF → анонимизированный managed_worker_failed)
Вывод: воркер стартует и представляет себя (hello) из изолированной папки под -P.

## Случай B — инжектированный отказ импорта -> структурированная анонимизированная причина
first-frame: {"type":"error","reason":"managed_worker_import_failed"}
rc: 1, stderr пуст.
Вывод: вместо «тихого» EOF родитель (session_managed_worker.py:758-760) получает
детерминированный разбор:  if hello == {'type':'error','reason':'managed_worker_import_failed'}:
    raise RuntimeStoreError('managed_worker_import_failed')
Обезличенная причина заменяет одиночный EOF.

## Граница ACL (замерено, не домысел)
Запись в /home/hermes/.hermes/installs/*/.install.lock -> PermissionError [Errno 13],
несмотря на владельца fs hermes(1001):hermes(1002) (0600), uid процесса 1001.
Политика hermes_acl разрешает письмо только: /dev /tmp /var/tmp /run/user,
свой worktree, свой scratch, .git/{worktrees,objects,refs,logs} этой карточки.
Общий .git/config также недоступен по ACL. => полноценный родитель (acquire install
lock) и коммит кандидата в общую ветку в этой песочнице невозможны; боард-раунд
родителя и завершение контрольной карточки остаются за пределом профиля 03.
