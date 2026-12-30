#!/usr/bin/env bash
# CI-parity test run for this card.
#
# scripts/run_tests.sh insists on re-provisioning a per-checkout test environment and
# fails here with "worktree inputs differ" / "no bootstrap Python found" because this
# worktree has no .venv of its own and its build inputs (pyproject.toml/uv.lock/pm/lock.json)
# may diverge from the parent checkout (an old-base tree created before a packaging change).
# The parent checkout already carries the exact dependency set pinned by its uv.lock, so we
# invoke pytest from it with PYTHONPATH pointing at THIS worktree: imports resolve to the
# branch under test, dependencies resolve to the parent's pinned environment.
#
# Old / base-diverged worktrees: for a LINKED worktree (.worktrees/<id>) the parent checkout
# is resolved via hermes_worktree_parent (scripts/_activation.sh) rather than a fixed `../..`
# depth, and its .venv is inherited even when the worktree's build inputs differ — running a
# card against the parent's pinned environment is exactly the point, so a divergent base must
# not refuse it.
#
# HERMES_HOME isolation is left to conftest: it creates per-test session sandboxes on the
# FHS disk root (outside ~/.hermes) and strips any Hermes-exported TMPDIR that points inside
# the real home. A pre-set HERMES_HOME would be read as a "custom production root" and the
# test-only home-I/O guard would refuse writes to it ("TEST BUG: file I/O against the REAL
# hermes home") — the exact failure a bare `mktemp -d` here produced via the Hermes-exported
# TMPDIR. So we UNSET it rather than pre-set it, and let conftest own the sandbox.
#
# Usage (any card worktree, old base or not):
#   scripts/run_card_tests.sh tests/<path>/test_<name>.py -q
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Resolve the checkout that owns this tree. A linked worktree's parent is its administrative
# checkout (hermes_worktree_parent); a plain checkout is its own owner. Inherit that parent's
# .venv even when the worktree's dependency inputs diverge from it.
PARENT=""
if [ -f "$HERE/scripts/_activation.sh" ]; then
    # shellcheck source=./_activation.sh
    . "$HERE/scripts/_activation.sh"
    PARENT="$(hermes_worktree_parent "$HERE" 2>/dev/null || true)"
fi
[ -n "$PARENT" ] || PARENT="$HERE"
if [ ! -x "$PARENT/.venv/bin/python" ] && [ "$PARENT" != "$HERE" ]; then
    # The local tree carries its own .venv after all — use that one.
    PARENT="$HERE"
fi
PY="$PARENT/.venv/bin/python"
[ -x "$PY" ] || { echo "no venv python at $PY — run ./setup-hermes.sh in $PARENT" >&2; exit 1; }

export PYTHONPATH="$HERE"
export TZ=UTC LANG=C.UTF-8 PYTHONHASHSEED=0

# Let conftest own the sandboxed HERMES_HOME (see the header comment).
unset HERMES_HOME || true

# The gateway exports HERMES_BUNDLED_LOCALES pointing at the MAIN checkout's
# locales; run from a linked card worktree that path sits outside the tree and
# trips the real-home tripwire ("TEST BUG: file I/O against the REAL hermes
# home: <main>/locales"), failing every notifier test. Let i18n resolve the
# worktree's own locales.
unset HERMES_BUNDLED_LOCALES || true

# Kanban worktrees are sparse checkouts with tests/ excluded (provisioning
# blocklist). This script is the sanctioned test entry point for a card, so
# materialize tests/ on first use instead of failing with "file not found".
# The guard keys on skip-worktree entries under tests/, NOT on the absence of
# tests/__init__.py: provisioning re-adds a conftest-support subset that
# includes tests/__init__.py, so a PARTIAL tests/ tree (fixtures and test
# modules still skip-worktree) slipped through the old check and collection
# died with ModuleNotFoundError on the first excluded import.
if git -C "$HERE" sparse-checkout list >/dev/null 2>&1 \
   && git -C "$HERE" ls-files -v -- tests | grep -q '^S'; then
    git -C "$HERE" sparse-checkout add tests >/dev/null 2>&1 || true
