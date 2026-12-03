"""Tests for tools/terminal_hints.py — output-pattern failure hints."""

from unittest.mock import patch as mock_patch


from tools.terminal_hints import annotate_failure, annotate_masked_success


class TestAnnotateFailureBasics:
    def test_success_never_annotated(self):
        assert annotate_failure("python x.py", 0, "python: command not found") is None

    def test_empty_output_falls_to_exit_code_tier(self):
        assert "126" in annotate_failure("./run.sh", 126, "")
        assert "SIGKILL" in annotate_failure("big_job", 137, "")
        assert "timeout" in annotate_failure("sleep 999", 124, "")

    def test_unknown_failure_returns_none(self):
        assert annotate_failure("./x", 1, "some unrecognized error") is None

    def test_only_first_matching_hint(self):
        out = 'CONFLICT (content): Merge conflict in a.py\npython: command not found'
        hint = annotate_failure("git merge x && python t.py", 1, out)
        assert "conflict" in hint.lower()
        assert "python3" not in hint


class TestGhUnknownJsonField:
    def test_field_name_extracted(self):
        out = 'Unknown JSON field: "authorAssociation"\nAvailable fields:\n  additions\n  author'
        hint = annotate_failure("gh pr view 1 --json authorAssociation", 1, out)
        assert "authorAssociation" in hint


class TestCommandNotFound:
    def test_bare_python_gets_python3_hint(self):
        out = "/usr/bin/bash: line 1: python: command not found"
        hint = annotate_failure("python x.py", 127, out)
        assert "python3" in hint

    def test_bare_pip_gets_pip3_hint(self):
        out = "bash: pip: command not found"
        hint = annotate_failure("pip install x", 127, out)
        assert "pip3" in hint or "-m pip" in hint

    def test_generic_command(self):
        out = "bash: line 3: shellcheck: command not found"
        hint = annotate_failure("shellcheck s.sh", 127, out)
        assert "shellcheck" in hint


class TestModuleNotFound:
    def test_module_named(self):
        out = ("Traceback (most recent call last):\n  File \"x.py\", line 1\n"
               "ModuleNotFoundError: No module named 'requests'")
        hint = annotate_failure("python3 x.py", 1, out)
        assert "requests" in hint

    def test_dotted_module(self):
        out = "ImportError: No module named 'hermes_cli.main'"
        hint = annotate_failure("python3 -m hermes_cli.main", 1, out)
        assert "hermes_cli" in hint


class TestGitShapes:

    def test_branch_already_exists(self):
        out = "fatal: a branch named 'fix/x' already exists"
        hint = annotate_failure("git checkout -b fix/x", 128, out)
        assert "fix/x" in hint

    def test_rate_limit(self):
        out = "GraphQL: API rate limit already exceeded for user ID 1."
        hint = annotate_failure("gh pr list", 1, out)
        assert "rate limit" in hint.lower()


class TestPermissionDenied:
    def test_permission_denied(self):
        hint = annotate_failure("touch /etc/x", 1, "touch: cannot touch '/etc/x': Permission denied")
        assert "Permission denied" in hint


