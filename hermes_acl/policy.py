"""Build the shim policy for a confined child, and wrap an argv with the shim.

Two things decide the policy:

* ``acl.enabled`` — the one switch of the access model. ``false`` (default) means NO shim:
  ``wrap_argv`` returns the argv untouched, so a single-user install and every CLI/desktop
  surface keep byte-identical behaviour and zero overhead.
* The roots the child legitimately needs — a NAMED LIST of system directories, never ``/``.

That last point is the whole boundary and it is easy to get wrong: Landlock is an allow-list,
so granting ``("/", "rx")`` grants every file on the machine and the confinement becomes a
decoration that still shows "confined" in the report. Measured before the fix: with ``/``
allowed, a confined ``cat`` read ``<HERMES_HOME>/secret/medical.txt`` — exactly the leak the
per-subject memory work exists to stop. The list below is what a shell and an interpreter
actually need, and nothing else is readable.

Network default is DENY. An operator opens destinations by PORT under ``acl.shim.net_allow``;
there is no per-host rule to express (the kernel has none), which the plan names as a residual
gap instead of implying the boundary is finer than it is.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

from hermes_acl import spec as spec_mod

logger = logging.getLogger(__name__)

#: System directories a shell/interpreter genuinely needs to READ+EXECUTE. Named individually:
#: ``/`` is deliberately absent (see the module docstring), and so is every home directory.
_SYSTEM_READ = (
    "/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32",
    "/etc", "/opt", "/snap", "/nix",
)

#: Pseudo-filesystems that must be readable or the shell itself fails: ``/dev/null`` for a
#: redirect, ``/proc`` for a pager and for ``ps``. Writable: ``/dev`` and the temp dirs.
_SYSTEM_READ_ANY = ("/proc",)
_SYSTEM_RW = ("/dev", "/tmp", "/var/tmp", "/run/user")

#: Roots that must never be granted ``rw`` wholesale, even when a workspace is nested in them.
_NEVER_RW = frozenset({"/", "/dev", "/proc", "/sys", "/boot", "/etc", "/usr", "/bin", "/sbin",
                       "/lib", "/lib64", "/var", "/root", "/home"})


def acl_enabled() -> bool:
    """``acl.enabled`` from config, default false; a broken config never enables the boundary."""
    try:
        from hermes_acl_scope import acl_enabled as _enabled
        return bool(_enabled())
    except Exception:
        logger.debug("acl policy: config unavailable", exc_info=True)
        return False


def _acl_net_rows():
    """``acl.shim.net_allow`` inherited from the ROOT ``config.yaml``, like ``acl.enabled``.

    The network boundary is ONE deployment decision shared by every profile, but the
    profile-scoped ``load_config()`` a worker binds does not carry the root's ``acl.shim`` block —
    reading it from there answered "no ports open" while the root said otherwise, i.e. exactly the
    silent failure that leaves the operator believing a port is open. Rule mirrors
    :func:`hermes_acl_scope._deployment_flag`: the profile's OWN file wins only when it states a
    value; otherwise the ROOT config is authoritative; the merged read is the last resort.
    """
    def _from(path):
        try:
            from hermes_cli.config_effective import load_user_config_effective
            node = load_user_config_effective(path)
        except Exception:
            return None
        for key in ("acl", "shim", "net_allow"):
            if not isinstance(node, dict) or key not in node:
                return None
            node = node[key]
        return node

    try:
        from hermes_cli.config import get_config_path
        own = _from(get_config_path())
        if own is not None:
            return own
        from hermes_constants import get_default_hermes_root
        root_config = Path(get_default_hermes_root()) / "config.yaml"
        if str(root_config) != str(get_config_path()):
            inherited = _from(root_config)
            if inherited is not None:
                return inherited
    except Exception:
        logger.debug("acl shim: root config unresolvable for net_allow", exc_info=True)
    try:
        from hermes_cli.config import cfg_get, load_config
        return cfg_get(load_config(), "acl", "shim", "net_allow", default=None)
    except Exception:
        return None


def net_allow() -> list[tuple[str, int]]:
    """``acl.shim.net_allow`` as ``[(kind, port)]``; malformed entries are dropped with a log.

    Two spellings are accepted, because both are natural to write and a silent drop is the worst
    outcome (the operator believes a port is open and the kernel still refuses it):

    * a bare port number — ``net_allow: [8787, 443]`` — always a ``connect`` rule;
    * an object — ``{kind: connect, port: 8787}`` — for a ``bind`` rule or an explicit kind.

    Values are inherited from the ROOT ``config.yaml`` (see :func:`_acl_net_rows`).
    """
    rows = _acl_net_rows()
    out: list[tuple[str, int]] = []
    for row in rows or []:
        if isinstance(row, bool):  # bool is an int subclass: it is not a port
            logger.warning("acl shim: net_allow entry %r is not a port; ignored", row)
            continue
        if isinstance(row, int):
            kind, raw_port = "connect", row
        elif isinstance(row, dict):
            kind, raw_port = str(row.get("kind", "connect")).strip().lower(), row.get("port", -1)
        else:
            logger.warning("acl shim: net_allow entry %r is not a port or object; ignored", row)
            continue
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            logger.warning("acl shim: net_allow port %r is not an integer; ignored", raw_port)
            continue
        if kind not in ("connect", "bind") or not 0 <= port <= 65535:
            logger.warning("acl shim: net_allow entry %r is out of range; ignored", row)
            continue
        out.append((kind, port))
    return out


def _acl_rw_dirs():
    """``acl.shim.rw_dirs`` — additional shared ``rw`` roots for a confined child's terminal.

    Unlike ``net_allow`` this is read PROFILE-SCOPED first, then inherited from the ROOT
    ``config.yaml`` as a fallback (same resolution as :func:`_acl_net_rows`). ``net_allow`` is
    scoped to the root because the network boundary is one deployment decision; a filesystem
    grant, by contrast, is meaningful per profile — an operator who wants exactly ONE profile to
    reach a shared directory states it in that profile's ``config.yaml``. Values are absolute
    paths. The policy still guards each entry (see ``_writable_roots``): a listing whose real
    path is deny-listed, or that contains the memory home, is dropped rather than granted.
    """
    def _from(path):
        try:
            from hermes_cli.config_effective import load_user_config_effective
            node = load_user_config_effective(path)
        except Exception:
            return None
        for key in ("acl", "shim", "rw_dirs"):
            if not isinstance(node, dict) or key not in node:
                return None
            node = node[key]
        return node

    try:
        from hermes_cli.config import get_config_path
        own = _from(get_config_path())
        if own is not None:
            return own
        from hermes_constants import get_default_hermes_root
        root_config = Path(get_default_hermes_root()) / "config.yaml"
        if str(root_config) != str(get_config_path()):
            inherited = _from(root_config)
            if inherited is not None:
                return inherited
    except Exception:
        logger.debug("acl shim: root config unresolvable for rw_dirs", exc_info=True)
    try:
        from hermes_cli.config import cfg_get, load_config
        return cfg_get(load_config(), "acl", "shim", "rw_dirs", default=None)
    except Exception:
        return None


def _code_roots() -> list[str]:
    """The interpreter prefix and the repo it runs — the child cannot import without them."""
    roots: list[str] = []
    for candidate in (sys.prefix, sys.base_prefix, getattr(sys, "exec_prefix", ""),
                      str(Path(__file__).resolve().parent.parent)):
        if not candidate:
            continue
        try:
            real = os.path.realpath(str(candidate))
        except OSError:
            continue
        # Guard against a home-directory prefix: granting ``/home/hermes`` would hand the child
        # every other profile's files, which is the leak this policy exists to prevent.
        if real.startswith("/") and real not in _NEVER_RW and real not in roots:
            roots.append(real)
    return roots


#: Directories under the Hermes install that hold TOOLS and code, never personal data: the
#: bundled interpreters and helpers agents ship (``tools/``), the venvs an entry point runs from
#: (``installs/``), and the plugin packages loaded into every profile. Without them a confined
#: child cannot execute what it was given: measured on the live installation (01.12.2026),
#: ``search_files`` failed with ``exec …/tools/ripgrep-15.2.0-linux-x64/rg: Permission denied``
#: and a bare ``python3`` died while importing its own ``pyvenv.cfg``.
_HERMES_INFRA = ("tools", "installs", "plugins", "bin")


def _hermes_install_root() -> Optional[str]:
    """The install root (``…/.hermes``), even when the caller runs inside a profile home."""
    try:
        from hermes_constants import get_hermes_home
        home = Path(os.path.realpath(str(get_hermes_home())))
    except Exception:
        return None
    return str(home.parent.parent) if home.parent.name == "profiles" else str(home)


def _hermes_infra_roots() -> list[str]:
    """Read+execute roots for the toolchain: ``tools/``, ``installs/``, ``plugins/``, ``bin/``.

    Named individually and narrowly — the install root ALSO holds every profile's state, so
    granting the root itself would hand the child the other subjects' memories.
    """
    root = _hermes_install_root()
    if not root:
        return []
    out: list[str] = []
    for name in _HERMES_INFRA:
        candidate = os.path.join(root, name)
        if not os.path.isdir(candidate):
            continue
        real = os.path.realpath(candidate)
        if real not in out:
            out.append(real)
    return out


def _profile_home() -> Optional[str]:
    """The caller's OWN profile home — ``…/.hermes/profiles/<name>``, never a parent of it.

    A profile home is the person's own files (durable notes, skills, state). A terminal that
    cannot reach it refuses on its own journal with "outside the policy", and the operator is
    sent hunting a permissions bug that does not exist. The test is narrow on purpose: only a
    directory whose parent is ``profiles/`` qualifies, so neither the shared install root nor a
    human home ever becomes writable through this path.
    """
    try:
        from hermes_constants import get_hermes_home
        home = Path(os.path.realpath(str(get_hermes_home())))
    except Exception:
        return None
    return str(home) if home.parent.name == "profiles" else None


#: Toolchain the shell reaches OUTSIDE the install root: ``uv``-managed interpreters (the venv a
#: bundled CLI points at is a symlink into ``~/.local/share/uv/python``, and without it every
#: ``.venv/bin/python`` died with EACCES) and user binaries on PATH.
_HOME_TOOLCHAIN = ("~/.local/bin", "~/.local/share/uv", "~/.cargo/bin", "~/.npm-global/bin",
                   "~/.config/uv", "~/.config/pip")

#: Single FILES the shell needs out of the human home. ``git`` reads ``~/.gitconfig`` before
#: anything else: without it every command inside the boundary died with "fatal: unknown error
#: while reading configuration files" (measured 01.12.2026), so even ``git rev-parse`` refused to
#: run. Landlock accepts a rule tied to one file, but only with EXECUTE/WRITE_FILE/READ_FILE.
_HOME_FILES = ("~/.gitconfig", "~/.gitignore_global")


def _home_toolchain_roots() -> list[tuple[str, str]]:
    """``(path, perms)`` for the interpreter/toolchain roots outside the install — narrow, named."""
    out: list[tuple[str, str]] = []
    try:
        home = os.path.realpath(str(Path.home()))
    except Exception:
        return out
    for pattern in _HOME_TOOLCHAIN:
        candidate = os.path.realpath(
            os.path.join(home, pattern.removeprefix("~/")))
        if os.path.isdir(candidate) and (candidate, "rx") not in out:
            out.append((candidate, "rx"))
    for pattern in _HOME_FILES:
        candidate = os.path.realpath(
            os.path.join(home, pattern.removeprefix("~/")))
        if os.path.isfile(candidate) and (candidate, "r") not in out:
            out.append((candidate, "r"))
    return out


#: The resolver's own configuration. ``/etc`` is already granted ``rx``, so a plain
#: ``/etc/resolv.conf`` needs nothing here; a systemd-resolved host points the file at
#: ``/run/systemd/resolve/stub-resolv.conf`` and that directory is under NO granted root.
#: Measured 02.12.2026: with port 443 open but ``resolv.conf`` unreadable, every lookup inside
#: the boundary still died with ``Name or service not known`` — the port was open and the
#: address never resolved, which is the failure the operator reads as "the network is off".
_RESOLV_CONF = "/etc/resolv.conf"


def _resolver_read_roots() -> list[tuple[str, str]]:
    """``(path, perms)`` for the REAL ``resolv.conf`` directory, ancestors ``x`` only.

    Read is what the resolver needs to learn the nameserver; the ancestors get traversal
    because Landlock ``path_beneath`` does not imply it. A file already covered by a granted
    root (``/etc`` on most hosts) yields nothing — this only widens the policy where the
    resolver actually lives outside every granted root.
    """
    try:
        real = os.path.realpath(_RESOLV_CONF)
    except OSError:
        return []
    parent = os.path.dirname(real)
    if not parent or not os.path.isfile(real):
        return []
    if any(_inside(parent, root) for root in _SYSTEM_READ):
        return []
    out: list[tuple[str, str]] = []
    for ancestor in _iter_ancestors(parent):
        if ancestor == parent:
            continue
        if not any(_inside(ancestor, root) for root in _SYSTEM_READ):
            out.append((ancestor, "x"))
    out.append((parent, "r"))
    return out


def _hermes_secret_roots() -> list[str]:
    """The install's own credential store (``<root>/secrets``), read-only.

    ``~/.gitconfig`` points its credential helper at ``secrets/git-credentials``; without the
    directory every authenticated fetch/push fails even though the config itself is readable.
    Read-only on purpose: a command may USE the stored credential, not rewrite it.
    """
    root = _hermes_install_root()
    if not root:
        return []
    candidate = os.path.join(root, "secrets")
    return [candidate] if os.path.isdir(candidate) else []


def _inside(path: str, parent: str) -> bool:
    """Whether *path* is *parent* or lives under it (both already real-pathed)."""
    path = path.rstrip("/") or "/"
    parent = parent.rstrip("/") or "/"
    return path == parent or path.startswith(parent + "/")


#: Service subdirectories of a git LINKED WORKTREE's shared repository that the COPY itself
#: writes on ``git add`` / ``git commit``. The working directory of the repository and other
#: worktrees are NOT in this set: granting the shared ``.git`` as a whole, or the repository
#: itself, would open every other copy. Named narrowly — the branch ref and reflog belong to
#: THIS copy, so only ``objects``/``refs``/``logs`` are granted, never the working tree.
_GIT_COMMON_WRITE_DIRS = ("objects", "refs", "logs")

#: Shared-repository directories the copy must EXECUTE rather than write. ``git commit`` runs
#: ``<common>/hooks/pre-commit`` — CODE that belongs to the shared repository, the same trust
#: level as the branch it is committing to. A Landlock ``rw`` root carries no EXECUTE right, so
#: without an explicit ``rx`` the commit dies on its own gate (measured 18.12.2026 in a card
#: worktree: ``fatal: cannot exec '…/.git/hooks/pre-commit': Permission denied``) — and the
#: worker, unable to skip a quality gate honestly, reported a blocked card instead of a commit.
#: Read+execute only: a confined command may RUN the repository's hook, never rewrite it.
_GIT_COMMON_EXEC_DIRS = ("hooks",)


def _git_worktree_common(workspace: Optional[str]) -> Optional[tuple[str, Optional[str]]]:
    """``(own_service_dir, shared_common_dir)`` of a git LINKED WORKTREE, or ``None``.

    A linked worktree (``git worktree add``) keeps a ``.git`` FILE — not a directory — whose
    ``gitdir:`` line names THIS copy's own service directory (the shared repo's
    ``.git/worktrees/<name>``), where ``index``, ``HEAD`` and the per-copy lock files live; a
    ``commondir`` file there names the shared repository. Read each copy's own link files, never
    guess the path. A plain repository keeps ``.git`` as a DIRECTORY inside the working tree, so
    its service files are already under the workspace's own ``rw`` root and nothing extra is
    needed; a non-git directory yields ``None`` too.
    """
    if not workspace:
        return None
    try:
        real_ws = os.path.realpath(workspace)
        link = os.path.join(real_ws, ".git")
    except OSError:
        return None
    if os.path.isdir(link):
        return None  # plain repository: .git is a directory under the workspace already
    if not os.path.isfile(link):
        return None  # not a git checkout at all
    try:
        text = open(link, encoding="utf-8", errors="surrogateescape").read(1024)
    except OSError:
        return None
    gitdir = next((line.split(":", 1)[1].strip() for line in text.splitlines()
                  if line.startswith("gitdir:")), None)
    if not gitdir:
        return None
    own_dir = gitdir if os.path.isabs(gitdir) else os.path.join(real_ws, gitdir)
    own_dir = os.path.realpath(own_dir)
    common = None
    try:
        commondir_path = os.path.join(own_dir, "commondir")
        if os.path.isfile(commondir_path):
            raw = open(commondir_path, encoding="utf-8", errors="surrogateescape").read(1024).strip()
            if raw:
                common = raw if os.path.isabs(raw) else os.path.join(own_dir, raw)
                common = os.path.realpath(common)
    except OSError:
        common = None
    return own_dir, common


def _git_worktree_write_roots(workspace: Optional[str]) -> list[str]:
    """The ``rw`` roots a git linked worktree needs EXTRA to the working tree: the copy's own
    service dir and the shared repo's object/ref/log stores.

    Without them a confined ``git add``/``git commit`` died on the shared repository's service
    files (measured 08.12.2026: ``cannot lock ref 'HEAD': …/refs/heads/<branch>.lock: Permission
    denied``). The shared WORKING tree and other worktrees stay closed: only ``objects``/
    ``refs``/``logs`` plus this copy's own ``.git/worktrees/<name>`` are granted.
    """
    resolved = _git_worktree_common(workspace)
    if resolved is None:
        return []
    own_dir, common = resolved
    roots = [own_dir]
    if common:
        for sub in _GIT_COMMON_WRITE_DIRS:
            roots.append(os.path.join(common, sub))
    return roots


def _git_worktree_exec_roots(workspace: Optional[str]) -> list[str]:
    """The ``rx`` roots a git linked worktree needs to RUN the shared repo's git hooks.

    A commit executes ``<common>/hooks/<hook>``; that directory is outside the working tree and
    outside every ``rw`` root, and ``rw`` would not carry the EXECUTE right anyway. This is the
    narrow read+execute grant for the hook directory ONLY — no write, no other part of the
    shared repository, and a plain repository (whose ``.git`` already sits under its workspace)
    yields nothing here.
    """
    resolved = _git_worktree_common(workspace)
    if resolved is None:
        return []
    _own_dir, common = resolved
    if not common:
        return []
    return [os.path.join(common, sub) for sub in _GIT_COMMON_EXEC_DIRS]


def _writable_roots(workspace: Optional[str], extra: Iterable[str] = ()) -> list[str]:
    """The ``rw`` roots for one child: its workspace, its temp dir, and any explicit extra.

    The shared temp dir is granted **unless the memory/state home lives inside it**. Landlock
    grants recursively, so ``rw`` on a temp root hands the child every file underneath — and a
    deployment that puts ``HERMES_HOME`` under ``TMPDIR`` would then expose ``memories/u/<other>``
    through the terminal, defeating the per-subject split at its strongest point. When that
    overlap exists the temp grant is dropped and the child keeps only its workspace: a command
    that needs scratch space outside it fails loudly instead of silently reading a neighbour.
    """
    roots: list[str] = []
    candidates = [workspace, *extra, tempfile.gettempdir()]
    try:
        from hermes_constants import get_hermes_home
        home = os.path.realpath(str(get_hermes_home()))
    except Exception:
        home = ""
    workspace_real = os.path.realpath(str(workspace)) if workspace else ""
    for candidate in candidates:
        if not candidate:
            continue
        try:
            real = os.path.realpath(str(candidate))
        except OSError:
            continue
        if not real.startswith("/") or real in _NEVER_RW:
            continue
        if home and real != workspace_real and _inside(home, real):
            # This root CONTAINS the memory home, so granting it recursively would expose
            # ``memories/u/<other>`` through the terminal. The workspace is the one exception:
            # confining a command to the directory it was told to work in is the point, and an
            # operator who put a workspace inside HERMES_HOME made that choice about their files.
            logger.warning(
                "acl shim: HERMES_HOME %s is inside the writable root %s; that root is NOT "
                "granted recursively (it would expose every profile's files). Commands that "
                "need scratch space should use the workspace.", home, real)
            continue
        if real not in roots:
            roots.append(real)
    # A workspace that is a git LINKED WORKTREE keeps its service files OUTSIDE the working
    # tree (in the shared repository's ``.git/worktrees/<name>`` and its objects/refs/logs), so
    # the ``rw`` on the working directory alone refuses any ``git add``/``git commit``. Add THIS
    # copy's service dirs — read from the copy's own link file, never guessed — while the shared
    # WORKING tree and other worktrees stay closed.
    for real in _git_worktree_write_roots(workspace):
        if real.startswith("/") and real not in _NEVER_RW and real not in roots:
            roots.append(real)
    return roots


def _iter_ancestors(path: str) -> Iterable[str]:
    """``/a/b/c`` -> ``/a/b/c``, ``/a/b``, ``/a`` — the directories whose traversal is needed."""
    current = path.rstrip("/")
    while current and current != "/":
        yield current
        current = os.path.dirname(current)


def build_terminal_spec(*, workspace: Optional[str] = None, extra_rw: Iterable[str] = (),
                        allow_net: Optional[Iterable[tuple[str, int]]] = None,
                        net_required: bool = False) -> spec_mod.Spec:
    """The policy for a terminal/background/`rg` child.

    ``net_required=False`` by default: refusing to run every command on a kernel without the
    network rights would take the terminal away entirely. The shim then reports ``net_enabled:
    false`` in its report and the enclosure is filesystem-only — a state the operator can see,
    not a state the system pretends about.
    """
    fs: list[tuple[str, str]] = []
    for path in _SYSTEM_READ:
        if os.path.exists(path):
            fs.append((path, "rx"))
    for path in _SYSTEM_READ_ANY:
        if os.path.exists(path):
            fs.append((path, "r"))
    for path in _SYSTEM_RW:
        if os.path.isdir(path):
            fs.append((path, "rw"))
    # The interpreter and the repo: read+execute only. A ``rw`` here would let a command
    # rewrite the very code that builds the boundary.
    for path in _code_roots():
        fs.append((path, "rx"))
    # The toolchain inside the install root: ``rg``, the bundled interpreters, plugin packages.
    # Without these every search and every bundled interpreter dies on its own binary.
    known = [p for p, _ in fs]
    for path in _hermes_infra_roots():
        if path not in known:
            fs.append((path, "rx"))
            known.append(path)
    # Interpreter/uv/PATH toolchain and login-shell rc files living in the human home. Named
    # files and directories only — the home itself stays unreadable.
    for path, perms in _home_toolchain_roots():
        if path not in known:
            fs.append((path, perms))
            known.append(path)
    # The install's git credential store, readable so an authenticated fetch works at all.
    for path in _hermes_secret_roots():
        if path not in known:
            fs.append((path, "r"))
            known.append(path)
    # The resolver configuration, when the host keeps it outside every granted root.
    for path, perms in _resolver_read_roots():
        if path not in known:
            fs.append((path, perms))
            known.append(path)
    # A card's git worktree runs the SHARED repository's hooks on commit: read+execute on that
    # one directory, ancestors traversal only. Without it ``git commit`` dies on the gate it is
    # supposed to honour (measured 18.12.2026), and ``rw`` cannot express the EXECUTE right.
    for path in _git_worktree_exec_roots(workspace):
        if path in known:
            continue
        for ancestor in _iter_ancestors(os.path.dirname(path) or "/"):
            if ancestor != "/" and ancestor not in known:
                fs.append((ancestor, "x"))
                known.append(ancestor)
        fs.append((path, "rx"))
        known.append(path)

    rw_roots = _writable_roots(workspace, [*extra_rw, *(_acl_rw_dirs() or [])])
    # The caller's OWN profile home: READ-ONLY. Its scripts (``bin/*.py``), ``phone.json`` and
    # ``SOUL.md`` are the person's own files, and a terminal refused on its own journal sends the
    # operator hunting a permissions bug that does not exist. It is ``r`` and never ``rw``: a
    # confined command writes in its WORKSPACE, never back into the profile that also holds
    # ``state.db`` and ``memories/``. ``_writable_roots`` drops this path by design (it IS the
    # memory home), so the grant is made here with its ancestors ``x`` for traversal only.
    own_home = _profile_home()
    if own_home and own_home not in rw_roots and own_home not in [p for p, _ in fs]:
        for ancestor in _iter_ancestors(os.path.dirname(own_home) or "/"):
            if ancestor not in ("/", *[p for p, _ in fs]):
                fs.append((ancestor, "x"))
        fs.append((own_home, "r"))
    for path in rw_roots:
        # ``rw`` on the workspace implies directory TRAVERSAL of its parents, which
        # ``path_beneath`` does NOT grant: without it a child cannot stat its way to the
        # workspace and every command fails with ENOENT on its own cwd. The ancestors get
        # ``x`` ONLY — traversal, not listing and not reading. Granting ``r`` here would hand
        # the child every file in every parent directory, which is how a "confined" command
        # still read a neighbouring profile's memory (measured before the fix).
        for ancestor in _iter_ancestors(os.path.dirname(path) or "/"):
            if ancestor not in ("/", *[p for p, _ in fs]):
                fs.append((ancestor, "x"))
        fs.append((path, "rw"))

    net = list(allow_net) if allow_net is not None else net_allow()
    # De-duplicate while keeping the FIRST permission seen for a path: ``rw`` from the workspace
    # must not be downgraded by a later ``rx`` for the same directory.
    seen: dict[str, str] = {}
    for path, perms in fs:
        if path not in seen or "w" in perms and "w" not in seen[path]:
            seen[path] = perms
    # A policy that opens destination ports is also a policy whose lookups must resolve: UDP DNS
    # is gated by Landlock (sendto needs a bind grant for the whole local range), so the shim
    # forces the resolver onto TCP, which the port-53 grant then carries. Setting it only when
    # ports are open keeps the boundary honest — a net-deny child keeps the default resolver.
    dns_tcp = any(kind == "connect" for kind, _port in net)
    return spec_mod.build([(p, perm) for p, perm in seen.items()],
                          net_mode="deny", net_required=net_required, net=net, dns_tcp=dns_tcp)


def write_spec(spec: spec_mod.Spec, directory: Optional[str] = None) -> str:
    """Write the spec to a per-call file; the shim reads it before execve."""
    if directory:
        target = Path(directory) / "acl-spec.txt"
    else:
        fd, name = tempfile.mkstemp(prefix="hermes-acl-spec-", suffix=".txt")
        os.close(fd)
        target = Path(name)
    spec_mod.write(spec, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return str(target)


def wrap_argv(argv: list[str], *, workspace: Optional[str] = None,
              extra_rw: Iterable[str] = (), spec_dir: Optional[str] = None,
              spec_out: Optional[list] = None) -> list[str]:
    """Prepend the shim to *argv*, or return it untouched when ``acl.enabled=false``.

    Called from the argv builders of the terminal paths. Returning the SAME list object when the
    boundary is off is deliberate: callers compare argv for equality (tests, systemd wrappers),
    and "no change" has to be literally no change. ``spec_out`` (optional list) receives the
    spec path, so a caller can name the policy when the command is refused (:func:`denial_hint`).
    """
    if not acl_enabled():
        return argv
    try:
        from hermes_acl import native
        spec = build_terminal_spec(workspace=workspace, extra_rw=extra_rw)
        spec_path = write_spec(spec, spec_dir)
        if spec_out is not None:
            spec_out.append(spec_path)
        return [*native.shim_argv(spec_path), *argv]
    except Exception:
        # Fail CLOSED only where the operator asked for the boundary; a policy that cannot be
        # built must not silently run the command unconfined.
        logger.exception("acl shim: could not build the policy; refusing to run unconfined")
        raise


#: What a confined child leaves behind when the kernel refused it: the shell tool's own wording
#: (English and the Russian locale), a bare ``EACCES``, or Python's ``PermissionError``.
_DENIAL_MARKERS = (
    "Permission denied", "Operation not permitted", "Отказано в доступе",
    "PermissionError", "EACCES",
)
#: A path the child wrote in quotes (Python's ``PermissionError``, most GNU tools): exact.
_QUOTED_PATH_RE = re.compile(r"['\"`](/[^'\"`\n]+)['\"`]")
#: Any absolute token in the line; the first one is often the PROGRAM, not the refused path.
_AT_ABSOLUTE_RE = re.compile(r"(?<![\w/])(/[^\s:'\"]+)")
#: ``<program>: rest`` — the leading token names the program that hit the wall, not the wall.
_PROGRAM_PREFIX_RE = re.compile(r"^\s*(?P<prog>[^\s:]+):\s+")

#: Login-shell startup files. ``bash -lic`` sources them before running the command; when the
#: boundary hides them bash prints one warning per file and then runs the command anyway. Naming
#: the policy for those lines is a false alarm — measured 01.12.2026: a plain ``pytest`` run
#: reported "hermes_acl: /usr/bin/bash вне политики" although bash executed and only ``~/.profile``
#: was refused. The parser must not blame the boundary for a cosmetic startup warning.
_RC_FILE_RE = re.compile(r"/\.(?:profile|bashrc|bash_profile|bash_login|bash_logout|zshrc|"
                         r"zshenv|zprofile|zlogin|kshrc)$")


def _refused_path(line: str) -> Optional[str]:
    """The path the child was refused, or ``None`` when the line only names the program.

    A denial line usually reads ``<program>: <path>: <reason>``, and when the program was invoked
    by its full path (``/bin/cat``, ``/bin/bash``) a naive "first absolute token" answers with the
    PROGRAM — the operator is sent to the tool instead of the wall (defect D1). So: a quoted path
    is exact and wins; otherwise the LAST absolute token is the refused one and the leading
    program token is dropped; if nothing but the program is left, no path is claimed.
    """
    quoted = _QUOTED_PATH_RE.findall(line)
    if quoted:
        return quoted[-1]
    program = _PROGRAM_PREFIX_RE.match(line)
    tokens = _AT_ABSOLUTE_RE.findall(line)
    if program is not None:
        tokens = [t for t in tokens if t != program.group("prog")]
    return tokens[-1] if tokens else None


def denial_hint(output: str, spec_path: Optional[str]) -> Optional[str]:
    """A policy-naming line for a refused command, or ``None`` when *output* has no denial.

    A confined child cannot say WHY: the kernel hands it ``EACCES`` and the tool prints
    ``Permission denied``. The operator then cannot tell a broken path from the access boundary,
    and the natural reaction is to hunt a permissions bug that does not exist. This turns the raw
    denial into one line naming the switch and the spec file the boundary was built from — the
    answer to "what do I look at next". Exit codes are never touched.

    The caller passes only a FAILED result (see ``LocalEnvironment._wait_for_process``): a
    successful command that merely prints the words "Permission denied" gets no hint (D4).
    """
    if not spec_path or not output:
        return None
    for line in output.splitlines():
        if not any(marker in line for marker in _DENIAL_MARKERS):
            continue
        where = _refused_path(line)
        if where is not None and _RC_FILE_RE.search(where):
            # A startup-file warning, not the reason a command failed.
            continue
        named = f"{where} вне политики" if where else "путь вне политики"
        return f"hermes_acl: {named} (acl.enabled=true, spec={spec_path})"
    return None


def describe() -> dict[str, Any]:
    """Report facts: switch state, policy shape, shim implementation, kernel capability."""
    from hermes_acl import landlock, native
    return {
        "enabled": acl_enabled(),
        "net_allow": net_allow(),
        "impl": native.shim_impl() if acl_enabled() else None,
        "kernel": landlock.summary(),
    }
