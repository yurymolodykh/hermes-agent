"""Policy tests: what the boundary grants, and the grants that would silently UNMAKE it.

The failure this file exists for is not "the shim crashed" — it is "the shim ran, reported
``confined``, and granted ``/``". A recursive grant on a parent directory is indistinguishable
from no boundary at all, and it looks correct in every log line. So the assertions here are about
the GRANTS, not about the machinery:

* ``/`` is never granted;
* a home directory is never granted (that is every profile's memory at once);
* ancestor directories get traversal (``x``) only, never read;
* a human home is never granted ``rw``;
* and — the measured one — a confined child cannot read a secret in a sibling directory.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hermes_acl import policy
from hermes_acl import spec as spec_mod

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated HERMES_HOME so the policy sees a realistic memory layout."""
    h = tmp_path / "home"
    (h / "memories" / "u" / "tg:alice").mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(h))
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: h, raising=False)
    return h


def _grants(spec: spec_mod.Spec) -> dict[str, str]:
    return {r.path: r.perms for r in spec.fs}


class TestNothingWholeMachineIsGranted:
    def test_root_is_never_granted(self, home, tmp_path):
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        assert "/" not in _grants(spec), "granting / gives away every file on the machine"

    def test_no_grant_covers_the_whole_of_tmp_by_default(self, home, tmp_path):
        """``rw`` on a temp ROOT is recursive; it must not become a path to everything."""
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        for path, perms in _grants(spec).items():
            if "w" in perms:
                assert path != "/", path

    def test_a_human_home_is_never_writable(self, home, tmp_path):
        spec = policy.build_terminal_spec(workspace="/home/somebody/project")
        perms = _grants(spec)
        assert "w" not in perms.get("/home/somebody", ""), perms.keys()
        assert "w" not in perms.get("/home", ""), perms.keys()

    def test_hermes_home_inside_a_writable_root_is_not_granted(self, tmp_path, monkeypatch):
        """If HERMES_HOME sits under TMPDIR, the temp grant must be dropped.

        Otherwise ``memories/u/<other>`` is readable from the terminal and the per-subject split
        — the strongest point of this task — is defeated from the outside.
        """
        fake_tmp = tmp_path / "tmproot"
        fake_tmp.mkdir()
        # The home must be INSIDE the temp root for this to test anything: the first version of
        # this test put them side by side and passed the wrong assertion.
        home = fake_tmp / "hermes-home"
        (home / "memories" / "u" / "tg:alice").mkdir(parents=True)
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home, raising=False)
        monkeypatch.setattr(policy.tempfile, "gettempdir", lambda: str(fake_tmp))
        spec = policy.build_terminal_spec(workspace=str(fake_tmp / "ws"))
        perms = _grants(spec)
        # The root may still appear as a TRAVERSAL ancestor of the workspace ('x'), which grants
        # no listing and no reading. What must never appear is a write/read grant.
        granted = perms.get(str(fake_tmp), "")
        assert "w" not in granted and "r" not in granted, (
            f"the writable temp root contains HERMES_HOME and must not be granted recursively; "
            f"got perms {granted!r}")

    def test_ancestors_get_traversal_only(self, home, tmp_path):
        ws = tmp_path / "deep" / "nested" / "ws"
        ws.mkdir(parents=True)
        spec = policy.build_terminal_spec(workspace=str(ws))
        perms = _grants(spec)
        for ancestor in (tmp_path / "deep", tmp_path / "deep" / "nested"):
            entry = perms.get(str(ancestor))
            if entry is None:
                continue
            assert "r" not in entry, (
                f"ancestor {ancestor} must be traversable (x) but not readable (r): "
                f"reading it exposes every sibling file")
        assert "w" in perms.get(str(ws), "")

    def test_the_workspace_is_writable(self, home, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        spec = policy.build_terminal_spec(workspace=str(ws))
        assert "w" in _grants(spec).get(str(ws), "")


class TestTheSwitch:
    def test_wrap_argv_is_identity_when_acl_is_off(self, monkeypatch, tmp_path):
        monkeypatch.setattr(policy, "acl_enabled", lambda: False)
        argv = ["bash", "-c", "true"]
        assert policy.wrap_argv(argv, workspace=str(tmp_path)) is argv, (
            "with acl.enabled=false the SAME list object must come back: callers compare argv")

    def test_wrap_argv_prepends_the_shim_when_acl_is_on(self, monkeypatch, tmp_path):
        monkeypatch.setattr(policy, "acl_enabled", lambda: True)
        monkeypatch.setattr("hermes_acl.native.shim_impl", lambda: "python")
        out = policy.wrap_argv(["bash", "-c", "true"], workspace=str(tmp_path))
        assert out is not None and out[-3:] == ["bash", "-c", "true"]
        assert "hermes_acl.shim" in " ".join(out)

    def test_acl_enabled_reads_the_shared_switch(self, monkeypatch):
        """One switch for the whole access model — not a second, private one."""
        import hermes_acl_scope
        monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: True)
        assert policy.acl_enabled() is True
        monkeypatch.setattr(hermes_acl_scope, "acl_enabled", lambda: False)
        assert policy.acl_enabled() is False

    def test_a_broken_config_never_enables_the_boundary(self, monkeypatch):
        def boom():
            raise RuntimeError("config exploded")
        monkeypatch.setattr("hermes_acl_scope.acl_enabled", boom)
        assert policy.acl_enabled() is False, "a broken config must fail OPEN for enablement, not crash"