class TestAclBoundaryHint:
    """The access boundary must name ITSELF on a denial; with acl off, nothing changes.

    Round 4: an own path refused because of its MODE (``chmod 000``) is ordinary filesystem
    rights — ownership alone must never be turned into "this is not filesystem rights".

    Round 3 (review acceptance, both directions):
      1. speak when it must — a real boundary denial next to an rc-file warning still hints;
      2. never lie — an other-owner path (``/root``-like) is NOT called "not filesystem rights";
      3. name the refused path when the line carries one;
      4. acl off => silence on every input;
      5. the mixed "rc warning + real denial" input is the case that used to be swallowed.
    """

    def _with_acl(self, monkeypatch, *, enabled=True, net=()):
        from hermes_acl import policy, spec as spec_mod
        spec = spec_mod.build([("/home/u/ws", "rw"), ("/tmp", "rw"), ("/usr", "rx")],
                              net_mode="deny", net=net)
        monkeypatch.setattr(policy, "acl_enabled", lambda: enabled)
        monkeypatch.setattr(policy, "build_terminal_spec", lambda **kwargs: spec)

    def _owned_by(self, monkeypatch, uid, mode=None):
        """Pretend every path is owned by *uid*, mode *mode*, and the current user is 1001."""
        from tools import terminal_hints

        class _St:
            st_uid = uid
            st_gid = uid

        if mode is not None:
            _St.st_mode = mode

        monkeypatch.setattr(terminal_hints, "_acl_stat", lambda path: _St())
        monkeypatch.setattr(terminal_hints.os, "geteuid", lambda: 1001, raising=False)
        monkeypatch.setattr(terminal_hints.os, "getgroups", lambda: [], raising=False)

    def test_acl_on_denial_names_the_policy(self, monkeypatch):
        self._with_acl(monkeypatch)
        self._owned_by(monkeypatch, 1001, mode=0o644)  # own path, mode allows: boundary likely
        hint = annotate_failure("cat /home/other/x", 1,
                                "cat: /home/other/x: Отказано в доступе")
        assert hint and "acl.enabled=true" in hint
        assert "/home/u/ws" in hint, "the allowed roots come from the policy spec, not a constant"
        assert "/home/other/x" in hint, "the refused path must be named when extractable"
        assert "не в обычных правах ФС" in hint, (
            "an own path whose mode allows access: the boundary is the likely cause")

    def test_own_path_with_chmod_000_is_ordinary_rights(self, monkeypatch):
        """Round 4: my own file with mode 000 is denied by its mode, not by the boundary."""
        self._with_acl(monkeypatch)
        self._owned_by(monkeypatch, 1001, mode=0o000)
        hint = annotate_failure("cat /tmp/x", 1, "cat: /tmp/x: Permission denied")
        assert hint and "acl.enabled=true" in hint, "the boundary is still named as context"
        assert "/tmp/x" in hint, "the refused path is named"
        assert "не права ФС" not in hint, "mode 000 IS ordinary filesystem rights"
        assert "обычные права ФС" in hint, "the true likely cause is stated"
        assert "mode" in hint, "the hint points at checking the mode"

    def test_own_path_without_mode_stays_conditional(self, monkeypatch):
        """No mode available: the wording must be conditional, never an absolute claim."""
        self._with_acl(monkeypatch)
        self._owned_by(monkeypatch, 1001)  # st has no st_mode
        hint = annotate_failure("cat /tmp/x", 1, "cat: /tmp/x: Permission denied")
        assert hint and "acl.enabled=true" in hint
        assert "не права ФС" not in hint, "without mode the hint may not assert rights are free"
        assert "если владелец и mode разрешают доступ" in hint, "conditional wording"

    def test_other_owner_path_is_not_called_rights_free(self, monkeypatch):
        self._with_acl(monkeypatch)
        self._owned_by(monkeypatch, 0, mode=0o755)  # /root-like: owned by another user
        hint = annotate_failure("ls", 1,
                                "ls: cannot open directory '/root': Permission denied")
        assert hint and "acl.enabled=true" in hint, "the boundary is still named"
        assert "/root" in hint, "the refused path is named"
        assert "не права ФС" not in hint, "an other-owner path may be a plain rights problem"
        assert "другому пользователю" in hint, "the true likely cause is stated, not denied"

    def test_acl_off_same_text_gives_no_acl_hint(self, monkeypatch):
        self._with_acl(monkeypatch, enabled=False)
        self._owned_by(monkeypatch, 0)
        for out in ("cat: /home/other/x: Отказано в доступе",
                    "ls: cannot open directory '/root': Permission denied",
                    "cat: /tmp/x: Permission denied"):
            hint = annotate_failure("cat x", 1, out)
            assert hint is None or "acl" not in hint, "no boundary hint when acl.enabled=false"

    def test_english_permission_denied_gets_the_same_hint(self, monkeypatch):
        self._with_acl(monkeypatch)
        ru = annotate_failure("cat x", 1, "cat: x: Отказано в доступе")
        en = annotate_failure("cat x", 1, "cat: x: Permission denied")
        assert en and "acl.enabled=true" in en
        assert en == ru, "ru and en denials must produce the identical policy line"

    def test_network_denial_mentions_the_network(self, monkeypatch):
        self._with_acl(monkeypatch)
        hint = annotate_failure("curl https://example.com", 1,
                                "curl: (7) Failed to connect: couldn't connect to host")
        assert hint and "сеть запрещена" in hint

    def test_rc_file_warning_does_not_trigger(self, monkeypatch):
        self._with_acl(monkeypatch)
        out = ("bash: /home/u/.profile: Permission denied\n"
               "pytest: 3 failed")
        hint = annotate_failure("pytest", 1, out)
        assert hint is None or "acl.enabled" not in hint, (
            "a bash startup-rc warning is cosmetic: the command still ran")

    def test_mixed_rc_warning_and_real_denial_still_hints(self, monkeypatch):
        """The case that used to be swallowed: an rc warning next to a real boundary denial."""
        self._with_acl(monkeypatch)
        self._owned_by(monkeypatch, 1001)
        out = ("bash: /home/hermes/.profile: Permission denied\n"
               "cat: /home/hermes/.hermes/hermes-agent/.git/config: Отказано в доступе")
        hint = annotate_failure("cat x", 1, out)
        assert hint and "acl.enabled=true" in hint, "the real denial must not be masked by rc"
        assert ".git/config" in hint, "the real refused path, not the rc file, is named"
        assert ".profile" not in hint, "the rc path is never the named refusal"

    def test_unresolvable_path_keeps_generic_text(self, monkeypatch):
        self._with_acl(monkeypatch)
        from tools import terminal_hints
        monkeypatch.setattr(terminal_hints, "_acl_stat",
                            lambda path: (_ for _ in ()).throw(FileNotFoundError()))
        hint = annotate_failure("cat x", 1, "cat: /gone/x: Permission denied")
        assert hint and "acl.enabled=true" in hint
        assert "по метаданным отличить" in hint, "no invented cause when stat fails"

    def test_broken_policy_never_raises(self, monkeypatch):
        from hermes_acl import policy

        def boom():
            raise RuntimeError("config exploded")

        monkeypatch.setattr(policy, "acl_enabled", boom)
        hint = annotate_failure("cat x", 1, "cat: x: Permission denied")
        assert hint is None or "acl.enabled" not in hint


