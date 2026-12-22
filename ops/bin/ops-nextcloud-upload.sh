#!/usr/bin/env bash
# ops-nextcloud-upload.sh — внешняя копия durable/RAG/мелочей/вложений в Nextcloud
# (гермес-выгрузки). Идемпотентный, продолжаемый после обрыва: каждый прогон
# докачивает недостающее (rclone copy, ничего не удаляется в облаке).
#
# Живая копия запускается systemd-таймером ops-nextcloud-upload.timer (05:30 MSK).
# Каноническая копия для репозитория ops — в worktree карточки и переедет в
# ops/bin/ слиянием оркестратора.
set -uo pipefail

RCLONE_CONFIG=/home/hermes/.config/rclone/rclone.conf
export RCLONE_CONFIG
# rclone живёт в ~/.local/bin (нет в минимальном PATH systemd).
RCLONE=/home/hermes/.local/bin/rclone
export PATH="/home/hermes/.local/bin:/home/hermes/bin:$PATH"

# Снять proxy-переменные (и upper, и lower): иначе rclone идёт через exit-node и падает.
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy \
      NO_PROXY no_proxy HERMES_PROXY HERMES_PROXY_HOST HERMES_PROXY_PORT

BASE="nti-cld:ЦРСТКНТИ/07_01_ИИ_материалы_скрипты для разворачивания/гермес-выгрузки"
H=/home/hermes/.hermes
LOG=/home/hermes/workspaces/01-orchestrator/ops/state/nextcloud-upload.log
FILTER=/home/hermes/.hermes/scripts/nc-secret-filter.txt
STAMP="$(date '+%Y-%m-%d %H:%M:%S %Z')"

mkdir -p "$(dirname "$LOG")" /tmp/nc-upload-$$
echo "===== RUN $STAMP =====" >> "$LOG"

ARGS=(copy --transfers 4 --checkers 8 --retries 3 --low-level-retries 5 --fast-list \
      --filter-from "$FILTER")

# Пары локальный_путь|удалённая_подпапка
PAIRS=(
"$H/durable|hermes-durable"
"$H/durable-results|hermes-durable-results"
"$H/skills/_techcontest_shared/knowledge_base|hermes-rag-techcontest"
"$H/skills/_archeo_shared/knowledge_base|hermes-rag-archeo"
"$H/rag-deployments|hermes-rag-deployments"
"$H/kanban/attachments|hermes-kanban-attachments"
"$H/backups|hermes-misc/backups"
"$H/backups-managed|hermes-misc/backups-managed"
"$H/delivery|hermes-misc/delivery"
"$H/reports|hermes-misc/reports"
"$H/logs|hermes-misc/logs"
"$H/artifacts|hermes-misc/artifacts"
"$H/uploads|hermes-misc/uploads"
)

run_one() {
  local src="$1" dst="$2"
  if [ ! -e "$src" ]; then
    echo "SKIP $src (missing)" | tee -a "$LOG"
    return 0
  fi
  echo ">> copy $src -> $BASE/$dst" | tee -a "$LOG"
  "$RCLONE" "${ARGS[@]}" "$src" "$BASE/$dst" >> "$LOG" 2>&1
  local rc=$?
  echo "   rc=$rc" | tee -a "$LOG"
  return $rc
}

fail=0
for pair in "${PAIRS[@]}"; do
  src="${pair%%|*}"; dst="${pair##*|}"
  run_one "$src" "$dst" || fail=1
done

# Микро-DB профилей: verification_evidence.db → hermes-misc/verification-evidence,
# cron/executions.db → hermes-misc/cron-executions. Каждый в отдельную подпапку, имя профиля в файле.
ev=/tmp/nc-upload-$$/evidence ; mkdir -p "$ev"
for f in "$H"/profiles/*/verification_evidence.db; do
  [ -e "$f" ] || continue
  prof=$(basename "$(dirname "$f")")
  cp -p "$f" "$ev/${prof}__verification_evidence.db"
done
ce=/tmp/nc-upload-$$/cron ; mkdir -p "$ce"
for f in "$H"/profiles/*/cron/executions.db; do
  [ -e "$f" ] || continue
  prof=$(basename "$(dirname "$(dirname "$f")")")
  cp -p "$f" "$ce/${prof}__executions.db"
done
run_one "$ev" "hermes-misc/verification-evidence" || fail=1
run_one "$ce" "hermes-misc/cron-executions" || fail=1
rm -rf /tmp/nc-upload-$$

echo "===== DONE $STAMP fail=$fail =====" >> "$LOG"
exit "$fail"
