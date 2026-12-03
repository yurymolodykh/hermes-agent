"""Output-pattern failure hints for the terminal tool.

Extends the exit-code semantics table in ``terminal_tool`` with a bounded scan of failed-command
output mapped to ONE short, actionable recovery hint. Rules: only fires on non-zero exit; first
match wins, patterns ordered by observed production frequency; scans only the first
``_SCAN_CHARS`` so hints key on error headers, not deep context; hints state the *next action*
in 1-2 sentences; pure string functions.

One rule reads state: the access-boundary hint (``_acl_boundary_hint``) asks
``hermes_acl.policy`` whether the acl boundary is on and which roots its policy allows. A kernel
denial is indistinguishable from a plain permissions bug in the child's output, and the operator
otherwise hunts a bug that does not exist. The hint stays advisory: the exit code and the output
are never touched.
"""

from __future__ import annotations

import os
import re
import stat
from typing import Callable, Optional

_SCAN_CHARS = 4000


def _regex_hint(pattern: str, message: str | Callable[[str], str], flags: int = 0) -> Callable[[str, str], Optional[str]]:
    """Hint firing when ``pattern`` matches; ``{0}`` = first group, or ``message(group1)``."""
    rx = re.compile(pattern, flags)

    def hint(command: str, output: str) -> Optional[str]:
        m = rx.search(output)
        if m:
            return message(m.group(1)) if callable(message) else message.format(*m.groups())
        return None

    return hint


# Most `command not found` hits are bare `python` on python3-only distros.
_MISSING_COMMAND_HINTS = {
    "python": "This system has no bare `python` — use `python3`, or the project venv's "
              "interpreter (e.g. .venv/bin/python).",
    "pip": "This system has no bare `pip` — use `pip3`, `python3 -m pip`, or the project venv's "
           "pip (e.g. .venv/bin/pip).",
}


def _missing_command_hint(missing: str) -> str:
    return _MISSING_COMMAND_HINTS.get(missing) or (
        f"`{missing}` is not installed or not on PATH. Verify with `which {missing}`; install it "
        "or use an absolute path instead of retrying the same command.")


#: A denial the confined child prints (kernel EACCES or the Russian locale), plus a refused
#: TCP connect, which under the boundary's net-deny mode shows up as this instead.
_ACL_DENIAL_RE = re.compile(r"Отказано в доступе|Permission denied|EACCES|Operation not permitted")
_ACL_NET_DENIAL_RE = re.compile(
    r"couldn't connect|Could not connect|Connection refused|Network is unreachable|"
    r"connect: permission denied|ECONNREFUSED", re.IGNORECASE)
#: Login-shell startup files the boundary hides; bash then warns per file and runs the command
#: anyway, so a denial naming one is cosmetic, not the reason the command failed.
_ACL_RC_FILE_RE = re.compile(r"/\.(?:profile|bashrc|bash_profile|bash_login|bash_logout|zshrc|"
                             r"zshenv|zprofile|zlogin|kshrc)")
#: The offending path inside a denial line: after a quote, or the first absolute token.
_ACL_DENIED_PATH_RE = re.compile(r"['\"`](/[^'\"`\n]+)['\"`]|(?<![\w/])(/[^\s:'\"]+)")


def _acl_denied_path(line: str) -> Optional[str]:
    """The path a denial line names, or None when it names no absolute path."""
    m = _ACL_DENIED_PATH_RE.search(line)
    return (m.group(1) or m.group(2)) if m else None


def _acl_denial_lines(output: str):
    """Yield ``(line, path)`` for each denial line that is not a cosmetic login-rc warning.

    The rc filter is applied PER LINE: a bash startup-file warning is printed almost always
    (``init_session failed ... login bash unusable``), so skipping the whole output whenever an
    rc line exists would mask the real boundary denial printed next to it.
    """
    for line in output.splitlines():
        if not _ACL_DENIAL_RE.search(line):
            continue
        path = _acl_denied_path(line)
        if path and _ACL_RC_FILE_RE.search(path):
            continue
        yield line, path


def _acl_stat(path: str):
    """``os.stat`` reachable for tests; a denial path may legitimately be unstattable."""
    return os.stat(path)


