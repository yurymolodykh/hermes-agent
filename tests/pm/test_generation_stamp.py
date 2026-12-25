"""A generation built from a git source carries the source commit (t_99792240).

The generation workspace has no ``.git``; without a build stamp a process
running from it cannot say which commit it executes, and ``/api/health``
confirmed a false activation match while the gateway ran an older generation.
The builder knows the source commit at build time, so it records the canonical
``install-stamp.json`` provenance that ``hermes_cli.version_info`` reads first.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

GIT_ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        capture_output=True, text=True, check=True, env=GIT_ENV,
    )
    return proc.stdout.strip()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    (src / "pyproject.toml").write_text(
        '[project]\nname="construction-root"\nversion="1"\nrequires-python=">=3.11"\n'
        '[tool.uv]\npackage=false\n', encoding="utf-8")
    (src / "hermes_cli").mkdir()
    (src / "hermes_cli" / "__init__.py").write_text("", encoding="utf-8")
    return src


def test_generation_from_git_source_is_stamped(tmp_path, source, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    import pm.workspace as ws
    from hermes_cli import version_info

    _git(source, "init", "-q")
    _git(source, "add", "-A")
    _git(source, "commit", "-q", "-m", "source")
    head = _git(source, "rev-parse", "HEAD")
    root = tmp_path / "ws-stamped"

    ws._generate_pyproject([], root, source=source, python=Path(sys.executable))

    stamp = json.loads((root / "install-stamp.json").read_text(encoding="utf-8"))
    assert stamp["commit"] == head
    assert stamp["updateMechanism"] == "external"
    assert stamp["dirty"] is False
    # The stamp is readable by the runtime identity reader — the generation
    # reports the commit it was built from, not a neighbouring checkout's HEAD.
    monkeypatch.setattr(version_info, "_resolve_stamp_file",
                        lambda: root / "install-stamp.json")
    version_info._reset_version_info_cache()
    try:
        info = version_info.get_version_info()
    finally:
        version_info._reset_version_info_cache()
    assert info.commit == head


def test_generation_from_non_git_source_is_not_stamped(tmp_path, source):
    """No git source → no stamp: unknown beats a borrowed identity."""
    import pm.workspace as ws

    root = tmp_path / "ws-unstamped"

    ws._generate_pyproject([], root, source=source, python=Path(sys.executable))

    assert not (root / "install-stamp.json").exists()


def test_generation_without_version_info_module_is_not_stamped(tmp_path, source, monkeypatch):
    """A tree whose ``hermes_cli`` lacks ``version_info`` builds unstamped, never fails.

    The startup-recovery bootstrap copies only a slice of hermes_cli, so the
    stamp's import can be missing at build time (t_84a3ac4b). Provenance is
    best-effort: a build never fails over it — the generation is left unstamped.
    """
    import pm.workspace as ws

    root = tmp_path / "ws-no-version-info"
    monkeypatch.setitem(sys.modules, "hermes_cli.version_info", None)

    ws._generate_pyproject([], root, source=source, python=Path(sys.executable))

    assert not (root / "install-stamp.json").exists()