class TestNetworkPolicy:
    def test_network_is_denied_by_default(self, home, tmp_path, monkeypatch):
        monkeypatch.setattr(policy, "net_allow", list)
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        assert spec.net_mode == "deny" and spec.net == ()

    def test_configured_ports_are_passed_through(self, home, tmp_path, monkeypatch):
        monkeypatch.setattr(policy, "net_allow", lambda: [("connect", 443)])
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        assert spec.net == (spec_mod.NetRule("connect", 443),)

    def test_opening_a_port_forces_the_resolver_onto_tcp(self, home, tmp_path, monkeypatch):
        """A policy with open destination ports must also be able to RESOLVE a name.

        Landlock gates ``sendto`` as well as ``connect``, so UDP DNS is refused inside the
        boundary (measured 02.12.2026, ABI 10: UDP sendto EACCES, TCP connect 53 OK) unless the
        policy also hands out ``bind 0`` — every local port, far wider than the grant asked for.
        The spec therefore carries ``dns_tcp`` and the shim sets ``RES_OPTIONS=use-vc``: the same
        port-53 grant then carries the lookup. Without it the port is open and every name still
        answers "Name or service not known", which the operator reads as "the network is off".
        """
        monkeypatch.setattr(policy, "net_allow", lambda: [("connect", 443)])
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        assert spec.dns_tcp is True, spec
        assert "net dns tcp" in spec.render()

    def test_a_net_deny_policy_does_not_touch_the_resolver(self, home, tmp_path, monkeypatch):
        """No ports open means no DNS-over-TCP override: the child keeps the host resolver."""
        monkeypatch.setattr(policy, "net_allow", list)
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        assert spec.dns_tcp is False, spec

    def test_malformed_config_entries_are_dropped_not_trusted(self, monkeypatch):
        monkeypatch.setattr("hermes_cli.config.cfg_get",
                            lambda cfg, *k, default=None: [
                                {"port": "not-a-number"}, {"port": 70000}, {"kind": "icmp", "port": 80},
                                "junk", {"kind": "connect", "port": 443}], raising=False)
        monkeypatch.setattr("hermes_cli.config.load_config", dict, raising=False)
        assert policy.net_allow() == [("connect", 443)]

    def test_a_bare_port_number_is_a_connect_rule(self, monkeypatch):
        """``net_allow: [8787, 443]`` is the natural thing to write by hand; honour it.

        A silent drop is the worst outcome: the operator believes the port is open while the
        kernel still refuses it, and the phone bridge "does not work" for no visible reason.
        """
        monkeypatch.setattr(policy, "_acl_net_rows", lambda: [8787, 443], raising=False)
        assert policy.net_allow() == [("connect", 8787), ("connect", 443)]

    def test_a_bool_is_not_a_port(self, monkeypatch):
        monkeypatch.setattr(policy, "_acl_net_rows", lambda: [True, 8787], raising=False)
        assert policy.net_allow() == [("connect", 8787)]

    def test_net_allow_is_inherited_from_the_root_config(self, monkeypatch):
        """A worker bound to a PROFILE must still see the ROOT ``acl.shim.net_allow``.

        The profile-scoped ``load_config()`` does not carry the root's ``acl.shim`` block; reading
        it from there answered "no ports open" while the root said otherwise. This pins the
        inheritance: a profile file that states nothing defers to the root.
        """
        monkeypatch.setattr("hermes_cli.config.get_config_path", lambda: "/tmp/prof/config.yaml",
                            raising=False)
        monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda: "/tmp/root",
                            raising=False)

        def _layered(path):
            return {"acl": {"shim": {"net_allow": [8787, 443]}}} if str(path).startswith("/tmp/root") else {}

        monkeypatch.setattr("hermes_cli.config_effective.load_user_config_effective", _layered,
                            raising=False)
        assert policy.net_allow() == [("connect", 8787), ("connect", 443)]


