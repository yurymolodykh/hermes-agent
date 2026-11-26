"""``hermes update`` must not move a live checkout onto unrelated history.

Incident 26.11.2026 02:45: the updater checked the live tree out to ``8fc03744473``, a commit
sharing no ancestor with the ``feature/multiuser-access`` it had been serving. The gateway kept
the old modules in memory while every worker spawned after that imported the new tree, and the
two sides disagreed on the persistence RPC contract.

The rule these tests pin: a release landing **detached** on a checkout parked on a maintained
branch it does not contain is refused before any move. Forward updates, and a host that has
opted into tracking releases, still pass.
"""
from __future__ import annotations

import subprocess

import pytest

from hermes_cli.update_cmd_git import _release_diverts_live_branch

GIT = ("git", "-c", "user.email=a@b", "-c", "user.name=t")


def _git(repo, *args) -> str:
    r = subprocess.run([*GIT, *args], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _commit(repo, name: str, text: str) -> str:
    with open(f"{repo}/{name}", "w") as fh:
        fh.write(text + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", text)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path):
    """A parked branch and an unrelated orphan history — the incident's shape."""
    root = str(tmp_path)
    _git(root, "init", "-q", "-b", "main")
    _commit(root, "f.txt", "base")
    _git(root, "checkout", "-q", "-b", "feature/live")
    live = _commit(root, "local.txt", "our work")
    _git(root, "checkout", "-q", "--orphan", "foreign")
    foreign = _commit(root, "foreign.txt", "foreign release")
    _git(root, "checkout", "-q", "feature/live")
    return {"root": root, "live": live, "foreign": foreign}


def test_unrelated_release_is_refused(repo):
    refused = _release_diverts_live_branch(GIT, repo["root"], "feature/live", repo["foreign"])
    assert refused, "an unrelated release must be refused"
    assert "feature/live" in refused
    assert repo["foreign"][:10] in refused


def test_refusal_names_the_action(repo):
    refused = _release_diverts_live_branch(GIT, repo["root"], "feature/live", repo["foreign"])
    assert "merge --no-ff" in refused
    assert "update_in_place" in refused
    assert "release_update_strategy: detach" in refused


def test_opted_in_detach_is_allowed(repo):
    assert _release_diverts_live_branch(
        GIT, repo["root"], "feature/live", repo["foreign"], allow_detach=True) is None


def test_release_containing_the_branch_is_allowed(repo):
    """Upstream merged our work: landing that release loses nothing."""
    _git(repo["root"], "checkout", "-q", "main")
    _git(repo["root"], "merge", "-q", "--no-ff", "-m", "merge live", "feature/live")
    containing = _git(repo["root"], "rev-parse", "HEAD")
    _git(repo["root"], "checkout", "-q", "feature/live")
    assert _release_diverts_live_branch(GIT, repo["root"], "feature/live", containing) is None


def test_release_behind_the_branch_is_refused(repo):
    """Landing an older commit detaches us off our own work — a downgrade, not an update."""
    behind = _git(repo["root"], "rev-parse", "main")
    refused = _release_diverts_live_branch(GIT, repo["root"], "feature/live", behind)
    assert refused and "local commit(s) behind" in refused


def test_detached_checkout_is_allowed(repo):
    """No branch identity to strand."""
    assert _release_diverts_live_branch(GIT, repo["root"], "HEAD", repo["foreign"]) is None


def test_missing_head_is_allowed(tmp_path):
    _git(str(tmp_path), "init", "-q", "-b", "main")  # no commits at all
    assert _release_diverts_live_branch(GIT, str(tmp_path), "main", "HEAD") is None
