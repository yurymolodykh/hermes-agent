#!/usr/bin/env bash
# Per-file kanban suite on one tree; results appended to the named file.
set -uo pipefail
S=/home/hermes/.hermes/profiles/09-independent-reviewer/cache/scratch/acc-t_ccb6cc59
PY=/home/hermes/.hermes/hermes-agent/.venv/bin/python
tree=$1
out=$2
: > "$out"
ls "$S/$tree"/tests/hermes_cli/*kanban*.py | sed "s|$S/$tree/||" | sort \
  | xargs -P 6 -I{} bash -c '
    f="{}"
    log=$(mktemp)
    cd "'"$S/$tree"'"
    HERMES_HOME=$(mktemp -d)/.hermes PYTHONPATH="'"$S/$tree"'" TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0 \
      timeout 240 '"$PY"' -m pytest -q -p no:cacheprovider "$f" > "$log" 2>&1
    rc=$?
    last=$(grep -E "[0-9]+ (passed|failed|error)" "$log" | tail -1)
    if [ $rc -eq 0 ]; then echo "PASS $f"; else echo "FAIL $f rc=$rc :: $last"; fi
    rm -f "$log"
  ' >> "$out"
echo "== $tree: $(grep -c '^PASS' "$out") pass / $(grep -c '^FAIL' "$out") fail / $(wc -l < "$out") files"
