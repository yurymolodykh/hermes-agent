"""``acl.enabled`` resolves the same way in every terminal launch path — including a frozen worker.

The defect (card ``t_96f623ee``): ``LocalEnvironment._run_bash`` applied the Landlock boundary while
the same code inside a managed worker did not. The worker binds a frozen config snapshot
(``agent.managed_worker._bind_worker_config``), ``load_user_config_effective`` answered that snapshot
for EVERY path, and the snapshot is built from the merged config — so it always carries the shipped
``acl: {enabled: false}``. ``_deployment_flag`` therefore saw "the profile says false" everywhere and
the root's ``true`` was never inherited: the boundary silently vanished in every worker.

Two things must hold, and they pull in opposite directions:

* a snapshot whose ``acl.enabled`` is just the shipped default (the profile file never mentions it)
  must NOT count as a profile decision — the root's value is inherited, exactly as outside a worker;
* a profile that explicitly writes ``acl.enabled: false`` must still win — its file is the only place
  that can tell those two apart, because the snapshot cannot.
"""
from __future__ import annotations

import json
import os
import site
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _child_env(home: Path, hermes_home: Path, **extra) -> dict:
    """Env for the worker subprocess: faked HOME/HERMES_HOME, the parent's import surface kept.

    A faked HOME also hides the parent's user site-packages (``site`` keys them to HOME), and a
    plain ``PYTHONPATH=str(ROOT)`` drops what the launcher exported (the PM venv). The child
    imports hermes code that needs third-party packages (``ruamel.yaml`` via ``hermes_yaml``),
    so it must see the same site directories the parent does — otherwise the assertion below
    reports ``ModuleNotFoundError`` instead of the boundary behaviour under test.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_PYTEST")}
    ppath = [str(ROOT)]
    if env.get("PYTHONPATH"):
        ppath.append(env["PYTHONPATH"])
    if site.ENABLE_USER_SITE:
        ppath.append(site.getusersitepackages())
    env.update(HOME=str(home), HERMES_HOME=str(hermes_home),
               PYTHONPATH=os.pathsep.join(ppath), **extra)
    return env


@pytest.fixture
def homes(monkeypatch, tmp_path):
    """A root home with ``acl.enabled: true`` and a profile home that states nothing."""
    root = tmp_path / "root"
    profile = root / "profiles" / "01-maria"
    profile.mkdir(parents=True)
    (root / "config.yaml").write_text("acl:\n  enabled: true\n", encoding="utf-8")
    (profile / "config.yaml").write_text("model:\n  name: x\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(profile))
    return root, profile


def _merged_snapshot(profile: Path) -> dict:
    """What ``build_policy`` freezes for a worker: the merged config, defaults included."""
    cfg = {
        "acl": {"enabled": False, "multi_user": False, "identity_trust": "untrusted",
                "identity_header": "X-Hermes-User-Id", "bindings_file": ""},
        "model": {"name": "x"},
    }
    return cfg


def _run_in_worker(snapshot: dict, home: Path, tmp_path: Path) -> dict:
    """Bind *snapshot* before any runtime import (the worker's contract), then report the flag."""
    script = tmp_path / "worker_flag.py"
    script.write_text(
        f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + textwrap.dedent(
            """
            import json, os
            from agent.safe_worker_policy import _bind_worker_config
            _bind_worker_config(json.loads(os.environ["SNAP"]))
            import hermes_acl_scope as scope
            from hermes_acl.policy import acl_enabled as policy_enabled
            print(json.dumps({
                "user_layer": scope._user_layer_flag("acl", "enabled"),
                "scope": scope.acl_enabled(),
                "policy": policy_enabled(),
            }))
            """
        ),
        encoding="utf-8",
    )
    env = _child_env(home.parent.parent, home, SNAP=json.dumps(snapshot))
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                          env=env, cwd=str(ROOT), timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_silent_profile_inherits_the_root_inside_a_frozen_worker(homes, tmp_path):
    """The defect: the shipped default in the snapshot used to answer False here."""
    root, profile = homes
    result = _run_in_worker(_merged_snapshot(profile), profile, tmp_path)
    assert result["user_layer"] is None, result
    assert result["scope"] is True, result
    assert result["policy"] is True, result


def test_an_explicit_false_in_the_profile_still_wins_inside_a_frozen_worker(homes, tmp_path):
    """A snapshot cannot tell "default" from "chosen": the real file has to decide, and it says false."""
    root, profile = homes
    (profile / "config.yaml").write_text("acl:\n  enabled: false\nmodel:\n  name: x\n", encoding="utf-8")
    result = _run_in_worker(_merged_snapshot(profile), profile, tmp_path)
    assert result["user_layer"] is False, result
    assert result["scope"] is False, result
    assert result["policy"] is False, result


def test_an_explicit_true_in_the_profile_wins_over_a_false_root(tmp_path, monkeypatch):
    """The mirror case: inheritance must not override a deliberate per-profile "on"."""
    root = tmp_path / "root"
    profile = root / "profiles" / "01-maria"
    profile.mkdir(parents=True)
    (root / "config.yaml").write_text("acl:\n  enabled: false\n", encoding="utf-8")
    (profile / "config.yaml").write_text("acl:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(profile))
    result = _run_in_worker(_merged_snapshot(profile), profile, tmp_path)
    assert result["scope"] is True, result


def test_ordinary_processes_are_unchanged(homes):
    """No snapshot bound: the same answers the pre-existing inheritance tests pin."""
    import hermes_acl_scope

    root, profile = homes
    assert hermes_acl_scope._user_layer_flag("acl", "enabled") is None
    assert hermes_acl_scope.acl_enabled() is True


def test_the_snapshot_still_answers_for_its_own_home(homes):
    """The frozen snapshot IS this process's user layer: other keys must read it, not the file."""
    from hermes_cli.config_effective import load_user_config_effective

    root, profile = homes
    (profile / "config.yaml").write_text("model:\n  name: from-file\n", encoding="utf-8")
    snapshot = {"model": {"name": "from-snapshot"}}
    script = profile.parent.parent / "own_home.py"
    script.write_text(
        f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + textwrap.dedent(
            """
            import json, os
            from agent.safe_worker_policy import _bind_worker_config
            _bind_worker_config(json.loads(os.environ["SNAP"]))
            from hermes_cli.config_effective import load_user_config_effective
            print(json.dumps(load_user_config_effective().get("model")))
            """
        ),
        encoding="utf-8",
    )
    env = _child_env(root.parent, profile, SNAP=json.dumps(snapshot))
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                          env=env, cwd=str(ROOT), timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    model = json.loads(done.stdout.strip().splitlines()[-1])
    # the effective layer canonicalises a root-level name into ``default``
    assert "from-snapshot" in json.dumps(model), model
    assert "from-file" not in json.dumps(model), model


class TestDenialHint:
    """A refused command must name the policy instead of leaving a bare EACCES."""

    def test_a_permission_denial_names_the_switch_and_the_spec(self):
        from hermes_acl.policy import denial_hint

        out = "grep: /home/hermes/.hermes/SYSTEM-MAP.md: Отказано в доступе"
        hint = denial_hint(out, "/tmp/hermes-acl-spec-abc.txt")
        assert hint == ("hermes_acl: /home/hermes/.hermes/SYSTEM-MAP.md вне политики "
                        "(acl.enabled=true, spec=/tmp/hermes-acl-spec-abc.txt)")

    def test_a_python_permission_error_names_the_file(self):
        from hermes_acl.policy import denial_hint

        out = "PermissionError: [Errno 13] Permission denied: '/home/hermes/.hermes/x/venv/pyvenv.cfg'"
        hint = denial_hint(out, "/tmp/spec.txt")
        assert hint is not None and "/home/hermes/.hermes/x/venv/pyvenv.cfg" in hint
        assert "spec=/tmp/spec.txt" in hint

    @pytest.mark.parametrize("out", ["", "total 3\n-rw-r--r-- 1 h h 4 f", "1 passed"])
    def test_ordinary_output_gets_no_hint(self, out):
        from hermes_acl.policy import denial_hint

        assert denial_hint(out, "/tmp/spec.txt") is None

    def test_no_spec_means_no_hint(self):
        """Without a boundary there is nothing to explain: an ordinary EACCES is left alone."""
        from hermes_acl.policy import denial_hint

        assert denial_hint("ls: cannot open directory: Permission denied", None) is None

    def test_the_run_bash_result_carries_the_hint_and_keeps_the_exit_code(self, tmp_path):
        """The real terminal path: the child is confined, the parent explains, the code is unchanged."""
        from tools.environments.local import LocalEnvironment

        spec = tmp_path / "spec.txt"
        spec.write_text("", encoding="utf-8")
        env = LocalEnvironment(cwd=str(tmp_path), timeout=30)
        victim = tmp_path / "memories" / "u" / "x"
        result = env._acl_denial_hint(
            {"output": f"cat: {victim}: Permission denied", "returncode": 1}, str(spec))
        assert result == (f"hermes_acl: {victim} вне политики "
                          f"(acl.enabled=true, spec={spec})")
        assert env._acl_denial_hint({"output": "ok", "returncode": 0}, str(spec)) is None


class TestDenialHintNamesThePath:
    """D1/D4: the refused PATH is named, never the program; a successful run gets no hint."""

    @pytest.mark.parametrize("out,expected", [
        ("/bin/cat: /abs/outside.txt: Permission denied", "/abs/outside.txt"),
        ("/bin/bash: line 1: /usr/local/nobin/tool: Permission denied", "/usr/local/nobin/tool"),
        ("bash: строка 1: /usr/local/nobin/tool: Отказано в доступе", "/usr/local/nobin/tool"),
        ("cat: /abs/outside.txt: Отказано в доступе", "/abs/outside.txt"),
    ])
    def test_a_full_path_program_is_not_blamed(self, out, expected):
        from hermes_acl.policy import denial_hint

        hint = denial_hint(out, "/tmp/spec.txt")
        assert hint is not None and expected in hint, hint
        assert "/bin/cat " not in hint and "/bin/bash " not in hint, hint

    def test_only_a_program_is_reported_generically(self):
        from hermes_acl.policy import denial_hint

        hint = denial_hint("/bin/bash: Permission denied", "/tmp/spec.txt")
        assert hint is not None and "/bin/bash" not in hint, hint
        assert "путь вне политики" in hint

    def test_a_successful_command_gets_no_hint(self, tmp_path):
        """D4: ``echo 'Permission denied'; exit 0`` is rc=0 and must not carry the policy line."""
        from tools.environments.local import LocalEnvironment

        spec = tmp_path / "spec.txt"
        spec.write_text("", encoding="utf-8")
        env = LocalEnvironment(cwd=str(tmp_path), timeout=30)
        assert env._acl_denial_hint(
            {"output": "Permission denied", "returncode": 0}, str(spec)) is None
        assert env._acl_denial_hint(
            {"output": "cat: /x.txt: Permission denied", "returncode": 1}, str(spec))


class TestMultiUserInheritedInFrozenWorker:
    """D2: ``acl.multi_user`` is read by the SAME reader as ``acl.enabled``."""

    def test_a_silent_profile_inherits_the_root_multi_user_inside_a_frozen_worker(self, homes, tmp_path):
        root, profile = homes
        (root / "config.yaml").write_text(
            "acl:\n  enabled: true\n  multi_user: true\n", encoding="utf-8")
        script = tmp_path / "mu_worker.py"
        script.write_text(
            f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + textwrap.dedent(
                """
                import json, os
                from agent.safe_worker_policy import _bind_worker_config
                _bind_worker_config(json.loads(os.environ["SNAP"]))
                import hermes_acl_identity
                print(json.dumps(hermes_acl_identity.multi_user_enabled()))
                """
            ),
            encoding="utf-8",
        )
        env = _child_env(root.parent, profile, SNAP=json.dumps(_merged_snapshot(profile)))
        done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                              env=env, cwd=str(ROOT), timeout=120)
        assert done.returncode == 0, done.stderr[-3000:]
        assert json.loads(done.stdout.strip().splitlines()[-1]) is True, done.stdout


class TestResolvedPathCompare:
    """D3: ``..`` and a symlink spelling of the worker's own home answer the snapshot."""

    def test_dotdot_and_symlink_spellings_answer_the_snapshot(self, homes, tmp_path):
        root, profile = homes
        (profile / "config.yaml").write_text("model:\n  name: from-LIVE-FILE\n", encoding="utf-8")
        linkdir = tmp_path / "link-to-profile"
        linkdir.symlink_to(profile)
        script = tmp_path / "spellings.py"
        script.write_text(
            f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + textwrap.dedent(
                """
                import json, os
                from agent.safe_worker_policy import _bind_worker_config
                _bind_worker_config(json.loads(os.environ["SNAP"]))
                from hermes_cli.config_effective import load_user_config_effective
                home = os.environ["HERMES_HOME"]
                out = {}
                for label, path in (("own", home + "/config.yaml"),
                                    ("dotdot", home + "/x/../config.yaml"),
                                    ("symlink", os.environ["LINK"] + "/config.yaml")):
                    out[label] = json.dumps(load_user_config_effective(__import__("pathlib").Path(path)))
                print(json.dumps(out))
                """
            ),
            encoding="utf-8",
        )
        env = _child_env(root.parent, profile,
                         SNAP=json.dumps({"model": {"name": "from-snapshot"}}), LINK=str(linkdir))
        done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                              env=env, cwd=str(ROOT), timeout=120)
        assert done.returncode == 0, done.stderr[-3000:]
        got = json.loads(done.stdout.strip().splitlines()[-1])
        for label, text in got.items():
            assert "from-snapshot" in text, (label, text)
            assert "from-LIVE-FILE" not in text, (label, text)

    def test_another_profiles_live_file_is_not_read(self, homes, tmp_path):
        root, profile = homes
        other = root / "profiles" / "02-other"
        other.mkdir(parents=True)
        (other / "config.yaml").write_text("model:\n  name: other-LIVE-FILE\n", encoding="utf-8")
        script = tmp_path / "foreign.py"
        script.write_text(
            f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + textwrap.dedent(
                """
                import json, os, pathlib
                from agent.safe_worker_policy import _bind_worker_config
                _bind_worker_config(json.loads(os.environ["SNAP"]))
                from hermes_cli.config_effective import load_user_config_effective
                print(json.dumps(load_user_config_effective(pathlib.Path(os.environ["OTHER"]))))
                """
            ),
            encoding="utf-8",
        )
        env = _child_env(root.parent, profile,
                         SNAP=json.dumps({"model": {"name": "from-snapshot"}}),
                         OTHER=str(other / "config.yaml"))
        done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                              env=env, cwd=str(ROOT), timeout=120)
        assert done.returncode == 0, done.stderr[-3000:]
        assert "other-LIVE-FILE" not in done.stdout, done.stdout
