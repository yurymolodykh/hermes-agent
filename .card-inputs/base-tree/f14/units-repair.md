# F14. Ремонт: 34 службы в сбое и мгновенный сигнал о сбое узла

Карточка: t_0fb0ecd7 · Исполнитель: @15-sre-qa · Дата: 2026-12-13 (замеры 17:23–17:45 MSK)
Основание: находка №14 аудита (`inventory-host.md`), указание владельца 13.12 «делай ремонт».
Доказательства по каждому юниту: `~/.hermes/hermes-agent/.worktrees/t_0fb0ecd7/f14/` (failed-units.txt, unit-evidence.txt — свойства + журнал каждого юнита).

## Итог одной строкой

Служб в сбое: **было 34 → стало 2** (обе — реальные поломки push в GitHub, причина записана, заведена дочерняя карточка). Задержка сигнала о сбое узла strix: **было до 5 мин → стало ≤ ~50 с** (такт 30 с + проба 2 с, замер); смерть процесса моста halogen теперь сигналит через OnFailure сразу. Шлюз Hermes не перезапускался (PID/время старта/NRestarts идентичны замеру до).

## Замеры до/после

| Метрика | До | После |
|---|---|---|
| Юнитов в состоянии failed (`systemctl --user list-units --state=failed`) | 34 (17:23) | 2 (17:44) |
| Задержка обнаружения сбоя узла strix | до 5 мин (такт `OnCalendar=*:04/5`) + проба | такт 30 с + проба 1.9–2.1 с (замер мёртвого хоста 192.168.1.199) → **≤ ~32 с** при отказе «выключен/недоступен», ≤ ~50 с при зависшем хосте (SSH ConnectTimeout=10) |
| Сигнал о смерти процесса halogen-bridge | отсутствовал (находка M20) | OnFailure=ops-alert@halogen-bridge.service — срабатывает при входе в failed (мгновенно; crash-loop доводит до failed лимит 10/60 с ≈ 30–40 с) |
| hermes-gateway (запрет перезапуска) | MainPID 1273212, ActiveEnter 05:30:15, NRestarts 2 | MainPID 1273212, ActiveEnter 05:30:15, NRestarts 2 — **без изменений** |

Классы: разовые сбои — 26 (+2 транзиентных теста), устаревшие/desktop — 4 (2 теста + 3 desktop с учётом pop), реальные поломки — 3 → из 34 закрыто 32, осталось 2.

## Таблица по всем 34 юнитам

Классы: **A** — разовый сбой транзиентной пробы (нет следующего запуска); **B** — устаревший/побочный юнит; **C** — реальная поломка.