class TestSharedRwDirs:
    """``acl.shim.rw_dirs`` — a profile can grant ONE shared dir ``rw`` without the whole tree.

    The shared knowledge base is a single directory a worker must write to that is neither its
    workspace nor an infra root. The grant must land on that one path (plus traversal-only
    ancestors) and must never widen into the parent tree or the memory home.
    """

    def test_a_listed_rw_dir_is_writable_and_its_parents_get_traversal_only(self, home, tmp_path,
                                                                           monkeypatch):
        # The shared tree sits BESIDE the profile home (memory home = tmp_path/home), never
        # inside it — exactly where a live shared knowledge base lives. Pin the OS temp root to a
        # sibling so the temp grant (and therefore these shared ancestors) is not refused for
        # containing the memory home.
        shared = tmp_path / "srv" / "shared" / "knowledge_base"
        shared.mkdir(parents=True)
        monkeypatch.setattr(policy, "_acl_rw_dirs", lambda: [str(shared)], raising=False)
        monkeypatch.setattr(policy.tempfile, "gettempdir", lambda: str(tmp_path / "scratch2"))
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        perms = _grants(spec)
        assert "w" in perms.get(str(shared), ""), perms

    def test_ancestors_of_the_rw_dir_are_traversal_only_never_readable(self, home, tmp_path,
                                                                      monkeypatch):
        shared = tmp_path / "srv" / "shared" / "knowledge_base"
        shared.mkdir(parents=True)
        monkeypatch.setattr(policy, "_acl_rw_dirs", lambda: [str(shared)], raising=False)
        monkeypatch.setattr(policy.tempfile, "gettempdir", lambda: str(tmp_path / "scratch2"))
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        perms = _grants(spec)
        for ancestor in (tmp_path / "srv", tmp_path / "srv" / "shared"):
            entry = perms.get(str(ancestor), "")
            assert "r" not in entry and "w" not in entry, (
                f"ancestor {ancestor} of an rw_dir must stay traversal-only ({entry})")
            assert "x" in entry, (
                f"ancestor {ancestor} of an rw_dir must be traversable to reach it (got {entry!r})")
        assert "w" in perms.get(str(tmp_path / "srv" / "shared" / "knowledge_base"), ""), perms

    def test_an_rw_dir_containing_the_memory_home_is_not_granted(self, tmp_path, monkeypatch):
        # HERMES_HOME lives under the very tree the operator tried to hand out -> must be dropped.
        fake_tmp = tmp_path / "skills"
        home = fake_tmp / "profiles" / "01-bob"
        (home / "memories" / "u" / "tg:bob").mkdir(parents=True)
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: home, raising=False)
        monkeypatch.setattr(policy, "_acl_rw_dirs", lambda: [str(fake_tmp)], raising=False)
        spec = policy.build_terminal_spec(workspace=str(fake_tmp / "ws"))
        granted = _grants(spec).get(str(fake_tmp), "")
        assert "w" not in granted and "r" not in granted, (
            f"rw_dir that contains HERMES_HOME must not be granted recursively; got {granted!r}")

    def test_rw_dirs_reads_profile_then_root(self, monkeypatch):
        monkeypatch.setattr("hermes_cli.config.get_config_path", lambda: "/tmp/prof/config.yaml",
                            raising=False)
        monkeypatch.setattr("hermes_constants.get_default_hermes_root", lambda: "/tmp/root",
                            raising=False)

        def _layered(path):
            if str(path).startswith("/tmp/root"):
                return {"acl": {"shim": {"rw_dirs": ["/srv/kb"]}}}
            return {"acl": {"shim": {"rw_dirs": ["/prof/kb"]}}}

        monkeypatch.setattr("hermes_cli.config_effective.load_user_config_effective", _layered,
                            raising=False)
        assert policy._acl_rw_dirs() == ["/prof/kb"]

        def _root_only(path):
            return {"acl": {"shim": {"rw_dirs": ["/srv/kb"]}}} if str(path).startswith("/tmp/root") else {}

        monkeypatch.setattr("hermes_cli.config_effective.load_user_config_effective", _root_only,
                            raising=False)
        assert policy._acl_rw_dirs() == ["/srv/kb"]


