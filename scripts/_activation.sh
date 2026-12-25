# Sourced, never executed: how a POSIX shell gets the Hermes dev environment.
# `activate` (interactive, reversible) and `scripts/run-in-hermes-env` (a child
# process, one-way) both build on it; neither owns any of it.
#
#   hermes_sync REPO [FLAG]         bring the install up to date (setup-hermes.sh)
#   hermes_compose_env REPO DIALECT print the composed environment, `sh` or `fish`
#   hermes_apply_env SCRIPT         evaluate a composed `sh` script into this shell
#   hermes_activation_current REPO  is the inherited environment still REPO's?
#   hermes_ensure_env REPO          sync, compose and apply unless it is current
#
# pm records, beside the installed-state file named by __HERMES_ACTIVATED, one
# stamp per dependency input carrying the exact mtime that input had when the
# install was last verified against it (pm.environments.record_activation_inputs).
# Any input whose mtime DIFFERS from its stamp (newer or older, since a branch
# switch can move it either way) means the inherited environment may not match
# its inputs. `-nt`/`-ot` are bash builtins, so the check costs no process
# spawn, and every successful sync re-records, so one re-sync settles it.
# Missing stamps or inputs, a dangling sentinel or a literal "1" all read as
# stale, and so does an install that did not build the test environment:
# every environment this library composes includes it.

# hermes_sync REPO [--test-environment[=EXTRAS]]: run setup in a child, so a
# failure cannot exit or half-change the caller's shell and setup never
# republishes launchers or shell config. Progress goes to stderr.
hermes_sync() {
    local repo="$1" test_environment="${2:---test-environment}"
    (
        unset PYTHONHOME PYTHONPATH VIRTUAL_ENV
        bash "$repo/setup-hermes.sh" --runtime-only "$test_environment"
    ) >&2
}

# hermes_data_root: the data root pm scopes dependency state by
# (hermes_constants._hermes_root_of): the platform default (~/.hermes), a custom
# HERMES_HOME, or a profile home's root. The tool store lives under it. Asking
# HERMES_HOME directly is what broke every card worktree: a worker runs with
# HERMES_HOME=<root>/profiles/<name>, which holds no tools/, so the search looked
# at a directory that cannot exist and never reached the store pm itself uses.
hermes_data_root() {
    local suffix="${HERMES_DATA_DIR_SUFFIX:-}" home="${HOME:-}" native custom
    case "$(uname -s 2>/dev/null)" in
        MINGW*|MSYS*|CYGWIN*) native="${LOCALAPPDATA:-$home/AppData/Local}/hermes$suffix" ;;
        *) native="$home/.hermes$suffix" ;;
    esac
    custom="${HERMES_HOME:-}"
    if [ -z "$custom" ]; then
        printf '%s\n' "$native"
        return 0
    fi
    custom="$(printf '%s' "$custom" | tr '\\' '/')"
    custom="${custom%/}"
    case "$custom" in
        "$native"|"$native"/*) printf '%s\n' "$native" ;;
        *)
            if [ "$(basename "$(dirname "$custom")")" = profiles ]; then
                printf '%s\n' "$(dirname "$(dirname "$custom")")"
            else
                printf '%s\n' "$custom"
            fi
            ;;
    esac
}

# hermes_worktree_parent REPO: print the checkout that owns a LINKED worktree.
# A card tree (`git worktree add`) is not a checkout with a life of its own: it
# shares the parent's dependency environment, and a sync inside it would rewrite
# the live checkout's install record under the shared lock (pm.environments'
# ensure_worktree_install_link publishes the read path for exactly this).
# Stdlib-free on purpose: `git` is not available before the environment is.
hermes_worktree_parent() {
    local repo="$1" dot="$1/.git" line admin
    [ -f "$dot" ] || return 1
    IFS= read -r line < "$dot" || return 1
    case "$line" in gitdir:*) ;; *) return 1 ;; esac
    admin="${line#gitdir:}"
    admin="${admin#"${admin%%[![:space:]]*}"}"
    admin="${admin%"${admin##*[![:space:]]}"}"
    case "$admin" in
        /*) ;;
        *) admin="$repo/$admin" ;;
    esac
    case "$admin" in */worktrees/*) ;; *) return 1 ;; esac
    admin="$(cd "$(dirname "$admin")" 2>/dev/null && pwd -P)" || return 1
    case "$admin" in */.git/worktrees) printf '%s\n' "${admin%/.git/worktrees}" ;; *) return 1 ;; esac
}

# The dependency inputs pm stamps (pm.environments.ACTIVATION_INPUTS); a test
# keeps the two lists equal.
HERMES_ACTIVATION_INPUTS="uv.lock pyproject.toml setup.py pm/lock.json"

