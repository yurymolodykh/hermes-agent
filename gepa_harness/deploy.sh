#!/usr/bin/env bash
# Развёртывание каркаса на Strix и запуск пилота.
# Использование: deploy.sh <ssh-host>   (например strix, strix-ip, strix-wan)
# Не трогает библиотеку навыков, инференс и шлюз.
set -uo pipefail
H="$1"
SRC="/home/hermes/.hermes/hermes-agent/.worktrees/t_b867f340/gepa_harness/"
DST="hermes@$H:/home/hermes/gepa-library-harness/"
rsync -az --delete "${SRC}" "$DST"
echo "[deploy] rsync rc=$? -> $DST"
