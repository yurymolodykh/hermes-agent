"""Preflight guard against rewriting the gateway unit onto an un-committed dependency environment.

Regression for the 15.12.2026 incident (t_18b6c3e2): the gateway crash-looped with
``no dependency environment is committed for this install`` after the unit's ExecStart was
rewritten to point at an install/generation whose dependency environment had never been
committed. The root-cause fix is a preflight (`committed_environment_ok`) called from the
real unit-rewrite path before ExecStart is written.
"""

import json

import pytest

from pm.environments import committed_environment_ok, install_state_dir

import hermes_cli.gateway as gateway_cli


def _seed_install(tmp_path, monkeypatch, *, broken: bool, with_facts: bool = True):
    """Seed a synthetic install under *tmp_path* and point PROJECT_ROOT at it.

    Returns ``(project_root, environment_dir)``. ``broken`` drops the committed venv python
    from disk (the facts still name it), modelling a generation whose environment was never
    actually committed before the unit got pointed at it.
    """
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    project_root = tmp_path / "payload" / "hermes-agent"
    project_root.mkdir(parents=True)
    environment = install_state_dir(project_root) / "environments" / "gen-1"
    environment.mkdir(parents=True)
    (environment / "pyvenv.cfg").write_text("", encoding="utf-8")
    venv_bin = environment / "bin"
    if not broken:
        venv_bin.mkdir(parents=True)
        (venv_bin / "python").write_text("", encoding="utf-8")
        (environment / "workspace").mkdir(parents=True)
        (environment / "workspace" / "uv.lock").write_text("", encoding="utf-8")
    facts = (
        {
            "schema": 1,
            "packages": {
                "venv": {
                    "environment": str(environment),
                    "extras": ["all"],
                    "resolved_lock": str(environment / "workspace" / "uv.lock"),
                }
            },
        }
        if with_facts
        else None
    )
    if with_facts:
        (install_state_dir(project_root) / "facts.json").write_text(
            json.dumps(facts), encoding="utf-8"
        )
    return project_root, environment


class TestCommittedEnvironmentOk:
    """The preflight predicate against a synthetic candidate install."""

    def test_accepts_committed_install(self, tmp_path, monkeypatch):
        project_root, _environment = _seed_install(tmp_path, monkeypatch, broken=False)
        ok, why = committed_environment_ok(project_root)
        assert ok is True, why

    def test_refuses_when_venv_missing_on_disk(self, tmp_path, monkeypatch):
        project_root, _environment = _seed_install(tmp_path, monkeypatch, broken=True)
        ok, why = committed_environment_ok(project_root)
        assert ok is False
        assert "run 'hermes pm repair'" in why

    def test_refuses_when_facts_missing(self, tmp_path, monkeypatch):
        project_root, _environment = _seed_install(
            tmp_path, monkeypatch, broken=False, with_facts=False
        )
        ok, why = committed_environment_ok(project_root)
        assert ok is False
        assert "run 'hermes pm repair'" in why


class TestRefreshUnitRespectsPreflight:
    """The preflight is wired into the real unit-rewrite path and blocks the ExecStart write."""

    def _drive_refresh(self, monkeypatch, capsys, unit_path):
        """Drive refresh_systemd_unit_if_needed past the (separately-tested) foreign/temp belts so
        the committed-environment preflight is the deciding gate."""
        monkeypatch.setattr(gateway_cli, "get_systemd_unit_path", lambda system=True: unit_path)
        monkeypatch.setattr(
            gateway_cli.gateway_service_owner,
            "unit_belongs_to_caller",
            lambda *a, **k: True,
        )
        monkeypatch.setattr(
            gateway_cli, "_system_service_identity",
            lambda run_as_user=None: ("alice", "alice", "/home/alice", 1001),
        )
        monkeypatch.setattr(
            gateway_cli, "_build_user_local_paths", lambda home, existing: []
        )
        monkeypatch.setattr(
            gateway_cli, "systemd_unit_is_current", lambda system=True: False
        )
        monkeypatch.setattr(
            gateway_cli, "_retire_hermes_replace_dropin", lambda system=True: False
        )
        # Bypass the temp-home belt (tested in its own file); we exercise the
        # committed-environment guard specifically.
        monkeypatch.setattr(
            gateway_cli.gateway_service_owner,
            "refuse_temp_home_service_write",
            lambda *a, **k: False,
        )
        monkeypatch.setattr(
            gateway_cli, "_run_systemctl", lambda *a, **k: None
        )
        return gateway_cli.refresh_systemd_unit_if_needed(system=True)

    def test_broken_candidate_refused_unit_not_rewritten(self, tmp_path, monkeypatch, capsys):
        project_root, _environment = _seed_install(tmp_path, monkeypatch, broken=True)
        monkeypatch.setattr(gateway_cli, "PROJECT_ROOT", project_root)

        unit_path = tmp_path / "hermes-gateway.service"
        unit_path.write_text("stale unit definition", encoding="utf-8")

        result = self._drive_refresh(monkeypatch, capsys, unit_path)

        assert result is False
        # The unit must be left untouched: no ExecStart rewrite happened.
        assert unit_path.read_text(encoding="utf-8") == "stale unit definition"
        err = capsys.readouterr().err
        assert "not committed" in err or "Refusing to rewrite" in err

    def test_broken_candidate_logs_refusal(self, tmp_path, monkeypatch, capsys):
        project_root, _environment = _seed_install(tmp_path, monkeypatch, broken=True)
        monkeypatch.setattr(gateway_cli, "PROJECT_ROOT", project_root)
        unit_path = tmp_path / "hermes-gateway.service"
        unit_path.write_text("stale", encoding="utf-8")
        assert self._drive_refresh(monkeypatch, capsys, unit_path) is False
        assert "run 'hermes pm repair'" in capsys.readouterr().err
