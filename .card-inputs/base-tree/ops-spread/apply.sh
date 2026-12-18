#!/usr/bin/env bash
# t_4faee894 — применение нового ночного расписания (01:00–06:00).
# ИСПОЛНЯТЬ из профиля/сессии с доступом к ~/.config/systemd/user и ops-репозиторию
# (у карточки t_4faee894 ACL этих путей не имеет — см. README.md, раздел «Стена»).
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)/units"
UDDIR="$HOME/.config/systemd/user"
OPS="${OPS_DIR:-/home/hermes/workspaces/01-orchestrator/ops}"
BK="$OPS/backups/night-spread-20261211"

UNITS=(
  ops-job@disk-wear-nightly ops-job@secretsnap ops-job@backup ops-job@acl-bindings
  ops-job@backup-verify runaway-guard-daily ops-job@db-slim-vacuum ops-job@search-probe
  ops-job@dbsnap ops-job@worktree-gc hermes-state-db-maintenance ops-job@logrotate
  ops-job@snapshot-incr ops-job@disk hermes-checkpoints-prune ops-job@git-prune
  ops-job@backup-prune ops-job@kanban-prune ops-job@db ops-job@db-slim
)

# 1. Бэкап исходников (юниты, их drop-in'ы, шаблон) — только после успеха копирования.
mkdir -p "$BK/units"
cp -a "$UDDIR/ops-job@.timer" "$BK/units/" 2>/dev/null || true
for u in "${UNITS[@]}"; do
  [ -f "$UDDIR/$u.timer" ] && cp -a "$UDDIR/$u.timer" "$BK/units/" || true
  [ -d "$UDDIR/$u.timer.d" ] && cp -a "$UDDIR/$u.timer.d" "$BK/units/" || true
done
echo "backup ok: $BK"

# 2. Установка drop-in'ов (zzz-* сортируется после существующих night/interval/schedule/10-interval/zz-calendar).
for u in "${UNITS[@]}"; do
  install -d "$UDDIR/$u.timer.d"
  cp -a "$SRC/$u.timer.d/zzz-night-spread.conf" "$UDDIR/$u.timer.d/"
done
echo "drop-ins installed: ${#UNITS[@]}"

# 3. Перезагрузка и рестарт таймеров (без рестарта таймера новое расписание не применяется).
systemctl --user daemon-reload
for u in "${UNITS[@]}"; do systemctl --user restart "$u.timer"; done

# 4. Проверка приёмки.
echo "=== list-timers (окно 01-06) ==="
systemctl --user list-timers --all --no-pager | awk '$0 ~ /0[1-6]:/ || /UNIT/'
echo "=== failed ==="
systemctl --user --failed --no-pager
echo "=== systemd-analyze calendar (пример) ==="
systemd-analyze calendar '*-*-* 01:25:00 Europe/Moscow' | head -3

# 5. ОБЯЗАТЕЛЬНО после этого: синхронизировать эталон ops-слоя —
#    a) продублировать drop-in'ы в units/ ops-репозитория ($OPS/units/...) и закоммитить;
#    b) обновить schedule_contains в $OPS/ops-timers.yaml для изменённых заданий
#       (иначе ops-deadman даст расхождение с systemctl cat);
#    c) /usr/bin/python3 $OPS/bin/ops-timers-health.py && /usr/bin/python3 $OPS/bin/ops-deadman.py --report