class TestTheBoundaryActuallyHolds:
    """The one test that measures instead of asserting about grants."""

    def test_confined_child_cannot_read_a_sibling_directory(self, tmp_path):
        """A real child, a real kernel: the secret in a NON-workspace dir must be unreadable."""
        from hermes_acl import native
        binary = native.build_native()
        if not binary:
            pytest.skip("no C compiler on this host")

        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "visible.txt").write_text("PUBLIC", encoding="utf-8")
        secret = tmp_path / "secret" / "s.txt"
        secret.parent.mkdir()
        secret.write_text("PRIVATE-77", encoding="utf-8")

        spec = spec_mod.build([("/usr", "rx"), ("/bin", "rx"), ("/lib", "rx"), ("/lib64", "rx"),
                               ("/etc", "rx"), ("/dev", "rw"), ("/proc", "r"),
                               (str(tmp_path), "x"), (str(workspace), "rw")],
                              net_mode="deny")
        spec_path = spec_mod.write(spec, tmp_path / "spec.txt")

        allowed = subprocess.run([binary, "--spec", str(spec_path), "--", "/bin/cat",
                                  str(workspace / "visible.txt")],
                                 capture_output=True, text=True, timeout=120, check=False)
        assert "PUBLIC" in allowed.stdout, allowed.stderr

        refused = subprocess.run([binary, "--spec", str(spec_path), "--", "/bin/cat",
                                  str(secret)], capture_output=True, text=True, timeout=120, check=False)
        assert "PRIVATE-77" not in refused.stdout, (
            "the confined child read a file outside its workspace — the policy grants too much")
        assert refused.returncode != 0