# hermes_inputs_identical REPO OTHER: status 0 when every dependency input is
# byte-identical in both trees. That, not an mtime, is what makes one committed
# environment valid for the other: a branch switch rewrites mtimes in a worktree
# but leaves the content equal, and only content decides the dependency set.
hermes_inputs_identical() {
    local repo="$1" other="$2" name
    for name in $HERMES_ACTIVATION_INPUTS; do
        [ -f "$repo/$name" ] && [ -f "$other/$name" ] || return 1
        cmp -s "$repo/$name" "$other/$name" || return 1
    done
}

# hermes_worktree_env REPO: print the environment a linked worktree runs in —
# its parent checkout's committed install, with this tree as the import root, so
# `just ruff`/tests check the branch under test against the pinned dependencies
# without writing (or re-installing) anything.
hermes_worktree_env() {
    local repo="$1" parent python script
    parent="$(hermes_worktree_parent "$repo")" || return 1
    hermes_inputs_identical "$repo" "$parent" || {
        echo "worktree inputs differ from $parent (uv.lock/pyproject.toml/pm/lock.json); run ./setup-hermes.sh in the parent checkout" >&2
        return 1
    }
    python="$(hermes_bootstrap_python "$repo")" || python="$(hermes_bootstrap_python "$parent")" || {
        echo "no bootstrap Python found; run setup-hermes.sh in $parent" >&2
        return 1
    }
    script="$(PYTHONHOME= PYTHONPATH="$repo" "$python" -m pm.environments --format sh \
        --project-root "$parent" --import-root "$repo")" && [ -n "$script" ] || {
        echo "cannot read the installed environment of $parent; run ./setup-hermes.sh there" >&2
        return 1
    }
    printf '%s\n' "$script"
}

# hermes_bootstrap_python REPO: print the interpreter that can run pm before
# any dependency is importable. It only emits the environment; it installs nothing.
hermes_bootstrap_python() {
    local repo="$1" store candidate
    for candidate in "$repo/.venv/bin/python" "$repo/.venv/Scripts/python.exe" \
                     "$repo/venv/bin/python" "$repo/venv/Scripts/python.exe"; do
        [ -x "$candidate" ] && { printf '%s\n' "$candidate"; return 0; }
    done
    for store in "${HERMES_RUNTIME_DIR:-}" "$repo/../tools" "$(hermes_data_root)/tools"; do
        [ -n "$store" ] || continue
        for candidate in "$store"/python-*/bin/python3 "$store"/python-*/python.exe \
                         "$store"/python-*/bin/python "$store"/python-*/bin/python.exe; do
            [ -x "$candidate" ] && { printf '%s\n' "$candidate"; return 0; }
        done
    done
    return 1
}

# hermes_compose_env REPO DIALECT: print the environment of the installed state
# as a script for a shell of DIALECT (`sh` or `fish`).
hermes_compose_env() {
    local repo="$1" dialect="$2" python script
    python="$(hermes_bootstrap_python "$repo")" || {
        echo "no bootstrap Python found; run setup-hermes.sh" >&2
        return 1
    }
    script="$(PYTHONHOME= PYTHONPATH="$repo" "$python" -m pm.environments --format "$dialect")" &&
        [ -n "$script" ] || {
        echo "could not read pm env (run ./setup-hermes.sh first)" >&2
        return 1
    }
    printf '%s\n' "$script"
}

# hermes_apply_env SCRIPT: evaluate a script from `hermes_compose_env REPO sh`.
hermes_apply_env() {
    # Resolved before the eval replaces PATH.
    local cygpath name
    cygpath="$(command -v cygpath 2>/dev/null || :)"
    eval "$1"
    # The MSYS/Cygwin runtime hands a native Windows Python these variables in
    # Windows form (`C:\a;C:\b`) and converts them back only for its own
    # children. Exported verbatim, bash splits PATH on ':' and finds no commands.
    if [ -n "$cygpath" ]; then
        PATH="$("$cygpath" -u -p "$PATH")"
        for name in HOME TMPDIR TMP TEMP; do
            if [ -n "${!name-}" ]; then
                printf -v "$name" '%s' "$("$cygpath" -u "${!name}")"
            fi
        done
    fi
}

# hermes_stamps_match REPO STAMPS: status 0 when every recorded dependency input
# of REPO still has the mtime its stamp under STAMPS holds (the install was
# verified against exactly these files and nothing ran since). Bash builtins only.
hermes_stamps_match() {
    local repo="$1" stamps="$2" stamp input stamped=0
    [ -f "$stamps/.test-environment" ] || return 1
    # Globs skip dotfiles, so .project-root/.test-environment never enter the loop.
    for stamp in "$stamps"/* "$stamps"/*/*; do
        [ -f "$stamp" ] || continue
        stamped=1
        input="$repo/${stamp#"$stamps"/}"
        if [ ! -e "$input" ] || [ "$input" -nt "$stamp" ] || [ "$input" -ot "$stamp" ]; then
            return 1
        fi
    done
    [ "$stamped" = 1 ]
}

