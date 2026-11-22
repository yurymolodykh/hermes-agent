#!/usr/bin/env bash
# Re-run the step-4 acceptance tests on a clean export of the step-4 branch.
# The worktree lives inside the real home where tests/home_io_guard.py refuses DB
# init, so the export lives in the profile scratch dir with an isolated HERMES_HOME.
set -u
W="${W:-/tmp/a9b16a20/run2}"
PLATFORM_VENV_SP="/home/hermes/.hermes/hermes-agent/.venv/lib/python3.14/site-packages"
export PYTHONPATH="$PLATFORM_VENV_SP:/tmp/mpd4/deps"
export TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0
unset OPENAI_API_KEY ANTHROPIC_API_KEY TELEGRAM_BOT_TOKEN 2>/dev/null || true
export HERMES_HOME="$(mktemp -d /tmp/a9b16a20/home-XXXXXX)"
cd "$W/repo" || exit 1
exec python3 -m pytest -q -p no:cacheprovider "$@"