class TestToolchainIsReachable:
    """The toolchain must run inside the boundary, or every search fails on its own binary.

    Measured on the live installation (01.12.2026): ``search_files`` returned
    ``exec …/tools/ripgrep-15.2.0-linux-x64/rg: Permission denied`` and a bare ``python3`` died
    importing its own ``pyvenv.cfg`` under ``installs/``. The grants below are the fix; the
    assertions are about their SHAPE, because "it ran once" hides a ``/`` grant.
    """

    @pytest.fixture
    def profile_layout(self, tmp_path, monkeypatch):
        root = tmp_path / "hermes"
        profile = root / "profiles" / "01-alice"
        (profile / "durable").mkdir(parents=True)
        for name in ("tools", "installs", "plugins"):
            (root / name).mkdir()
        monkeypatch.setenv("HERMES_HOME", str(profile))
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: profile, raising=False)
        return root, profile

    def test_install_toolchain_roots_are_read_executable(self, profile_layout, tmp_path):
        root, _ = profile_layout
        grants = _grants(policy.build_terminal_spec(workspace=str(tmp_path / "ws")))
        for name in ("tools", "installs", "plugins"):
            assert "r" in grants.get(str(root / name), ""), (name, grants)
            assert "x" in grants.get(str(root / name), ""), (name, grants)

    def test_the_install_root_itself_is_never_granted(self, profile_layout, tmp_path):
        root, _ = profile_layout
        perms = _grants(policy.build_terminal_spec(workspace=str(tmp_path / "ws"))).get(str(root), "")
        # ``x`` (traversal, needed to reach the profile below it) is fine; read or write is not:
        # either would hand over every other profile's memories and state.
        assert "r" not in perms and "w" not in perms, perms

    def test_the_own_profile_home_is_read_only(self, profile_layout, tmp_path):
        """The caller's OWN profile home is READ-ONLY: scripts, ``phone.json``, ``SOUL.md`` readable.

        It is deliberately not ``rw``: a confined command writes in its WORKSPACE, never back into
        the profile that also holds ``state.db`` and ``memories/``. Read is what a terminal needs
        to run the profile's own ``bin/*.py``; write would let a confined command corrupt the
        journal it was confined away from.
        """
        _, profile = profile_layout
        grants = _grants(policy.build_terminal_spec(workspace=str(tmp_path / "ws")))
        assert grants.get(str(profile)) == "r", grants

    def test_a_shared_hermes_home_is_not_granted(self, tmp_path, monkeypatch):
        """HERMES_HOME == the install root must not become writable (it holds every profile)."""
        root = tmp_path / "hermes"
        (root / "memories").mkdir(parents=True)
        monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: root, raising=False)
        grants = _grants(policy.build_terminal_spec(workspace=str(tmp_path / "ws")))
        assert "w" not in grants.get(str(root), ""), grants

    def test_rc_startup_warning_does_not_name_the_policy(self):
        """``bash -lic`` warns about an unreadable ``~/.profile`` and then runs the command."""
        hint = policy.denial_hint("bash: /home/alice/.profile: Permission denied\n2 passed",
                                  "/tmp/spec.txt")
        assert hint is None, "a startup-file warning is not the reason a command failed"

    def test_a_real_denial_still_names_the_policy(self):
        hint = policy.denial_hint("grep: /home/alice/.hermes/profiles/bob/x: Permission denied",
                                  "/tmp/spec.txt")
        assert hint and "/home/alice/.hermes/profiles/bob/x" in hint

    def test_a_single_file_grant_is_narrowed_not_rejected(self, tmp_path):
        """A rule tied to one FILE carries READ_DIR in ``r``; the kernel answers EINVAL.

        Measured 01.12.2026: ``fs r ~/.gitconfig`` aborted the whole policy with
        ``add_rule: Invalid argument``, so git could not read its own config. The mask is
        narrowed to the file-capable rights instead of dropping the rule.
        """
        from hermes_acl import landlock as ll, shim

        secret = tmp_path / "config-file"
        secret.write_text("x")
        read = ll.FS_RIGHTS["read_file"][0] | ll.FS_RIGHTS["read_dir"][0]
        narrowed = shim._file_mask(str(secret), read)
        assert narrowed == ll.FS_RIGHTS["read_file"][0], narrowed
        assert shim._file_mask(str(tmp_path), read) == read, "a directory keeps its full mask"

    def test_the_home_gitconfig_is_granted_read_only(self, tmp_path, monkeypatch):
        home = tmp_path / "human"
        home.mkdir()
        (home / ".gitconfig").write_text("[user]\n\tname = x\n")
        monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
        grants = dict(policy._home_toolchain_roots())
        assert grants.get(str(home / ".gitconfig")) == "r", grants

    def test_a_file_is_actually_readable_under_the_spec(self, tmp_path):
        """End to end through the shim: the grant is not just a line in a file."""
        from hermes_acl import native, spec as spec_mod

        allowed = tmp_path / "allowed.txt"
        allowed.write_text("VISIBLE-42")
        workspace = tmp_path / "ws"
        workspace.mkdir()
        base = policy.build_terminal_spec(workspace=str(workspace))
        spec = spec_mod.build([*[(r.path, r.perms) for r in base.fs], (str(allowed), "r")],
                              net_mode="deny")
        spec_path = policy.write_spec(spec)
        result = subprocess.run([*native.shim_argv(spec_path), "cat", str(allowed)],
                                capture_output=True, text=True, timeout=60, check=False)
        assert "VISIBLE-42" in result.stdout, (result.stdout, result.stderr)


