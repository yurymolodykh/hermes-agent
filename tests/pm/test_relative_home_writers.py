"""C7 (t_c6796221): pre-guard pm writers must not materialize a refused
relative HERMES_HOME.

``pm.operations._environment_root`` is the path resolver behind
``ensure_environment``'s mkdir (``hermes pm environment`` dispatches before
any ``ensure_hermes_home`` guard runs), so the refused relative case is
served by the native machine root — the same ``_hermes_root_of`` rule the
receipt writer and ``ensure_hermes_home`` use. An existing relative home
keeps its own dir (supported semantics)."""
from __future__ import annotations

from pathlib import Path

from pm.operations import _environment_root


def _relative_home_env(tmp_path, monkeypatch, raw: str, *, existing: bool = False):
    native = tmp_path / "nativehome"
    cwd = tmp_path / "work"
    cwd.mkdir()
    if existing:
        (cwd / raw).mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(native))
    monkeypatch.setattr(Path, "home", lambda: native)
    monkeypatch.setenv("HERMES_HOME", raw)
    return cwd


def test_refused_relative_home_environment_root_served_by_native_root(tmp_path, monkeypatch):
    cwd = _relative_home_env(tmp_path, monkeypatch, "p")
    resolved = _environment_root("ci-tools", None)
    assert resolved == tmp_path / "nativehome" / ".hermes" / "environments" / "ci-tools"
    assert not (cwd / "p").exists()


def test_dot_home_environment_root_served_by_native_root(tmp_path, monkeypatch):
    _relative_home_env(tmp_path, monkeypatch, ".")
    assert _environment_root("ci-tools", None) == (
        tmp_path / "nativehome" / ".hermes" / "environments" / "ci-tools"
    )


def test_existing_relative_home_environment_root_unchanged(tmp_path, monkeypatch):
    _relative_home_env(tmp_path, monkeypatch, "root", existing=True)
    assert _environment_root("ci-tools", None) == Path("root") / "environments" / "ci-tools"
