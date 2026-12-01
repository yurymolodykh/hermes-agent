#!/usr/bin/env bash
# Run each test node in its own pytest process with a hard per-test timeout, so a mutated
# gate that HANGS a socket test reports as a failure instead of eating the whole run.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MAIN="$(cd "$HERE/../.." && pwd)"
PY="$MAIN/.venv/bin/python"
export PYTHONPATH="$HERE" TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0
export HERMES_HOME="$(mktemp -d)"
unset HERMES_KANBAN_DB HERMES_KANBAN_HOME HERMES_DELEGATED_CHILD_CONTEXT || true
cd "$HERE"
FILE="$1"
mapfile -t NODES < <("$PY" -m pytest -q -p no:cacheprovider "$FILE" --collect-only 2>/dev/null | grep "^$FILE::")
pass=0; fail=0; failed_names=()
for node in "${NODES[@]}"; do
  out=$(timeout 90 "$PY" -m pytest -q -p no:cacheprovider "$node" 2>&1)
  rc=$?
  if [ $rc -eq 0 ]; then
    pass=$((pass+1))
  else
    fail=$((fail+1))
    failed_names+=("$node (rc=$rc)")
    echo "FAIL rc=$rc $node"
    echo "$out" | grep -E "^(FAILED|E  )" | head -3
  fi
done
echo "=== $pass passed, $fail failed, ${#NODES[@]} nodes ==="
printf '%s\n' "${failed_names[@]}"
