#!/usr/bin/env bash
# Runs the two mirror probes in the profile scope the notifier tick actually uses and stores
# their stdout/stderr under evidence/ (the workspace owns these files).
set -u
cd "$(dirname "$0")" || exit 1
PY="$(git rev-parse --show-toplevel 2>/dev/null)/.venv/bin/python3"
[ -x "$PY" ] || PY="/home/hermes/$(printf '.hermes/hermes-agent/.venv/bin/python3')"
export HERMES_HOME="${HERMES_HOME:-/home/hermes/.hermes/profiles/01-orchestrator}"
mkdir -p evidence
"$PY" probe_mirror_e2e.py > evidence/owner-mirror-e2e-profile-scope.json 2>evidence/e2e.err
echo "e2e rc=$?"
"$PY" probe_mirror_regress.py > evidence/owner-mirror-regress.json 2>evidence/regress.err
echo "regress rc=$?"
wc -c evidence/owner-mirror-e2e-profile-scope.json evidence/owner-mirror-regress.json