def _acl_mode_grants_access(st, euid) -> Optional[bool]:
    """Whether *st*'s permission bits let *euid* read the path, or ``None`` when undecidable.

    The boundary and ordinary filesystem rights print the same ``EACCES`` text, so ownership alone
    says nothing: an own file with ``chmod 000`` is denied by its mode. This reads the mode and
    decides at most one thing — "the bits would have allowed it" — so the hint never claims that
    rights are innocent when they are not.
    """
    mode = getattr(st, "st_mode", None)
    if mode is None or euid is None:
        return None
    if euid == 0:
        return True
    owner = getattr(st, "st_uid", None)
    if owner is None:
        return None
    if owner == euid:
        return bool(mode & stat.S_IRUSR)
    group = getattr(st, "st_gid", None)
    try:
        in_group = group is not None and group in os.getgroups()
    except OSError:
        in_group = False
    if in_group:
        return bool(mode & stat.S_IRGRP)
    return bool(mode & stat.S_IROTH)


def _acl_path_note(path: Optional[str], st, euid) -> str:
    """A HEDGED statement about why *path* was denied — never an unverifiable claim.

    The boundary and ordinary filesystem rights produce the same ``EACCES`` text, so the hint may
    only assert what the path's metadata supports: a path owned by another user is most likely a
    plain rights problem; an own path whose mode forbids access is a plain rights problem too
    (``chmod 000``); only an own path whose mode allows access points at the boundary. Anything
    else (missing path, unreadable metadata, no ``geteuid``) stays neutral.
    """
    if not path:
        return ("Причина может быть как границей acl, так и обычными правами ФС — "
                "отказанный путь в выводе не распознан.")
    if st is None:
        return (f"Отказано на {path}; по метаданным отличить границу acl от обычных прав ФС "
                f"не удалось — проверьте владельца и права этого пути.")
    owner = getattr(st, "st_uid", None)
    if euid is not None and owner is not None and owner != euid:
        return (f"Отказано на {path} — путь принадлежит другому пользователю (uid {owner}), "
                f"поэтому вероятная причина — обычные права ФС, а не только граница acl.")
    access = _acl_mode_grants_access(st, euid)
    if access is False:
        return (f"Отказано на {path} — путь ваш, но права (mode) не разрешают доступ: это "
                f"обычные права ФС, а не граница acl. Проверьте `ls -l {path}`.")
    if access is True:
        return (f"Отказано на {path} — владелец и mode доступ разрешают, поэтому причина, "
                f"скорее всего, в границе acl, а не в обычных правах ФС.")
    return (f"Отказано на {path} — путь принадлежит тому же пользователю; если владелец и mode "
            f"разрешают доступ, причина в границе acl, иначе это обычные права ФС.")


def _acl_policy(workspace: Optional[str] = None):
    """``(enabled, spec)`` from hermes_acl.policy, or ``(False, None)`` when it cannot answer.

    A broken import or config must never turn a plain failure into a boundary hint, so every
    error collapses to "boundary is not the reason".
    """
    try:
        from hermes_acl.policy import acl_enabled, build_terminal_spec
    except Exception:
        return False, None
    try:
        if not acl_enabled():
            return False, None
    except Exception:
        return False, None
    try:
        return True, build_terminal_spec(workspace=workspace)
    except Exception:
        return True, None


def _acl_writable_roots(spec) -> list[str]:
    """The ``rw`` roots from the policy spec — the directories a confined command may write."""
    if spec is None:
        return []
    return [rule.path for rule in spec.fs if "w" in rule.perms]


def _acl_net_open(spec) -> bool:
    """Whether the policy opens any TCP destination (``net allow connect|bind <port>``)."""
    return spec is None or bool(spec.net)