| # | Юнит | Причина сбоя (по журналу/свойствам) | Класс | Что сделано | Итог |
|---|---|---|---|---|---|
| 1 | run-u109585.service | Проба `ops-run.py web-extract-check`, exit 1, 09.12; журнал ротирован | A | reset-failed | удалён из failed |
| 2 | run-u109586.service | то же (web-extract-check), exit 1 | A | reset-failed | удалён |
| 3 | run-u109587.service | то же, exit 1 | A | reset-failed | удалён |
| 4 | run-u109588.service | то же, exit 1 | A | reset-failed | удалён |
| 5 | run-u109590.service | Проба `_probe_rafael.py`, убит (code 2), 09.12 | A | reset-failed | удалён |
| 6 | run-u109591.service | то же | A | reset-failed | удалён |
| 7 | run-u109592.service | то же, exit 1 | A | reset-failed | удалён |
| 8 | run-u109597.service | `ops-web-extract-check.py`, exit 1 | A | reset-failed | удалён |
| 9 | run-u109968.service | `runaway-guard/notify.py --test-getme`, exit 1 (разовый тест уведомления) | A | reset-failed | удалён |
| 10 | run-u109982.service | `curl -m 20 http://127.0.0.1:18080/healthz`, exit 23 (write error — сервис на :18080 не отвечал) | A | reset-failed | удалён |
| 11 | run-u109989.service | `test_d2_stack.py`, exit 1 (разовый тест стека) | A | reset-failed | удалён |
| 12 | run-u127011.service | `ssh strix.local` (BatchMode), exit 7 — strix был недоступен 11.12 20:20 | A | reset-failed | удалён |
| 13 | run-u127103.service | `sudo systemctl cat hermes-gateway`, exit 1 (проба из чужого scope) | A | reset-failed | удалён |
| 14 | run-u127137.service | `find /var/log/journal`, exit 1 | A | reset-failed | удалён |
| 15 | run-u127252.service | `nmcli modify ... powersave`, exit 2 (нет прав/соединения WIFI-935D в user-scope) | A | reset-failed | удалён |
| 16 | run-u127255.service | `sudo -e` (редактор без TTY), состояние error, битый транзиентный файл | B | reset-failed (файл в /run GC-нулся) | удалён |
| 17 | run-u127447.service | `ops-db-compact.py --report`, состояние error, битый транзиентный файл | B | reset-failed | удалён |
| 18 | run-u127561.service | `a8-insert-daily.py`, exit 1 | A | reset-failed | удалён |
| 19 | run-u127592.service | `a7-count503b.sh`, exit 1 | A | reset-failed | удалён |
| 20 | run-u127613.service | `bash -c 'PID=$(systemctl show hermes-gateway…'`, exit 60 | A | reset-failed | удалён |
| 21 | run-u127657.service | `bash -c 'echo === retest :443 ==='` (curl-проба 443), exit 60 (SSL) | A | reset-failed | удалён |
| 22 | run-u128802.service | `sudo ls -la ops/bin/`, exit 1 | A | reset-failed | удалён |
| 23 | run-u128853.service | `sudo grep -rn max_in_progress ~/.hermes/`, exit 1 (grep: нет совпадений) | A | reset-failed | удалён |
| 24 | run-u128936.service | `sudo -e`, состояние error, битый транзиентный файл | B | reset-failed | удалён |
| 25 | run-u128999.service | `sudo cat nightly-restart.jsonl`, exit 1 (файла ещё не было) | A | reset-failed | удалён |
| 26 | run-u136142.service | `grep -h 127.0.0.1:8741 nginx access.log`, exit 2 (файл недоступен) | A | reset-failed | удалён |
| 27 | nightly-restart-run.service | Транзиентный тест 11.12 23:59 (`nightly-restart.py --apply`), exit 1 | B | reset-failed; реальный `hermes-nightly-restart.timer` сегодня 05:31:49 — success, exit 0 | удалён |
| 28 | nightly-restart-test2.service | Транзиентный тест 12.12 00:01 | B | reset-failed | удалён |
| 29 | pop-upgrade-notify.service | Desktop-юнит Pop!_OS (проверка релизов), disabled, сбой 13.12 14:29 (сеть/нет desktop-сессии) | B | reset-failed; disabled — сам не стартует, не трогать | удалён |
| 30 | xdg-desktop-portal-gnome.service | «Failed to open display» — headless-сессия без X/Wayland; dbus-активируется приложениями по требованию | B | reset-failed; может всплыть при новом обращении приложения за порталом — безвредно | удалён |
| 31 | xdg-desktop-portal-gtk.service | то же | B | reset-failed | удалён |
| 32 | nextcloud-sync.service | **Реальная поломка**: директория `nti-cld:secrets-backup` удалена на Nextcloud (последний успех пары 10.12 18:31), rclone bisync падал с 11.12: «Empty current Path2 listing… Bisync critical error» (rc=7) | C | `rclone mkdir` + `bisync --resync` пары (локал — мастер, на remote ничего не было → потерянных данных нет); полный прогон юнита 13.12 17:40: все 4 пары OK, ExecMainStatus=0 | исправлен, таймер :30 ч hourly |
| 33 | ops-job@git-health.service | **Реальная поломка**: exit 2 — ветки без remote-копии на origin (следствие отказа push у git-mirror) | C | Оставлен failed (сигнал живой). Дочерняя карточка на GH013 | failed, причина записана |
| 34 | ops-job@git-mirror.service | **Реальная поломка**: GitHub отклоняет push в origin — GH013 (repository rules блокируют main и wt/* по secret-scan) + non-fast-forward wt-веток | C | Оставлен failed. Дочерняя карточка на GH013 | failed, причина записана |

Почему 33–34 нельзя закрыть здесь: правка требует решения владельца по политике зеркаления (какие wt-ветки пушить, force-with-lease vs удаление remote-копий, что делать с GH013-запретом на main) и может переписать чужие ветки — вне карточки.

## Что изменено в службах (файлы)

1. `~/.config/systemd/user/halogen-bridge.service.d/10-onfailure.conf` (новый): `OnFailure=ops-alert@%n` + `StartLimitIntervalSec=60`/`StartLimitBurst=10` (с Restart=always/RestartSec=3 заводской лимит 5/10 с не давал crash-loop дойти до failed, и OnFailure не взводился). Мост не перезапускался: PID 2415474 и ActiveEnter 14:59:16 совпадают до/после.
2. `~/.config/systemd/user/ops-job@strix-watch.timer.d/10-cadence.conf`: `OnCalendar=*:04/5` → `*-*-* *:*:04/30`, `AccuracySec=30s` → `1s`. Живое подтверждение такта: прогоны 17:42:35 → 17:43:05 (шаг 30 с, result=ok).
3. `daemon-reload` — ни один юнит не перезапущен (шлюз и мост проверены по PID/ActiveEnter).

## Замер задержки сигнала (после)

- Тик таймера: ≤ 30 с (подтверждён журналом `ops/logs/strix-watch.jsonl`).
- Проба мёртвого хоста: 1.9–2.1 с (замер `STRIX_WATCH_HOSTS=192.168.1.199`, rc=3; алерт корректно подавлен cooldown'ом, состояние восстановлено).
- Худший случай «хост завис без ответа» (оба SSH-кандидата по ConnectTimeout=10): 30 + ~20 = ~50 с ≤ 1 мин.
- Ложные тревоги: cooldown 1800 с в скрипте; окно риска при рестарте роутера (~5 с) не изменилось по длительности.
- Смерть процесса моста: OnFailure → `ops-alert@halogen-bridge.service` пишет в `ops/logs/alerts.log` + инбокс утреннего отчёта (доставка в чат — через ops-notify при живом шлюзе).

## Ограничения

- Единицы с неизвестным назначением не отключались (не потребовалось).
- Файлы юнитов не удалялись: все «устаревшие» юниты — транзиентные (жили в /run, удалены reset-failed автоматически).
- Шлюз не перезапускался (подтверждено PID 1273212 / ActiveEnter 05:30:15 / NRestarts 2 до и после).