# hermes_stamps_owner_matches REPO STAMPS: status 0 when STAMPS names REPO itself
# (`.project-root`, written by pm.environments.record_activation_inputs). A copy of
# a checkout carries the ORIGINAL's stamps, and equal input mtimes must never make
# another tree's install look current here.
hermes_stamps_owner_matches() {
    local repo="$1" stamps="$2" owner recorded
    [ -f "$stamps/.project-root" ] || return 1
    owner="$repo"
    recorded="$(< "$stamps/.project-root")"
    if command -v cygpath >/dev/null 2>&1; then
        owner="$(cygpath -am "$repo")" || return 1
        recorded="${recorded//\\//}"
        [ "${owner,,}" = "${recorded,,}" ]
    else
        [ "$(cd "$owner" && pwd -P)" = "$recorded" ]
    fi
}

# hermes_activation_current REPO: status 0 when the inherited environment
# matches REPO's current inputs.
#
# A LINKED worktree never has an install of its own: its inherited environment
# is its parent checkout's (:func:`hermes_worktree_env`), so the stamps name
# the parent and the parent's inputs are the ones that must still match. Without
# this the sentinel the parent composes read as "not this tree's" and every
# run_tests.sh re-exec ended in "did not produce a current environment".
hermes_activation_current() {
    local repo="$1" sentinel stamps owner parent
    [ -n "${__HERMES_ACTIVATED:-}" ] && [ -e "${__HERMES_ACTIVATED}" ] || return 1
    # activate.ps1 records a Windows path; Git Bash accepts it with slashes.
    sentinel="${__HERMES_ACTIVATED//\\//}"
    stamps="${sentinel%/*}/inputs"
    owner="$repo"
    if parent="$(hermes_worktree_parent "$repo")"; then
        owner="$parent"
        hermes_inputs_identical "$repo" "$parent" || return 1
    fi
    hermes_stamps_owner_matches "$owner" "$stamps" || return 1
    hermes_stamps_match "$owner" "$stamps"
}

# hermes_own_install_current REPO: status 0 when REPO already has an install of
# its own that matches its inputs. Never provisions and never writes: it reads
# the installed-state file pm records (pm.environments.runtime_facts_path), and
# that file's sibling `inputs/` carries the same mtime stamps hermes_stamps_match
# reads. A checkout whose `just ruff` was never run through `activate` used to
# send the very same install through setup again; this is that install accepted.
hermes_own_install_current() {
    local repo="$1" python facts stamps
    python="$(hermes_bootstrap_python "$repo")" || return 1
    facts="$(PYTHONHOME= PYTHONPATH="$repo" "$python" -c \
        'import sys; from pathlib import Path; from pm.environments import runtime_facts_path; print(runtime_facts_path(Path(sys.argv[1])))' \
        "$repo" 2>/dev/null)" || return 1
    [ -f "$facts" ] || return 1
    stamps="${facts%/*}/inputs"
    hermes_stamps_owner_matches "$repo" "$stamps" || return 1
    hermes_stamps_match "$repo" "$stamps"
}

# hermes_ensure_env REPO: leave this shell with REPO's environment, doing
# nothing when the inherited one is current.
#
# Two ways to be current without a sync, because a sync here is a network install:
#   - a LINKED worktree (:func:`hermes_worktree_env`) uses its parent checkout's
#     committed install and never writes one of its own — exactly the rule
#     pm.environments.ensure_worktree_install_link publishes for launchers;
#   - a normal checkout whose committed install already matches its inputs
#     (:func:`hermes_own_install_current`) is accepted as is. The first-ever
#     `just ruff` in a checkout that was never activated used to run setup again;
#     that is the same install, only unannounced.
hermes_ensure_env() {
    local repo="$1" script
    hermes_activation_current "$repo" && return 0
    if hermes_worktree_parent "$repo" >/dev/null; then
        script="$(hermes_worktree_env "$repo")" || return 1
        hermes_apply_env "$script"
        return 0
    fi
    if hermes_own_install_current "$repo" && script="$(hermes_compose_env "$repo" sh)" && [ -n "$script" ]; then
        hermes_apply_env "$script"
        return 0
    fi
    hermes_sync "$repo" || {
        echo "setup failed" >&2
        return 1
    }
    script="$(hermes_compose_env "$repo" sh)" || return 1
    hermes_apply_env "$script"
}
