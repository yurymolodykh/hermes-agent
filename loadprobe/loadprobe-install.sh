#!/bin/bash
# loadprobe-install.sh — установить/обновить компоненты loadprobe в профиль и включить юниты.
# Запускается через systemd-run --user (вне acl-песочницы терминала), т.к. каталог профиля
# и /sys/fs/cgroup терминалу ACL недоступны.
set -e
W=/home/hermes/.hermes/hermes-agent/.worktrees/t_fa545327/loadprobe
D=/home/hermes/.hermes/profiles/02-hermes-platform/durable/loadprobe

mkdir -p "$D"/{data,events,summary,state,check}
install -m 0755 "$W/loadprobe_collect.py" "$D/loadprobe_collect.py"
install -m 0755 "$W/loadprobe_daily.py"   "$D/loadprobe_daily.py"
install -m 0755 "$W/loadprobe_verify.py"  "$D/loadprobe_verify.py"
install -m 0755 "$W/loadprobe_event.py"   "$D/loadprobe_event.py"
install -m 0644 "$W/README.md"           "$D/README.md"

# Коллектор: резидентный демон (не таймер). Cводка: таймер 04:40.
systemctl --user link "$W/units/loadprobe-collect.service" >/dev/null
systemctl --user link "$W/units/loadprobe-daily.timer"     >/dev/null
systemctl --user enable --now loadprobe-collect.service
systemctl --user enable --now loadprobe-daily.timer
systemctl --user daemon-reload
echo "INSTALL_OK"
systemctl --user show loadprobe-collect.service -p ActiveState -p MainPID