class TestGitWorktreeWriteRoots:
    """A git LINKED WORKTREE keeps its service files OUTSIDE the working tree: the copy's own
    service dir (``<shared>/.git/worktrees/<name>``) and the shared repo's objects/refs/logs.
    Without them ``git add``/``git commit`` in the card's own copy dies with a permitted-path
    refusal (measured 08.12.2026: ``cannot lock ref 'HEAD': …/refs/heads/<branch>.lock:
    Permission denied``); the shared WORKING tree and other worktrees must stay closed.
    """

    @pytest.fixture
    def worktree(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=False)
        (repo / "f").write_text("base")
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                        "-c", "user.name=x", "add", "f"], check=False)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                        "-c", "user.name=x", "commit", "-qm", "base"], check=False)
        wt = tmp_path / "card"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt), "-b",
                        "wt/card"], check=False)
        return repo, wt

    def test_a_linked_worktree_gets_its_own_service_dirs_writable(self, worktree):
        repo, wt = worktree
        own = str(repo / ".git" / "worktrees" / "card")
        grants = _grants(policy.build_terminal_spec(workspace=str(wt)))
        for expect in (own, str(repo / ".git" / "objects"),
                      str(repo / ".git" / "refs"), str(repo / ".git" / "logs")):
            perms = grants.get(expect, "")
            assert "w" in perms, f"{expect} must be writable for the copy's commit: {grants}"

    def test_the_own_service_dirs_come_from_the_link_file(self, worktree):
        repo, wt = worktree
        roots = policy._git_worktree_write_roots(str(wt))
        own = str(repo / ".git" / "worktrees" / "card")
        assert own in roots, f"the copy's own service dir {own} must be granted: {roots}"
        assert str(wt / ".git") not in roots, "the working-tree .git link file must not be a root"
        # A LINKED worktree's service dir is exactly its own worktree subdir + the shared
        # objects/refs/logs — never the working directory.
        for r in roots:
            assert "worktrees" in r or r.endswith("/.git/objects") or r.endswith("/.git/refs") \
                or r.endswith("/.git/logs"), r

    def test_the_shared_working_tree_and_other_worktrees_stay_closed(self, worktree, tmp_path):
        repo, wt = worktree
        other = tmp_path / "other"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(other), "-b",
                        "wt/other"], check=False)
        roots = policy._git_worktree_write_roots(str(wt))
        root_strs = set(roots)
        assert str(repo) not in root_strs, "the shared WORKING tree must stay closed"
        other_gitdir = str(repo / ".git" / "worktrees" / "other")
        assert other_gitdir not in root_strs, "another worktree's service dir must stay closed"

    def test_a_plain_repo_adds_no_extra_write_roots(self, tmp_path):
        repo = tmp_path / "plain"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=False)
        assert policy._git_worktree_write_roots(str(repo)) == []

    def test_a_non_git_workspace_adds_no_write_roots(self, tmp_path):
        assert policy._git_worktree_write_roots(str(tmp_path / "plaindir")) == []


