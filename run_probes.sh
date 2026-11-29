#!/usr/bin/env bash
# Пробы приёмки: пользовательский текст на 5 сценариях + транспортная классификация.
set -u
ROOT=/home/hermes/.hermes/kanban/workspaces/t_dff7f226
LOGDIR="$ROOT/logs"
mkdir -p "$LOGDIR"
export HERMES_PYTHON=/home/hermes/.hermes/hermes-agent/.venv/bin/python3
cd "$ROOT/apps/desktop" || exit 1
for p in 502 detail user transport; do
  OUT="$LOGDIR/probe-$p.jsonl"
  REVIEWER_PROBE_OUT="$OUT" node_modules/.bin/vitest run --maxWorkers=2 --no-file-parallelism \
    "src/lib/zz-reviewer-$p-probe.test.ts" > "$LOGDIR/probe-$p.log" 2>&1
  echo "== probe $p exit=$?"
  grep -E "^ (Test Files|      Tests)" "$LOGDIR/probe-$p.log" | tail -2
  cat "$OUT" 2>/dev/null
  echo
done
