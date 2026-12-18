#!/usr/bin/env bash
# sample.sh — съём атрибуции записи процесса шлюза по файлам.
# Запускать ОТ ИМЕНИ ВЛАДЕЛЬЦА шлюза (hermes) БЕЗ песочницы hermes_acl, либо root:
#   ./sample.sh <PID> <OUTDIR> [duration_s=780] [fd_interval_s=7] [tree_interval_s=30]
# Требует доступа: /proc/<PID>/io, readlink /proc/<PID>/fd/*, ~/.hermes/**, journalctl --user.
# Ничего не меняет в процессе и в настройках — только stat/read.
set -u
PID=${1:?usage: sample.sh PID OUTDIR [duration_s] [fd_interval_s] [tree_interval_s]}
OUT=${2:?OUTDIR required}
DUR=${3:-780}
FDINT=${4:-7}
TREEINT=${5:-30}
mkdir -p "$OUT/fd" "$OUT/tree"
T0=$(date +%s)
END=$((T0+DUR))
{ date -Is; cat /proc/loadavg; echo "PID=$PID"; } > "$OUT/meta_start.txt"
find ~/.hermes -xdev -type f -printf '%p\t%s\t%T@\n' 2>/dev/null > "$OUT/tree/start.tsv"
journalctl --user -u hermes-gateway --disk-usage > "$OUT/journal_disk_usage_start.txt" 2>&1
i=0
LASTTREE=$T0
while [ "$(date +%s)" -lt "$END" ]; do
  ts=$(date +%s.%N)
  echo "$ts $(cat /proc/loadavg)" >> "$OUT/loadavg.log"
  grep -E '^(write_bytes|cancelled_write_bytes)' /proc/$PID/io 2>/dev/null | tr '\n' ' ' | sed "s|^|$ts |" >> "$OUT/io.log"
  {
    for l in /proc/$PID/fd/*; do
      n=${l##*/}
      t=$(readlink "$l" 2>/dev/null) || continue
      case "$t" in
        /*) if [ -f "$t" ]; then
              st=$(stat -c '%s %Y' "$t" 2>/dev/null) && printf '%s\t%s\t%s\t%s\n' "$ts" "$n" "$t" "$st"
            fi ;;
      esac
    done
  } > "$OUT/fd/$i.tsv"
  now=$(date +%s)
  if [ $((now-LASTTREE)) -ge "$TREEINT" ]; then
    find ~/.hermes -xdev -type f -newermt "@$LASTTREE" -printf '%p\t%s\t%T@\n' 2>/dev/null > "$OUT/tree/new_$now.tsv"
    LASTTREE=$now
  fi
  i=$((i+1))
  sleep "$FDINT"
done
T1=$(date +%s)
{ date -Is; cat /proc/loadavg; } > "$OUT/meta_end.txt"
find ~/.hermes -xdev -type f -printf '%p\t%s\t%T@\n' 2>/dev/null > "$OUT/tree/end.tsv"
journalctl --user -u hermes-gateway --disk-usage > "$OUT/journal_disk_usage_end.txt" 2>&1
journalctl --user -u hermes-gateway --since "@$T0" --until "@$T1" 2>/dev/null | wc -c > "$OUT/journal_bytes_interval.txt"
echo "T0=$T0 T1=$T1 samples=$i" > "$OUT/window.txt"
echo "done: $i samples in $OUT"
