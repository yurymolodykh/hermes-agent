"""The code-skew gate refuses a worker whose checkout diverged from the gateway's code.

Incident 26.11.2026: ``hermes update`` moved the live checkout from ``feature/multiuser-access``
(``da0f60614069``) to the unrelated ``8fc03744473`` while the gateway kept serving ``da0f``.
Every worker imported the new tree, its ``usage.main`` carried ``prompt_cache_clock``, the old
gateway answered ``invalid_params``, and each turn died after ~60 s. These tests pin the gate's
two hard requirements: it *does* refuse that shape, and it never refuses a healthy host.
"""
from __future__ import annotations

import subprocess

import pytest

from hermes_cli.code_skew_gate import CodeSkew, check_code_skew

INCIDENT_DISK = "8fc03744473d4f4c2f0b6bdbd0d6d2e2f0b0f4c1"   # the tree update left on disk
INCIDENT_GATEWAY = "da0f60614069"                            # what the gateway booted from


def _git(repo, *args) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _commit(repo, name: str, text: str) -> str:
    (repo / name).write_text(text)
    _git(repo, "add", ".")
    _git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", text)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path):
    """A repo with a live branch and an unrelated orphan history (the incident's shape)."""
    _git(tmp_path, "init", "-q", "-b", "main")
    live = _commit(tmp_path, "f.txt", "base")
    _git(tmp_path, "checkout", "-q", "--orphan", "foreign")
    foreign = _commit(tmp_path, "g.txt", "foreign")
    _git(tmp_path, "checkout", "-q", "main")
    return {"path": tmp_path, "live": live, "foreign": foreign}


@pytest.fixture()
def in_repo(repo, monkeypatch):
    """Point the gate's checkout resolver at the temporary repo."""
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: repo["path"])
    return repo


def test_equal_commits_pass():
    assert check_code_skew(disk_sha=INCIDENT_GATEWAY, gateway_sha=INCIDENT_GATEWAY) is None


def test_abbreviated_spelling_of_one_commit_passes():
    assert check_code_skew(disk_sha="da0f6061", gateway_sha=INCIDENT_GATEWAY) is None


def test_diverged_history_is_refused(in_repo):
    """The incident: unrelated histories on disk and in the gateway."""
    skew = check_code_skew(disk_sha=in_repo["foreign"], gateway_sha=in_repo["live"])
    assert isinstance(skew, CodeSkew)
    assert in_repo["foreign"][:10] in skew.message
    assert in_repo["live"][:10] in skew.message
    assert "restart" in skew.message.lower()


def test_forward_commit_passes(in_repo):
    """Ordinary drift between two gateway restarts must not block every worker."""
    _git(in_repo["path"], "checkout", "-q", "-b", "work")
    ahead = _commit(in_repo["path"], "h.txt", "ahead")
    assert check_code_skew(disk_sha=ahead, gateway_sha=in_repo["live"]) is None


def test_unknown_side_never_refuses():
    """A gate that can refuse a healthy host is worse than the failure it guards."""
    assert check_code_skew(disk_sha="", gateway_sha=INCIDENT_GATEWAY) is None
    assert check_code_skew(disk_sha=INCIDENT_DISK, gateway_sha=None) is None


def test_env_escape(monkeypatch):
    monkeypatch.setenv("HERMES_SKIP_CODE_SKEW_GATE", "1")
    assert check_code_skew() is None


def test_unresolvable_repo_fails_open(monkeypatch):
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: None)
    assert check_code_skew(disk_sha=INCIDENT_DISK, gateway_sha=INCIDENT_GATEWAY) is None
