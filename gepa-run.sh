#!/bin/sh
set -eu
umask 077
cd /home/hermes/gepa-stand-t_70a039c8
[ "${1:-}" = "--dry-run" ] || { printf '%s\n' 'Only --dry-run is ready; real pilot adapter not installed.' >&2; exit 2; }
mkdir -p logs
stamp=$(date +%Y%m%dT%H%M%S)-$$
systemd-run --user --scope --quiet -p MemoryMax=512M -p MemorySwapMax=0 -p TasksMax=32 -- /usr/bin/timeout -k 5s 60s /usr/bin/time -v -o "logs/$stamp.time" venv/bin/python gepa-dry.py >"logs/$stamp.out" 2>"logs/$stamp.err"
printf 'log_prefix=%s\n' "$(pwd)/logs/$stamp"