fi

# A dispatcher-injected kanban/board/delegation context must not leak into the run.
unset HERMES_KANBAN_DB HERMES_KANBAN_HOME HERMES_DELEGATED_CHILD_CONTEXT || true

# ── tmpfs TMPDIR ─────────────────────────────────────────────────────────────
# A card's pytest session writes and deletes tens of MiB (the session sandbox
# HERMES_HOME from conftest's tempfile.mkdtemp, sqlite scratch, logs) that
# never outlive the run — on NVMe that churn is pure wear. Point TMPDIR/TMP/TEMP
# at a per-run tmpfs directory so tempfile.gettempdir() — and therefore the
# conftest sandbox — resolve to RAM. conftest only strips temp vars pointing
# INSIDE a guarded Hermes home, so a /dev/shm TMPDIR survives its guards.
#
# pytest's basetemp (tmp_path) follows TMPDIR too, so it lands on tmpfs as
# well: the kanban worktree guard (kanban.min_free_disk_bytes) measures the
# filesystem hosting tmp_path, and the worktree test sandboxes now pin
# `kanban.min_free_disk_bytes: 0` in their config, so a tmpfs basetemp no
# longer trips WorktreeCeilingWait("disk"). Do NOT pin PYTEST_DEBUG_TEMPROOT
# back to the disk root — that was a workaround for the unpinned guard; a
# caller-set PYTEST_DEBUG_TEMPROOT is still honoured as-is.
# Fallback: /dev/shm missing/unwritable or below HERMES_CARD_TESTS_SHM_MIN_MB
# (default 2048) MiB free → stay on disk.
CARD_SHM_MIN_MB="${HERMES_CARD_TESTS_SHM_MIN_MB:-2048}"
CARD_TMPDIR=""
if [ -d /dev/shm ] && [ -w /dev/shm ]; then
    # A failing df (rc!=0) must not abort the run under set -e/pipefail: empty
    # value falls through to the «остаёмся на диске» branch below.
    CARD_SHM_AVAIL_MB="$(df -Pm /dev/shm 2>/dev/null | awk 'NR==2 {print $4}' || true)"
    if [ -z "$CARD_SHM_AVAIL_MB" ] || [ "$CARD_SHM_AVAIL_MB" -lt "$CARD_SHM_MIN_MB" ]; then
        echo "run_card_tests: tmpfs: недостаточно места, остаёмся на диске (свободно ${CARD_SHM_AVAIL_MB:-?} МиБ, нужно ≥ ${CARD_SHM_MIN_MB} МиБ)"
    elif CARD_TMPDIR="$(mktemp -d /dev/shm/hermes-card-tests-XXXXXX)"; then
        export TMPDIR="$CARD_TMPDIR" TMP="$CARD_TMPDIR" TEMP="$CARD_TMPDIR"
        trap 'rm -rf "$CARD_TMPDIR"' EXIT
        echo "run_card_tests: TMPDIR=$CARD_TMPDIR (tmpfs /dev/shm, свободно ${CARD_SHM_AVAIL_MB} МиБ), basetemp=${PYTEST_DEBUG_TEMPROOT:-$CARD_TMPDIR}"
    else
        echo "run_card_tests: tmpfs: mktemp в /dev/shm не удался, остаёмся на диске"
    fi
else
    echo "run_card_tests: tmpfs: /dev/shm недоступен, остаёмся на диске"
fi

cd "$HERE"
# Not `exec`: the shell must stay alive to fire the EXIT trap that removes the
# tmpfs TMPDIR, on success and on failure alike.
rc=0
"$PY" -m pytest -q -p no:cacheprovider "$@" || rc=$?
exit "$rc"