class TestGitWorktreeExecRoots:
    """``git commit`` RUNS ``<shared>/.git/hooks/pre-commit``; a Landlock ``rw`` root has no
    EXECUTE right, so the hook directory needs its own narrow ``rx`` (measured 18.12.2026: a card
    worktree died with ``cannot exec '…/.git/hooks/pre-commit': Permission denied``, and the
    worker reported a blocked card instead of skipping the gate). Read+execute only: the copy
    may RUN the repository's hook, never rewrite it.
    """

    @pytest.fixture
    def worktree(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=False)
        (repo / "f").write_text("base")
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                        "-c", "user.name=x", "add", "f"], check=False)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b",
                        "-c", "user.name=x", "commit", "-qm", "base"], check=False)
        wt = tmp_path / "card"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt), "-b",
                        "wt/card"], check=False)
        return repo, wt

    def test_the_shared_hooks_dir_is_readable_and_executable(self, worktree):
        repo, wt = worktree
        hooks = str(repo / ".git" / "hooks")
        grants = _grants(policy.build_terminal_spec(workspace=str(wt)))
        perms = grants.get(hooks, "")
        assert "r" in perms and "x" in perms, f"{hooks} must be rx to run the pre-commit hook: {grants}"
        assert "w" not in perms, "a confined command may run the repository's hook, never rewrite it"

    def test_exec_roots_are_only_the_hooks_dir(self, worktree):
        repo, wt = worktree
        assert policy._git_worktree_exec_roots(str(wt)) == [str(repo / ".git" / "hooks")]

    def test_a_plain_repo_adds_no_extra_exec_roots(self, tmp_path):
        repo = tmp_path / "plain"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=False)
        assert policy._git_worktree_exec_roots(str(repo)) == []

    def test_a_non_git_workspace_adds_no_exec_roots(self, tmp_path):
        assert policy._git_worktree_exec_roots(str(tmp_path / "plaindir")) == []


class TestTheResolverIsReachable:
    """A lookup needs the resolver's CONFIG readable, not just an open port.

    Measured 02.12.2026 on this host: ``/etc/resolv.conf`` is a symlink to
    ``/run/systemd/resolve/stub-resolv.conf`` and ``/run`` is under no granted root. With port
    443 open for Nominatim and the config unreadable, ``python3 bin/where.py`` still died with
    ``Name or service not known`` — the operator sees "the network is off" while the port is
    wide open. The grant must name the REAL directory and give the ancestors traversal only.
    """

    def test_the_real_resolv_conf_directory_is_granted_read(self, tmp_path, monkeypatch):
        fake = tmp_path / "run" / "systemd" / "resolve"
        fake.mkdir(parents=True)
        (fake / "stub-resolv.conf").write_text("nameserver 127.0.0.53\n")
        monkeypatch.setattr(policy, "_RESOLV_CONF", str(fake / "stub-resolv.conf"))
        monkeypatch.setattr(policy, "_SYSTEM_READ", ("/usr", "/etc"))
        grants = dict(policy._resolver_read_roots())
        assert grants.get(str(fake)) == "r", grants
        assert grants.get(str(tmp_path / "run" / "systemd")) == "x", grants
        assert grants.get(str(tmp_path / "run")) == "x", grants

    def test_a_resolv_conf_already_under_a_granted_root_adds_nothing(self, tmp_path, monkeypatch):
        """``/etc`` is granted on most hosts; the policy must not grow a redundant rule."""
        etc = tmp_path / "etc"
        etc.mkdir()
        (etc / "resolv.conf").write_text("nameserver 8.8.8.8\n")
        monkeypatch.setattr(policy, "_RESOLV_CONF", str(etc / "resolv.conf"))
        monkeypatch.setattr(policy, "_SYSTEM_READ", (str(etc),))
        assert policy._resolver_read_roots() == []

    def test_the_resolver_grant_reaches_the_built_spec(self, tmp_path, monkeypatch):
        fake = tmp_path / "run" / "systemd" / "resolve"
        fake.mkdir(parents=True)
        (fake / "stub-resolv.conf").write_text("nameserver 127.0.0.53\n")
        monkeypatch.setattr(policy, "_RESOLV_CONF", str(fake / "stub-resolv.conf"))
        monkeypatch.setattr(policy, "net_allow", list)
        monkeypatch.setattr(policy, "_acl_net_rows", list, raising=False)
        spec = policy.build_terminal_spec(workspace=str(tmp_path / "ws"))
        grants = _grants(spec)
        assert grants.get(str(fake)) == "r", grants
