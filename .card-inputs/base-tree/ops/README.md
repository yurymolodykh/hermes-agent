# ops — операционные инструменты платформы

Каталог операционных инструментов оркестратора. Канонические файлы живут в
репозитории (`ops/…`), а live-копии/тонкие обёртки в
`/home/hermes/workspaces/01-orchestrator/ops/…` публикует оркестратор (как
`deploy-wave2.py`).

## Сборка OCA (`ops/bin/oca-build.sh`)

Прогон юнит-тестов/сборки Android-приложения в `/home/hermes/build/oca` — самая
тяжёлая операция на хосте (8 vCPU, 16 ГБ). Запускать ТОЛЬКО через обёртку
`oca-build.sh` (или её live-копию `01-orchestrator/ops/bin/oca-build.sh`), которая
ограничивает CPU≤3 ядра (CPUQuota=300%) и память (MemoryMax=5G) через
`systemd-run --user --scope`, останавливает демоны Gradle/Kotlin до и после, и
замеряет пиковое/среднее потребление CPU по cgroup `usage_usec` своего scope
(путь из `systemctl --user show -p ControlGroup`), записывая в `build-cpu.log`
строку `scope=<unit> avg=<n> peak=<n> cores limit=3`.

### Правило запуска (обязательное)

- **Не более одной сборки в `/home/hermes/build/oca` одновременно.**
- **Не запускать сборку OCA одновременно** с разбором корпусов и локальными
  моделями (4–8 ГБ): иначе снова swap и OOM (16 ГБ на хосте).
- Строго по одному прогону; тяжелые локальные процессы (RAG-разбор, локальные
  LLM) на время сборки не держать.

При пике > 3.3 ядра (перепад `usage_usec` своего scope за 1 с превышает 3.3 ядра)
обёртка печатает предупреждение, но это не провал сборки; код возврата — код
сборки.

---

## Сборка OCA: не более 3 ядер и одна за раз

Единственный вход для сборки приложения в `/home/hermes/build/oca` —
`ops/bin/oca-build.sh` (канонический файл под контролем версий, публикуется в
этот каталог). Прямой `./gradlew` на хосте не запускать: без обёртки сборка
берёт 5–7,8 из 8 ядер и 3,4 ГБ RSS демонами, и хост уходит в swap.

    ops/bin/oca-build.sh test     # cleanTest + testStandardDebugUnitTest
    ops/bin/oca-build.sh apk      # assembleStandardDebug
    ops/bin/oca-build.sh full     # --rerun-tasks

Что делает обёртка: останавливает демоны Gradle/Kotlin до и после; запускает
сборку под `taskset -c 0-2` (жёстко ≤3 ядер) и `systemd-run --user --scope
-p MemoryMax=5G`; пишет замер в `build-cpu.log` строкой
`scope=… avg=… peak=… cores limit=3 …` (`avg`/`peak` — ядра по cgroup
`usage_usec`, пик — по реальной длительности интервала); предупреждает, если
пик > 3,3 ядра.

Почему `taskset`, а не `CPUQuota`: у пользовательского менеджера systemd на этом
хосте контроллер `cpu` не делегирован (`cgroup.controllers` = `io memory pids`),
поэтому `CPUQuota=300%` принимается без ошибки, но нагрузку не ограничивает —
проверено 10.12.2026: под scope с `CPUQuota=300%` сборка шла на ~5 ядрах.
`MemoryMax` действует: контроллер `memory` делегирован.

Замеры после ввода обёртки (10.12.2026, хост 8 vCPU):

| прогон | rc | avg, ядер | peak, ядер | wall |
|---|---|---|---|---|
| test (cleanTest+test) | 0 | 2,012 | 2,900 | 63,7 с |
| test (повтор) | 0 | 2,043 | 2,954 | 65,7 с |
| apk (assembleStandardDebug) | 0 | 2,176 | 2,983 | 65,8 с |

До обёртки тот же прогон давал нагрузку 5–7,8 ядра (`load average` 8,6–9,0).
Результат тестов в обоих прогонах: 256 тестов в 39 XML, 0 падений; APK
`openclaw-2.4.9.1-67-g370b4f1-debug.apk`, sha256
`44892b1388f909c9b6ffc2d56b326a96088c5c8b6143d508c97e0b4943da634a`.

Правило эксплуатации: сборка OCA не идёт одновременно с разбором корпусов,
локальными нейромоделями и прочими процессами на 4–8 ГБ; при необходимости
сначала дождаться её завершения (обёртка держит демоны только на время прогона и
гасит их после).


---

## pm-repair-guard — авто-ремонт среды зависимостей

<a id="pm-repair-guard-авто-ремонт-среды-зависимостей"></a>

15.12.2026 08:09–09:58 `hermes-gateway.service` падал 976 раз со строкой
`hermes: no dependency environment is committed for this install; run `hermes pm repair`` —
единственное лечение (`hermes pm repair`) никто не запускал, systemd бесконечно повторял
обречённый старт. Guard закрывает разрыв, не открывая худшего: чинит ровно по этой одной
детерминированной строке и никогда не уходит в repair-loop.

`ops/bin/pm-repair-guard.py` — standalone, только stdlib (не импортирует hermes: чинит ту
среду, которую импортирующий hermes требовал бы). Один тик на запуск; периодичность задаёт
`ops/units/pm-repair-guard.timer` (каждые 2 мин, user-timer).

Контракт тика:

1. **Детект** точной подстроки `no dependency environment is committed for this install`
   только в свежих логах: журнал `journalctl --user -u hermes-gateway.service` по курсору
   + опциональные `--log-file` по байтовому офсету. Любая другая ошибка — не его бизнес.
2. **Гейты**: активный плановый дренаж (`.cron-maintenance-window.json`, свежий
   `.gateway-planned-stop.json`) → пропуск; cooldown 600 с; бюджет 3 ремонта / 3600 с →
   exit 4 и тишина до человека; single-flight flock.
3. **Ремонт** `hermes pm repair`, затем best-effort `systemctl --user reset-failed`/restart
   юнита (снять start-limit), затем **реальный health-check**: unix-socket `identify`
   (`$HERMES_HOME/gateway.sock`) ИЛИ HTTP `/health` (8642) с поллингом — коду выхода guard
   не верит.
4. **Запись**: причина (найденная строка), вердикты гейтов, rc и health — в
   `~/.hermes/pm-repair-guard.state.json` и аудит `~/.hermes/logs/pm-repair-guard.jsonl`.
   Пропуск (дренаж/cooldown/лок) строку ошибки не потребляет — после дренажа она всё ещё
   видна следующему тику.

Коды выхода: 0 — делать нечего / гейт сработал / ремонт+здоров; 3 — ремонт был, health не
подтверждён; 4 — бюджет исчерпан, нужен человек; 1 — ошибка самого guard.

Сухой прогон (ничего не исполняет, курсоры не двигает):

    /usr/bin/python3 ops/bin/pm-repair-guard.py --dry-run --json

Установка на хост (user unit, по образцу message-archive-maintenance):

    cp ops/units/pm-repair-guard.{service,timer} ~/.config/systemd/user/
    systemctl --user daemon-reload && systemctl --user enable --now pm-repair-guard.timer

Тесты: `scripts/run_tests.sh tests/ops/test_pm_repair_guard.py` (синтетические логи,
инъекции времени/подпроцессов/проб; покрывают «нет ошибки — нет ремонта», «ровно один
ремонт за окно», «бюджет останавливает loop», дренаж, dry-run, health-check).
