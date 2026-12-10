#!/usr/bin/env bash
#
# oca-build.sh — обёртка сборки OCA с жёстким ограничением CPU и памяти.
#
# ЖИВЁТ В РЕПОЗИТОРИИ: ops/bin/oca-build.sh — канонический файл под контролем
# версий (дифф, ревью, откат). Оркестратор публикует его в LIVE-дерево
# /home/hermes/workspaces/01-orchestrator/ops/bin/oca-build.sh.
#
# Зачем: прогон юнит-тестов Android-приложения в /home/hermes/build/oca — самая
# тяжёлая операция на хосте (8 vCPU, 16 ГБ). Сборка запускается с привязкой к
# 3 ядрам (taskset) и лимитом памяти MemoryMax через systemd-run --user --scope;
# демоны Gradle/Kotlin останавливаются до и после; расход CPU замеряется по
# cgroup-счётчику usage_usec своего scope с РЕАЛЬНОЙ длительностью интервала.
#
# Почему taskset, а не CPUQuota: у пользовательского менеджера systemd на этом
# хосте контроллер cpu не делегирован (cgroup.controllers = "io memory pids"),
# поэтому CPUQuota=300% принимается без ошибки, но нагрузку НЕ ограничивает —
# проверено 10.12.2026: под scope с CPUQuota=300% сборка шла на ~5 ядрах.
# taskset не требует расширения прав и ограничивает жёстко. MemoryMax действует:
# контроллер memory делегирован.
#
# Подкоманды:
#   test   :app:testStandardDebugUnitTest
#   apk    :app:assembleStandardDebug
#   full   полный `--rerun-tasks`
#   --help справка
#
# Код возврата = код сборки. При пике > 3.3 ядра — предупреждение, не провал.
set -uo pipefail
export LC_NUMERIC=C   # awk должен печатать десятичную точку, а не запятую

BUILD_DIR="${OCA_BUILD_DIR:-/home/hermes/build/oca}"
JAVA_HOME="${OCA_JAVA_HOME:-/home/hermes/opt/jdk-17}"
CPUS="${OCA_CPUS:-0-2}"                    # привязка к 3 ядрам из 8
CPU_WARN_PEAK="${OCA_CPU_WARN_PEAK:-3.3}"  # ядра: выше — предупреждение
MEM_MAX="${OCA_MEM_MAX:-5G}"
POLL_INTERVAL=1                            # с, шаг замера usage_usec
CGROUP_DIR="/sys/fs/cgroup"

usage() {
  cat <<'EOF'
oca-build.sh — обёртка сборки OCA с ограничением CPU≤3 ядер и памяти.

Подкоманды:
  test    :app:testStandardDebugUnitTest
  apk     :app:assembleStandardDebug
  full    полный прогон --rerun-tasks
  --help  эта справка

Ограничения: taskset -c 0-2 (жёстко ≤3 ядер из 8; CPUQuota недоступен — у
пользовательского менеджера systemd не делегирован контроллер cpu) и
MemoryMax=5G через systemd-run --user --scope; демоны Gradle/Kotlin
останавливаются до и после. В BUILD_DIR/build-cpu.log пишется строка:
  scope=<unit> avg=<N> peak=<N> cores limit=3 before=<us> after=<us> cpus=<mask> wall=<s>
(avg/peak — ядра по cgroup usage_usec; peak — по реальной длительности интервала).

Переменные: OCA_CPUS (0-2), OCA_MEM_MAX (5G), OCA_CPU_WARN_PEAK (3.3),
OCA_BUILD_DIR, OCA_JAVA_HOME.

Код возврата = код сборки. При пике > 3.3 ядра — предупреждение, не провал.
EOF
}

log() { echo "[oca-build $(date '+%H:%M:%S')] $*"; }

