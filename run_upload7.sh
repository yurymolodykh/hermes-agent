#!/usr/bin/env bash
# upload/attach набор: 7 файлов, 149 тестов; параллелизм ограничен (иначе 13 процессов).
set -u
ROOT=/home/hermes/.hermes/kanban/workspaces/t_dff7f226
LOG="$ROOT/logs/upload7.log"
mkdir -p "$ROOT/logs"
export HERMES_PYTHON=/home/hermes/.hermes/hermes-agent/.venv/bin/python3
cd "$ROOT/apps/desktop" || exit 1
node_modules/.bin/vitest run --maxWorkers=2 --no-file-parallelism \
  src/app/chat/hooks/use-composer-actions.drop-warnings.test.ts \
  src/app/chat/hooks/use-composer-actions.test.ts \
  src/app/right-sidebar/terminal/terminal-drop.test.ts \
  src/components/assistant-ui/thread/user-message-edit-drop-staging.test.tsx \
  src/lib/browser-desktop-bridge.test.ts \
  src/lib/browser-staged-attachments.test.ts \
  src/lib/browser-uploads.test.ts \
  > "$LOG" 2>&1
rc=$?
echo "exit=$rc" >> "$LOG"
grep -E "^ (Test Files|      Tests|   Duration)" "$LOG" | tail -3
grep -E "^ FAIL|× " "$LOG" | head -20
exit $rc
