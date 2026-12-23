"""``GET /api/health`` ``commit`` contract (review G4).

The public health probe reports the backend's BOOT ``commit`` so an attaching client can refuse a
backend whose boot commit differs from its checkout: a ``serve`` that outlived ``hermes update``
is never re-adopted. The field must always be present
(``null`` off git) and must come from ``get_version_info().commit``.
"""

from __future__ import annotations

import pytest

from hermes_cli.version_info import VersionInfo


def _info(commit: str | None) -> VersionInfo:
    return VersionInfo(base_version="2026.10.1", derived_version="2026.10.1", distance=0,
                       commit=commit, branch="main", source="git")


@pytest.mark.parametrize("commit", ["0fbe50a9d88aa7e1c0b5f3d2e4a6b8c9d0e1f2a3", None])
def test_health_reports_the_boot_commit_from_version_info(monkeypatch, commit):
    from starlette.testclient import TestClient

    from hermes_cli.web_routers import status
    import hermes_cli.web_server as ws

    monkeypatch.setattr(status, "get_version_info", lambda: _info(commit))

    response = TestClient(ws.app).get("/api/health")  # public: no session token

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert "commit" in body, "attaching clients key the boot-identity decision on this field"
    assert body["commit"] == commit
    # t_99792240: a null commit must still say WHICH tree ran and where the
    # identity came from, so activation readers never mistake a borrowed HEAD
    # for the executing generation.
    assert body["codePath"] == str(status.executing_tree_root())
    assert body["commitSource"] == "git"


def test_health_unknown_commit_keeps_the_executing_path(monkeypatch):
    """An unstamped tree without ``.git`` reports unknown + its path, never a neighbour's HEAD."""
    from starlette.testclient import TestClient

    from hermes_cli.version_info import VersionInfo
    from hermes_cli.web_routers import status
    import hermes_cli.web_server as ws

    monkeypatch.setattr(status, "get_version_info", lambda: VersionInfo(
        "unknown", "unknown", None, None, None, "unknown"))

    body = TestClient(ws.app).get("/api/health").json()

    assert body["commit"] is None
    assert body["commitSource"] == "unknown"
    assert body["codePath"]
