#!/usr/bin/env bash
#
# oca-build.sh — обёртка сборки OCA с аппаратным ограничением CPU/памяти.
#
# ЖИВЁТ В РЕПОЗИТОРИИ: ops/bin/oca-build.sh — канонический файл под контролем
# версий (дифф, ревью, откат). Оркестратор публикует его в LIVE-дерево
# /home/hermes/workspaces/01-orchestrator/ops/bin/oca-build.sh (тонкая обёртка,
# как у deploy-wave2.py).
#
# Зачем: прогон юнит-тестов Android-приложения в /home/hermes/build/oca — самая
# тяжёлая операция на хосте (8 vCPU, 16 ГБ). Сборка выполняется в
# systemd-run --user --scope c CPUQuota=300% (≤3 ядра) и MemoryMax=5G; демоны
# Gradle/Kotlin останавливаются до и после; расход CPU замеряется строго по
# cgroup-счётчику usage_usec своего scope (путь из
# `systemctl --user show -p ControlGroup` того scope, в котором идёт сборка).
#
# Подкоманды:
#   test   :app:testStandardDebugUnitTest
#   apk    :app:assembleStandardDebug
#   full   полный `--rerun-tasks`
#   --help справка
#
# Код возврата = код сборки. При пике > 3.3 ядра — предупреждение, не провал.
set -uo pipefail

BUILD_DIR="${OCA_BUILD_DIR:-/home/hermes/build/oca}"
JAVA_HOME="${OCA_JAVA_HOME:-/home/hermes/opt/jdk-17}"
CPU_QUOTA="${OCA_CPU_QUOTA:-300}"          # %  => не более 3 ядер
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

Ограничения: CPUQuota≤300% и MemoryMax=5G через systemd-run --user --scope;
демоны Gradle/Kotlin останавливаются до и после. В BUILD_DIR/build-cpu.log
пишется строка:
  scope=<unit> avg=<N> peak=<N> cores limit=3
(avg/peak — ядра по cgroup usage_usec за интервал 1 с).

Код возврата = код сборки. При пике > 3.3 ядра — предупреждение, не провал.
EOF
}

log() { echo "[oca-build $(date '+%H:%M:%S')] $*"; }

# Возврат кода остановленных демонов (0 = чисто).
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

# Динамика usage_usec по cgroup scope за время жизни сборки (запускается фоном,
# когда сборка уже идёт; работает, пока жив процесс под scope).
#   $1 = имя unit scope (oca-build-<pid>.scope)
# Пишет: SCOPE_CG, BEFORE_US, AFTER_US, AVG_CORES, PEAK_CORES, WARNED_PEAK
measure_cgroup() {
  local unit="$1"
  local cg_path
  cg_path=$(systemctl --user show -p ControlGroup --value "$unit" 2>/dev/null)
  [ -n "$cg_path" ] || cg_path="UNKNOWN"
  local stat_file="$CGROUP_DIR/$cg_path/cpu.stat"
  if [ ! -r "$stat_file" ]; then
    # cpu.stat может быть недоступен (напр. в AC-ограниченном воркере). Не падать:
    # сборка валидна и без замера; поле помечаем unavailable.
    log "measure_cgroup: cpu.stat недоступен: $stat_file (продолжаю без замера)"
    AVG_CORES="n/a"; PEAK_CORES="n/a"; BEFORE_US="n/a"; AFTER_US="n/a"
    SCOPE_UNIT="$unit"; SCOPE_CG="$cg_path"
    # Ждём завершения сборки, чтобы wrapper всё равно корректно вернул её код.
    while kill -0 "$BUILD_PID" 2>/dev/null; do sleep "$POLL_INTERVAL"; done
    return 0
  fi
  local before after
  before=$(awk '/^usage_usec/{print $2}' "$stat_file" 2>/dev/null || echo 0)
  local prev=$before cur delta peak_mus=0 ticks=0
  while kill -0 "$BUILD_PID" 2>/dev/null; do
    sleep "$POLL_INTERVAL"
    cur=$(awk '/^usage_usec/{print $2}' "$stat_file" 2>/dev/null)
    cur="${cur:-$prev}"
    delta=$((cur - prev))
    if [ "$delta" -gt "$peak_mus" ]; then peak_mus=$delta; fi
    prev=$cur
    ticks=$((ticks + 1))
  done
  after=$(awk '/^usage_usec/{print $2}' "$stat_file" 2>/dev/null || echo 0)
  after="${after:-$prev}"
  local total_mus=$((after - before))
  [ "$total_mus" -lt 0 ] && total_mus=0
  [ "$ticks" -lt 1 ] && ticks=1
  # avg ядра = total us CPU / (ticks секунд) = (total_mus/1e6) / ticks
  AVG_CORES=$(awk -v t="$total_mus" -v w="$ticks" 'BEGIN{printf "%.3f", (t/1e6)/w}')
  PEAK_CORES=$(awk -v p="$peak_mus" 'BEGIN{printf "%.3f", p/1e6}')
  BEFORE_US="$before"; AFTER_US="$after"; SCOPE_UNIT="$unit"; SCOPE_CG="$cg_path"
}

