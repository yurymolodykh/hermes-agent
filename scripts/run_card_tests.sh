#!/usr/bin/env bash
# CI-parity test run for this card.
#
# scripts/run_tests.sh insists on re-provisioning a per-checkout test environment and
# fails here with "no bootstrap Python found" because this worktree has no .venv of its
# own. The main checkout already carries the exact dependency set pinned by uv.lock, so
# we invoke pytest from it with PYTHONPATH pointing at THIS worktree: imports resolve to
# the branch under test, dependencies resolve to the pinned environment.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MAIN="$(cd "$HERE/../.." && pwd)"
PY="$MAIN/.venv/bin/python"
[ -x "$PY" ] || { echo "no venv python at $PY" >&2; exit 1; }
export PYTHONPATH="$HERE"
export TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0
export HERMES_HOME="$(mktemp -d)"
unset HERMES_KANBAN_DB HERMES_KANBAN_HOME HERMES_DELEGATED_CHILD_CONTEXT || true
cd "$HERE"
exec "$PY" -m pytest -q -p no:cacheprovider "$@"
