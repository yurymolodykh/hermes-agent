#!/usr/bin/env bash
# verify-nextcloud-upload.sh — сверка локальных каталогов и облака Nextcloud (гермес-выгрузки).
# Выдаёт таблицу: папка | файлов локально | байт локально | файлов в облаке | байт в облаке.
# Использование: должен быть доступен rclone (~/.local/bin/rclone).
set -uo pipefail
RCLONE=/home/hermes/.local/bin/rclone
export RCLONE_CONFIG=/home/hermes/.config/rclone/rclone.conf
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy \
      NO_PROXY no_proxy HERMES_PROXY HERMES_PROXY_HOST HERMES_PROXY_PORT
BASE="nti-cld:ЦРСТКНТИ/07_01_ИИ_материалы_скрипты для разворачивания/гермес-выгрузки"
H=/home/hermes/.hermes
P="$1"   # локальный путь
R="$2"   # облачная подпапка (относительно BASE)
loc_bytes=$(du -sb "$P" 2>/dev/null | cut -f1)
loc_files=$(find "$P" -type f 2>/dev/null | wc -l)
red_size=$("$RCLONE" size "$BASE/$R" 2>/dev/null | grep -oP 'Total size: \K[0-9]+')
red_files=$("$RCLONE" lsf -R --files-only "$BASE/$R" 2>/dev/null | wc -l)
printf '%-50s %8d %13d %8d %13d\n' "$R" "${loc_files:-ERR}" "${loc_bytes:-ERR}" "${red_files:-ERR}" "${red_size:-ERR}"