# Остановка демонов Gradle/Kotlin (0 = чисто).
stop_daemons() {
  log "stop_daemons: ./gradlew --stop"
  ( cd "$BUILD_DIR" && JAVA_HOME="$JAVA_HOME" ./gradlew --stop >/dev/null 2>&1 ) || true
  for _ in 1 2 3 4 5; do
    if ! pgrep -f 'GradleDaemon' >/dev/null && ! pgrep -f 'KotlinCompileDaemon' >/dev/null; then
      log "stop_daemons: демонов не осталось"; return 0
    fi
    sleep 1
  done
  pkill -f 'GradleDaemon' 2>/dev/null || true
  pkill -f 'KotlinCompileDaemon' 2>/dev/null || true
  sleep 2
  if pgrep -f 'GradleDaemon' >/dev/null || pgrep -f 'KotlinCompileDaemon' >/dev/null; then
    log "stop_daemons: ВНИМАНИЕ: остались демоны после pkill"; return 1
  fi
  log "stop_daemons: остаточных демонов нет"
}

# Замер по cgroup scope: usage_usec до/после, среднее и пик в ядрах.
#   $1 = имя unit scope
# Пик считается по реальной длительности интервала (date +%s%N): при просадке
# планировщика шаг замера выходит длиннее 1 с, и деление на 1 с даёт ложный «пик».
measure_cgroup() {
  local unit="$1"
  local cg_path
  cg_path=$(systemctl --user show -p ControlGroup --value "$unit" 2>/dev/null)
  [ -n "$cg_path" ] || cg_path="UNKNOWN"
  local stat_file="$CGROUP_DIR/$cg_path/cpu.stat"
  SCOPE_UNIT="$unit"; SCOPE_CG="$cg_path"
  if [ ! -r "$stat_file" ]; then
    log "measure_cgroup: cpu.stat недоступен: $stat_file (продолжаю без замера)"
    AVG_CORES="n/a"; PEAK_CORES="n/a"; BEFORE_US="n/a"; AFTER_US="n/a"
    while kill -0 "$BUILD_PID" 2>/dev/null; do sleep "$POLL_INTERVAL"; done
    return 0
  fi
  local before after prev cur delta t_prev t_now dt_ns cores peak_cores
  before=$(awk '/^usage_usec/{print $2}' "$stat_file" 2>/dev/null || echo 0)
  prev="$before"; peak_cores=0; t_prev=$(date +%s%N)
  while kill -0 "$BUILD_PID" 2>/dev/null; do
    sleep "$POLL_INTERVAL"
    [ -r "$stat_file" ] || break
    cur=$(awk '/^usage_usec/{print $2}' "$stat_file" 2>/dev/null)
    cur="${cur:-$prev}"
    t_now=$(date +%s%N); dt_ns=$(( t_now - t_prev )); t_prev=$t_now
    delta=$(( cur - prev )); prev="$cur"
    if [ "$delta" -gt 0 ] && [ "$dt_ns" -gt 0 ]; then
      # cores = (delta мкс -> с) / (dt_ns -> с) = delta*1000/dt_ns
      cores=$(awk -v d="$delta" -v t="$dt_ns" 'BEGIN{printf "%.3f", d*1000.0/t}')
      if awk -v a="$cores" -v b="$peak_cores" 'BEGIN{exit !(a>b)}'; then peak_cores="$cores"; fi
    fi
  done
  # После смерти scope файл cgroup уже может быть удалён — берём последнее
  # прочитанное значение, а не 0 (иначе получаем «after=0» и ложную арифметику).
  if [ -r "$stat_file" ]; then
    after=$(awk '/^usage_usec/{print $2}' "$stat_file" 2>/dev/null)
    after="${after:-$prev}"
  else
    after="$prev"
  fi
  BEFORE_US="$before"; AFTER_US="$after"
  PEAK_CORES=$(awk -v p="$peak_cores" 'BEGIN{printf "%.3f", p}')
  AVG_CORES="n/a"   # среднее считается в run_build по фактическому времени сборки
}