run_build() {
  local cmd="$1"
  if [ ! -x "$BUILD_DIR/gradlew" ]; then
    echo "oca-build: нет $BUILD_DIR/gradlew — задайте OCA_BUILD_DIR"; exit 2
  fi
  if [ ! -x "$JAVA_HOME/bin/java" ]; then
    echo "oca-build: нет $JAVA_HOME=$JAVA_HOME — задайте OCA_JAVA_HOME"; exit 2
  fi

  log "подготовка: остановка демонов перед сборкой"
  stop_daemons

  local unit="oca-build-$$"
  log "запуск: systemd-run --user --scope -p CPUQuota=${CPU_QUOTA}% -p MemoryMax=${MEM_MAX} -- $BUILD_DIR/gradlew --no-daemon --offline --max-workers=2 $cmd"

  # Сборка в новом scope; --scope выполняет команду прямо в нём и не возвращает
  # управления до завершения, поэтому замер идёт фоновым подобьпроцессом.
  (
    cd "$BUILD_DIR"
    export JAVA_HOME="$JAVA_HOME" FIREBASE_ENABLED=false
    systemd-run --user --scope \
      --unit="$unit" \
      --property="CPUQuota=${CPU_QUOTA}%" \
      --property="MemoryMax=${MEM_MAX}" \
      --quiet \
      -- "$BUILD_DIR/gradlew" --no-daemon --offline --max-workers=2 "$cmd" \
      > /dev/null 2>> "$BUILD_DIR/.oca-build-scope.log" &
    local cpid=$!
    echo "$cpid" > "$BUILD_DIR/.oca-build-cpid"
    wait "$cpid"
    echo $? 
  ) > "$BUILD_DIR/.oca-build-rc" &
  BUILD_PID=$!

  # Дать scope некоторое время на транзиент, затем замер по его cgroup.
  # Найдём настоящий unit scope: транзиент может получить имя oca-build-<pid>.scope,
  # но если такой unit уже существует — systemd добавит .scope с суффиксом.
  sleep 2
  measure_cgroup "$unit.scope"
  wait "$BUILD_PID" 2>/dev/null
  local build_rc
  build_rc=$(cat "$BUILD_DIR/.oca-build-rc" 2>/dev/null | head -1 || echo 1)
  rm -f "$BUILD_DIR/.oca-build-rc" "$BUILD_DIR/.oca-build-cpid" "$BUILD_DIR/.oca-build-scope.log"

  local line="scope=$SCOPE_UNIT avg=$AVG_CORES peak=$PEAK_CORES cores limit=3 before=$BEFORE_US after=$AFTER_US"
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
    test) CMD=":app:testStandardDebugUnitTest" ;;
    apk)  CMD=":app:assembleStandardDebug" ;;
    full) CMD="--rerun-tasks" ;;
    *) echo "oca-build: неизвестная подкоманда '${1:-}'"; usage; exit 2 ;;
  esac
  run_build "$CMD"
}
main "$@"