class TestBoundedScan:
    def test_pattern_beyond_scan_window_ignored(self):
        out = "x" * 5000 + "\npython: command not found"
        assert annotate_failure("noop", 1, out) is None

    def test_hint_functions_cannot_crash_annotate(self):
        # A hint raising must not propagate.
        with mock_patch("tools.terminal_hints._OUTPUT_HINTS", [lambda c, o: 1 / 0]):
            assert annotate_failure("x", 1, "boom") is None




class TestMaskedSuccess:
    """annotate_masked_success: exit-0 pipelines that hide real failures."""

    def _fail_out(self):
        return (
            "error[E0308]: mismatched types\n"
            "error: could not compile `llama_manager` due to 11 previous errors\n"
        )

    def test_cargo_pipe_tail_flagged(self):
        hint = annotate_masked_success(
            "cargo build --release 2>&1 | tail -20", self._fail_out()
        )
        assert hint is not None


    def test_or_echo_fallback_flagged(self):
        hint = annotate_masked_success(
            'cargo build || echo "BUILD FAILED"',
            "error: could not compile `x`\nBUILD FAILED\n",
        )
        assert hint and "||" in hint

    def test_or_true_flagged(self):
        hint = annotate_masked_success(
            "pytest tests/ || true",
            "FAILED tests/test_x.py::test_y - AssertionError\n= 3 failed in 1.2s\n",
        )
        assert hint is not None

    def test_bare_command_not_flagged(self):
        # No pipe, no ||: exit 0 with error-looking output is not our call.
        assert annotate_masked_success("cargo build", self._fail_out()) is None

    def test_clean_output_pipe_not_flagged(self):
        assert (
            annotate_masked_success(
                "cargo build 2>&1 | tail -20",
                "   Compiling llama_manager v0.1.0\n    Finished release\n",
            )
            is None
        )

    def test_grep_pipeline_excluded(self):
        # Search output legitimately CONTAINS failure text; grep|head exit 0
        # is a real success (matches found).
        assert (
            annotate_masked_success(
                "grep -rn 'error\\[E' build.log | head -20",
                "build.log:12:error[E0308]: mismatched types\n",
            )
            is None
        )

    def test_rg_pipeline_excluded(self):
        assert (
            annotate_masked_success(
                "rg 'could not compile' logs/ | tail -5",
                "logs/b.txt:error: could not compile `x`\n",
            )
            is None
        )

    def test_pipe_into_grep_not_flagged(self):
        # grep as CONSUMER filters and its exit status is meaningful
        # (0 = matched) — not a passthrough truncation consumer.
        assert (
            annotate_masked_success(
                "cargo build 2>&1 | grep -c error",
                "error[E0308]: mismatched types\n",
            )
            is None
        )

    def test_or_operator_alone_not_confused_with_pipe(self):
        # `a || b` must not match the single-pipe regex.
        assert (
            annotate_masked_success(
                "test -f x || stat y",
                "error[E0308]\n",  # would need a masking shape too
            )
            is None
        )

    def test_generic_error_word_not_enough(self):
        # Weak signal ("error" substring) must not fire the note.
        assert (
            annotate_masked_success(
                "make install 2>&1 | tail -30",
                "checking error handling support... yes\nInstall complete.\n",
            )
            is None
        )

    def test_pytest_summary_via_tee(self):
        hint = annotate_masked_success(
            "pytest tests/ | tee /tmp/out.log",
            "FAILED tests/a.py::test_b\n=========== 2 failed, 10 passed ===========\n",
        )
        assert hint is not None

    def test_empty_inputs(self):
        assert annotate_masked_success("", "") is None
        assert annotate_masked_success("cargo build | tail", "") is None
        assert annotate_masked_success("", "error[E0308]") is None

    def test_echo_printf_heads_excluded(self):
        assert (
            annotate_masked_success(
                "printf 'a.rs:1:error[E0308]: x\\n' | cat | tail -3",
                "a.rs:1:error[E0308]: x\n",
            )
            is None
        )
        assert (
            annotate_masked_success(
                'echo "error: could not compile x" | tee log.txt',
                "error: could not compile x\n",
            )
            is None
        )