def _acl_boundary_hint(command: str, output: str) -> Optional[str]:
    """Name the access boundary when *output* is a denial the acl policy is responsible for.

    Only fires with ``acl.enabled=true``; with the boundary off it returns None and the generic
    permissions hint (or nothing) applies, exactly as before. Advisory: never changes output.

    The boundary and a plain filesystem-rights refusal print the same ``EACCES`` text, so the
    hint never claims unconditionally that rights are innocent: it names the refused path and
    hedges by the path's owner (see ``_acl_path_note``).
    """
    has_fs = bool(_ACL_DENIAL_RE.search(output))
    if not (has_fs or _ACL_NET_DENIAL_RE.search(output)):
        return None
    lines = list(_acl_denial_lines(output)) if has_fs else []
    if has_fs and not lines:
        # Every denial line was a cosmetic login-rc warning: the command still ran.
        return None
    paths = [path for _line, path in lines if path]
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = None
    enabled, spec = _acl_policy(workspace=cwd)
    if not enabled:
        return None
    roots = _acl_writable_roots(spec)
    roots_text = ", ".join(roots) if roots else "рабочий каталог и /tmp"
    if _acl_net_open(spec):
        net_text = "сеть разрешена только на порты из acl.shim.net_allow"
    else:
        net_text = "сеть запрещена (acl.shim.net_allow пуст)"
    parts = [f"Доступ ограничен политикой acl (acl.enabled=true в конфиге инстанса): "
             f"разрешены только {roots_text}; {net_text}."]
    if has_fs:
        path = paths[0] if paths else None
        st = None
        if path:
            try:
                st = _acl_stat(path)
            except OSError:
                st = None
        try:
            euid = os.geteuid()
        except (AttributeError, OSError):
            euid = None
        parts.append(_acl_path_note(path, st, euid))
    return " ".join(parts)


# Ordered by production frequency — first match wins.
_OUTPUT_HINTS: list[Callable[[str, str], Optional[str]]] = [
    # gh version drift; gh already prints the valid field list.
    _regex_hint(r'Unknown JSON field: "?(\w+)',
                "The installed gh does not support the JSON field '{0}'. The valid field list is "
                "printed in the output above — retry using only fields from that list."),
    _regex_hint(r"^CONFLICT |Automatic merge failed|needs merge",
                "Git merge conflict. Do not retry this command. Resolve the conflicted files "
                "listed above (edit, then `git add`), then continue (`git rebase --continue` / "
                "commit the merge) — or abort with `--abort`.", re.MULTILINE),
    _regex_hint(r"(?:bash: line \d+: |bash: |sh: \d*:? ?)?([\w.+-]+): command not found",
                _missing_command_hint),
    # Almost always a venv-activation slip, not a missing dependency.
    _regex_hint(r"(?:ModuleNotFoundError|ImportError): No module named '?([\w.]+)",
                "Python cannot import '{0}'. Most often the wrong interpreter is running: "
                "activate the project venv (e.g. `source .venv/bin/activate`) or invoke its python "
                "directly. Only pip install if the package is genuinely absent from that venv."),
    _regex_hint(r"(?:fatal|error):.*?'([^']+)' already exists",
                "'{0}' already exists — retrying unchanged will keep failing. Reuse it, choose "
                "another name, or delete it first if it is genuinely stale."),
    _regex_hint(r"API rate limit|was submitted too quickly",
                "GitHub API rate limit hit — immediate retries will keep failing. Continue with "
                "other work and retry this operation later."),
    # The access boundary FIRST: with acl.enabled=true a kernel denial and a real permissions
    # bug read identically (`Permission denied`), so the boundary must be named before the
    # generic permissions hint below suggests `ls -la` and sudo on a file that is the caller's.
    _acl_boundary_hint,
    _regex_hint(r"Permission denied|EACCES",
                "Permission denied. Check ownership/mode of the target path (`ls -la`); prefer a "
                "user-writable location. Only escalate to sudo if the task genuinely requires it."),
]


# Exit-code-only hints for codes the terminal_tool semantics table does not
# cover per-command. Checked after output patterns.
_EXIT_CODE_HINTS: dict[int, str] = {
    126: "Exit 126: the file was found but is not executable — `chmod +x` it or invoke it via its interpreter (e.g. `bash script.sh`).",
    137: "Exit 137: the process was SIGKILLed — usually out-of-memory or an external kill. Reduce memory use or check `dmesg | tail` before retrying.",
    124: "Exit 124: the command hit its timeout. Raise timeout= (foreground max 600s) or run it with background=true and notify_on_complete=true.",
}