run_build() {
  local -a tasks=("$@")
  if [ ! -x "$BUILD_DIR/gradlew" ]; then
    echo "oca-build: нет $BUILD_DIR/gradlew — задайте OCA_BUILD_DIR"; exit 2
  fi
  if [ ! -x "$JAVA_HOME/bin/java" ]; then
    echo "oca-build: нет $JAVA_HOME=$JAVA_HOME — задайте OCA_JAVA_HOME"; exit 2
  fi
  command -v taskset >/dev/null || { echo "oca-build: нет taskset"; exit 2; }

  log "подготовка: остановка демонов перед сборкой"
  stop_daemons

  local unit="oca-build-$$"
  log "запуск: taskset -c $CPUS systemd-run --user --scope -p MemoryMax=${MEM_MAX} -- gradlew --no-daemon --offline --max-workers=2 ${tasks[*]}"
  local start_ns end_ns
  start_ns=$(date +%s%N)

  # Сборка в новом scope; --scope выполняет команду прямо в нём, поэтому замер
  # идёт параллельно, а не после. rc сборки пишется в файл и читается после.
  (
    cd "$BUILD_DIR"
    export JAVA_HOME="$JAVA_HOME" FIREBASE_ENABLED=false
    taskset -c "$CPUS" systemd-run --user --scope \
      --unit="$unit" \
      --property="MemoryMax=${MEM_MAX}" \
      --quiet \
      -- "$BUILD_DIR/gradlew" --no-daemon --offline --max-workers=2 "${tasks[@]}" \
      > /dev/null 2>> "$BUILD_DIR/.oca-build-scope.log"
    echo $?
  ) > "$BUILD_DIR/.oca-build-rc" &
  BUILD_PID=$!

  sleep 2
  measure_cgroup "$unit.scope"
  wait "$BUILD_PID" 2>/dev/null
  end_ns=$(date +%s%N)
  local build_rc elapsed_s
  build_rc=$(head -1 "$BUILD_DIR/.oca-build-rc" 2>/dev/null || echo 1)
  elapsed_s=$(awk -v a="$start_ns" -v b="$end_ns" 'BEGIN{printf "%.1f", (b-a)/1e9}')
  rm -f "$BUILD_DIR/.oca-build-rc" "$BUILD_DIR/.oca-build-scope.log"

  # Среднее по факту: весь CPU scope / полное время сборки.
  if [ "$BEFORE_US" != "n/a" ]; then
    AVG_CORES=$(awk -v d="$(( AFTER_US - BEFORE_US ))" -v s="$elapsed_s" 'BEGIN{ if (s>0 && d>=0) printf "%.3f", (d/1e6)/s; else print "n/a" }')
  fi

  local line="scope=$SCOPE_UNIT avg=$AVG_CORES peak=$PEAK_CORES cores limit=3 before=$BEFORE_US after=$AFTER_US cpus=$CPUS wall=${elapsed_s}s"
  echo "$line" >> "$BUILD_DIR/build-cpu.log"
  log "замер: $line"

  if [ "$PEAK_CORES" != "n/a" ] && awk -v p="$PEAK_CORES" -v w="$CPU_WARN_PEAK" 'BEGIN{exit !(p>w)}'; then
    echo "oca-build: ПРЕДУПРЕЖДЕНИЕ: пик ${PEAK_CORES} ядер > ${CPU_WARN_PEAK} (цель ≤3). Это не провал сборки." >&2
  fi

  log "сборка завершена rc=$build_rc; финальная остановка демонов"
  stop_daemons
  return "$build_rc"
}

main() {
  case "${1:-}" in
    --help|-h|help) usage; exit 0 ;;
    test) CMD=(:app:cleanTestStandardDebugUnitTest :app:testStandardDebugUnitTest) ;;
    apk)  CMD=(:app:assembleStandardDebug) ;;
    full) CMD=(--rerun-tasks) ;;
    *) echo "oca-build: неизвестная подкоманда '${1:-}'"; usage; exit 2 ;;
  esac
  run_build "${CMD[@]}"
}
main "$@"
