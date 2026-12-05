#!/bin/bash
# loadprobe-deploy.sh — установить runtime-каталог и unit-файлы, включить таймеры.
# Запускается через systemd-run --user (вне acl-песочницы терминала), поэтому
# может создавать каталог профиля и читать /sys/fs/cgroup.
set -euo pipefail
SRC=/home/hermes/.hermes/hermes-agent/.worktrees/t_fa545327/loadprobe
LP=/home/hermes/.hermes/profiles/02-hermes-platform/durable/loadprobe

echo "[deploy] mkdir runtime"
mkdir -p "$LP"/{data,events,summary,state,check}

echo "[deploy] copy scripts"
install -m 0755 "$SRC/loadprobe_collect.py" "$LP/loadprobe_collect.py"
install -m 0755 "$SRC/loadprobe_daily.py"   "$LP/loadprobe_daily.py"
install -m 0755 "$SRC/loadprobe_verify.py"  "$LP/loadprobe_verify.py"
install -m 0755 "$SRC/loadprobe_event.py"   "$LP/loadprobe_event.py"
install -m 0644 "$SRC/README.md"            "$LP/README.md"

echo "[deploy] link units"
systemctl --user link "$SRC/units/loadprobe-collect.service" >/dev/null
systemctl --user link "$SRC/units/loadprobe-collect.timer"   >/dev/null
systemctl --user link "$SRC/units/loadprobe-daily.service"   >/dev/null
systemctl --user link "$SRC/units/loadprobe-daily.timer"     >/dev/null

echo "[deploy] daemon-reload"
systemctl --user daemon-reload

echo "DEPLOY_OK $LP"