# Masked-success detection: `cargo build 2>&1 | tail -20` exits with tail's 0
# (no pipefail) and `cargo build || echo FAILED` with echo's 0, so the model can
# conclude a build passed while the output says it failed. Conservative: BOTH a
# masking command shape AND a strong tool-specific failure shape must hold, and
# read-only heads (`grep ... | head`) are excluded because their output
# legitimately contains error text. Advisory only — exit_code is never changed.

# Consumers whose exit status says nothing about the upstream command.
_PASSTHROUGH_CONSUMERS = r"(?:tail|head|cat|tee|less|more|wc|sort|uniq)"

# Command shapes that swallow an upstream status -> warning, checked in order.
_MASKING_SHAPES: list[tuple[re.Pattern[str], str]] = [
    # Top-level `... | tail -20` (not `||`); consumer must be the LAST segment.
    (re.compile(r"(?<!\|)\|(?!\|)\s*" + _PASSTHROUGH_CONSUMERS + r"\b[^|]*$"),
     "exit_code 0 here is the status of the last pipeline command (tail/head/cat/...), NOT of "
     "the command before the pipe — and the output contains failure indicators. Treat this run "
     "as FAILED until proven otherwise: re-run the command WITHOUT the pipe (output is "
     "auto-truncated and the full text is saved to a file, so piping through tail/head is never "
     "needed) to get the real exit code."),
    # `cmd || echo ...` / `cmd || true` — fallback swallows the failure status.
    (re.compile(r"\|\|\s*(?:echo\b|printf\b|true\b|:\s|:$)"),
     "exit_code 0 here is the status of the `||` fallback (echo/true), NOT of the command before "
     "it — and the output contains failure indicators. Treat this run as FAILED until proven "
     "otherwise: re-run the command bare to get its real exit code."),
]

_READONLY_HEADS = frozenset({
    "grep", "rg", "ag", "find", "ls", "cat", "head", "tail", "jq", "awk",
    "sed", "strings", "zcat", "journalctl", "dmesg", "echo", "printf"})

# Strong failure shapes keyed to specific tools so that error-mentioning
# *content* (diffs, logs, commit messages) rarely matches.
_FAILURE_SHAPES = re.compile(
    r"(?:"
    r"error\[E\d+\]"                          # rustc
    r"|error: could not compile"              # cargo
    r"|error: aborting due to"                # rustc summary
    r"|Traceback \(most recent call last\)"   # python
    r"|(?m:^(?:=+ )?\d+ failed)"              # pytest summary
    r"|(?m:^FAILED (?:\S+::|\S+\.py))"        # pytest per-test lines
    r"|compilation terminated\."              # gcc/clang
    r"|npm ERR!"                              # npm
    r"|BUILD FAILED|Build FAILED"             # gradle/msbuild/echoed fallbacks
    r"|FAILED: "                              # ninja
    r"|(?m:^make(?:\[\d+\])?: \*\*\*)"        # make
    r")")


def _first_token(command: str) -> str:
    """Basename of the command head, skipping leading env-var assignments."""
    for tok in (command or "").strip().split():
        if "=" not in tok or tok.startswith(("=", "./", "/")):
            return tok.rsplit("/", 1)[-1]
    return ""


def annotate_masked_success(command: str, output: str) -> Optional[str]:
    """Warning note when an exit-0 result likely masks a failure (caller gates on exit 0)."""
    cmd = command or ""
    window = (output or "")[:_SCAN_CHARS]
    if (not cmd or not window or _first_token(cmd) in _READONLY_HEADS
            or not _FAILURE_SHAPES.search(window)):
        return None
    return next((note for rx, note in _MASKING_SHAPES if rx.search(cmd)), None)


def annotate_failure(command: str, exit_code: int, output: str) -> Optional[str]:
    """Return one short recovery hint for a failed command, or None (exit 0)."""
    if exit_code == 0:
        return None
    window = (output or "")[:_SCAN_CHARS]
    for fn in _OUTPUT_HINTS if window else ():
        try:
            if hint := fn(command or "", window):
                return hint
        except Exception:
            continue
    return _EXIT_CODE_HINTS.get(exit_code)
