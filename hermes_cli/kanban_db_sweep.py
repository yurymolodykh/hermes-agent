"""TTL sweep for closed-card worktrees (t_3e92d26d).

``kanban gc`` already removes archived cards' worktrees, but only when the tree
is clean AND every commit is reachable from a remote-tracking ref. On local-only
boards (no remote) that predicate never passes, so closed cards' copies —
including multi-GB build directories — accumulate forever.

This module adds the missing backstop with an age gate and a lossless archive:

* only cards that are terminal (done/archived/failed/cancelled) AND closed for
  at least ``ttl_days`` are touched — a live card never loses its copy;
* a clean, fully-pushed tree is removed with the existing lossless cleanup;
* anything else is first archived (tracked diff, unpushed-commit bundle, tar
  of small untracked files) into ``<hermes-home>/worktree-archive/<task>/``
  and only then force-removed; archiving failure preserves the tree;
* untracked build directories above ``build_dir_cap_bytes`` are never tarred:
  they are recorded in the manifest and removed with the tree (build output is
  reproducible; the manifest names what was dropped);
* every removal reports the real block size it freed (``st_blocks``), not the
  apparent size — hardlinked build farms report what the disk actually got
  back.

Called from ``_cmd_gc`` via ``--worktree-ttl-days``; intended to run on a
schedule (systemd timer / cron), not per dispatch tick.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Optional

from hermes_constants import get_hermes_home

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_workspace as kbw

DEFAULT_TTL_DAYS = 3
# Untracked files larger than this are recorded, never tarred (build output).
BUILD_DIR_CAP_BYTES = 2 * 1024 * 1024 * 1024
# Per-file cap for the archive tar; larger single files are recorded only.
ARCHIVE_FILE_CAP_BYTES = 50 * 1024 * 1024


def archive_root() -> Path:
    return get_hermes_home() / "worktree-archive"


def _tree_blocks(path: Path) -> int:
    """Real disk blocks used by ``path`` (hardlinks counted once per tree)."""
    seen: set[tuple[int, int]] = set()
    total = 0
    for root, _dirs, files in os.walk(path, onerror=lambda e: None):
        for f in files:
            try:
                st = os.stat(os.path.join(root, f), follow_symlinks=False)
            except OSError:
                continue
            if st.st_nlink > 1:
                key = (st.st_dev, st.st_ino)
                if key in seen:
                    continue
                seen.add(key)
            total += st.st_blocks * 512
    return total


def _entry_blocks(path: Path) -> int:
    return _tree_blocks(path) if path.is_dir() else path.stat().st_blocks * 512


def _git(repo_root: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return kbw._git(repo_root, *args, timeout=timeout)


def _default_base_ref(repo_root: Path) -> Optional[str]:
    """Best local base ref for bundling unpushed work: the main checkout's own
    branch (local-only boards have no remote HEAD to consult)."""
    for flag in (["branch", "--show-current"], ["rev-parse", "--abbrev-ref", "HEAD"]):
        r = _git(repo_root, *flag, timeout=10)
        name = (r.stdout or "").strip()
        if r.returncode == 0 and name and name != "HEAD":
            return name
    return None


def _archive_worktree(wt: Path, repo_root: Path, branch: str, task_id: str,
                      build_cap: int) -> dict:
    """Archive everything the tree holds that a remote does not. Returns a
    manifest dict; ``manifest["ok"] is False`` means the tree must be kept."""
    manifest: dict = {"task": task_id, "worktree": str(wt), "at": int(time.time()),
                      "archived": [], "dropped_large": [], "ok": True}
    dest = archive_root() / task_id
    dest.mkdir(parents=True, exist_ok=True)

    r = _git(wt, "diff", "HEAD", timeout=60)
    diff = (r.stdout or "")
    if r.returncode == 0 and diff.strip():
        (dest / "tracked.diff").write_text(diff, encoding="utf-8")
        manifest["archived"].append("tracked.diff")

    # Untracked files: tar the small ones, record (and let the sweep drop) the
    # large build output.
    r = _git(wt, "status", "--porcelain", timeout=60)
    if r.returncode != 0:
        manifest["ok"] = False
        manifest["error"] = f"status failed: {(r.stderr or '').strip()[:200]}"
        return manifest
    small: list[str] = []
    for line in r.stdout.splitlines():
        if not line.startswith("?? "):
            continue
        rel = line[3:].strip().strip('"')
        src = wt / rel
        if not src.exists():
            continue
        size = _entry_blocks(src)
        # Two caps: the archive file cap (nothing that big goes into a tar) and
        # the build-output cap (a tree whose build dir exceeds it is oversized).
        if size > ARCHIVE_FILE_CAP_BYTES or size > build_cap:
            manifest["dropped_large"].append({"path": rel, "bytes": size})
            if size > build_cap:
                manifest["over_build_cap"] = True
            continue
        small.append(rel)
    if small:
        try:
            with tarfile.open(dest / "untracked.tar", "w") as tf:
                for rel in small:
                    tf.add(wt / rel, arcname=rel)
            manifest["archived"].append(f"untracked.tar ({len(small)} entries)")
        except OSError as exc:
            manifest["ok"] = False
            manifest["error"] = f"tar failed: {exc}"
            return manifest

    # Unpushed commits: bundle against the local default branch (or full bundle
    # when no base resolves).
    base = _default_base_ref(repo_root)
    head = _git(wt, "rev-parse", "HEAD", timeout=10)
    head_sha = (head.stdout or "").strip() if head.returncode == 0 else ""
    if head_sha:
        manifest["head"] = head_sha
        rng = f"{base}..HEAD" if base else "HEAD"
        r = _git(wt, "rev-list", "--count", rng, timeout=30)
        ahead = int((r.stdout or "0").strip() or 0) if r.returncode == 0 else -1
        if ahead == -1:  # base unresolvable (e.g. unrelated histories): full range
            r = _git(wt, "rev-list", "--count", "HEAD", timeout=30)
            ahead = int((r.stdout or "0").strip() or 0) if r.returncode == 0 else 0
        if ahead > 0:
            bundle = dest / "unpushed.bundle"
            args = (["bundle", "create", str(bundle), "HEAD", "--not", base]
                    if base else ["bundle", "create", str(bundle), "HEAD"])
            r = _git(wt, *args, timeout=120)
            if r.returncode == 0 and bundle.exists():
                manifest["archived"].append(f"unpushed.bundle ({ahead} commits)")
            else:
                manifest["ok"] = False
                manifest["error"] = f"bundle failed: {(r.stderr or '').strip()[:200]}"
                bundle.unlink(missing_ok=True)
                return manifest
    (dest / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def sweep_closed_card_worktrees(conn, ttl_days: int = DEFAULT_TTL_DAYS, *,
                                dry_run: bool = False,
                                build_cap_bytes: int = BUILD_DIR_CAP_BYTES) -> list[dict]:
    """Remove worktrees of cards closed for >= ``ttl_days``.

    Returns one report dict per worktree acted on (or proposed, with
    ``dry_run``): ``{task, path, action, bytes_freed, ...}``. Trees that fail
    archiving are preserved with ``action="preserved"``.
    """
    from hermes_cli.worktree_ops import _worktree_has_unpushed_commits, _worktree_is_dirty

    cutoff = time.time() - ttl_days * 86400
    reports: list[dict] = []
    # Rows below are read by column name; a caller (tests, CLI) may hand us a
    # bare connection whose default factory yields plain tuples.
    prev_row_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    # Age gate is the card's closure; when completed_at is missing (older rows)
    # created_at is the conservative proxy: the card cannot have closed before
    # it was created, so a young-created card is never touched.
    rows = conn.execute(
        "SELECT id, status, workspace_path, branch_name, "
        "COALESCE(NULLIF(completed_at, 0), created_at) AS closed_at "
        "FROM tasks WHERE workspace_kind = 'worktree' "
        "AND status IN ('done','archived','failed','cancelled')"
    ).fetchall()
    for row in rows:
        wt_path = row["workspace_path"]
        if not wt_path:
            continue
        wt = Path(wt_path).expanduser()
        if not wt.is_dir() or not (wt / ".git").exists():
            continue
        closed_at = row["closed_at"] or 0
        if closed_at and closed_at > cutoff:
            continue  # younger than TTL — never touched
        repo_common = kbw._git_common_dir(wt)
        if repo_common is None or repo_common.name != ".git":
            continue
        repo_root = repo_common.parent
        # Never touch the main checkout or a standalone clone: only linked
        # worktrees (`.git` is a file) may be swept. A card whose workspace is
        # the shared tree reports that tree's path here, and removing it would
        # destroy the live repository.
        try:
            if wt.resolve() == repo_root.resolve():
                continue
        except OSError:
            continue
        if (wt / ".git").is_dir():
            continue
        if kbw._defer_shared_worktree_cleanup(conn, row["id"], str(wt)):
            continue
        branch = (row["branch_name"] or "").strip() or f"wt/{row['id']}"
        size = _tree_blocks(wt)
        dirty = _worktree_is_dirty(str(wt), str(repo_root))
        unpushed = _worktree_has_unpushed_commits(str(wt))
        report: dict = {"task": row["id"], "path": str(wt), "status": row["status"],
                        "bytes": size, "dirty": dirty, "unpushed": unpushed}
        if dry_run:
            report["action"] = "remove" if not (dirty or unpushed) else "archive+remove"
            reports.append(report)
            continue
        if not (dirty or unpushed):
            kbw._cleanup_worktree_workspace(row["id"], str(wt), branch)
            freed = 0 if wt.is_dir() else size
            report["action"] = "remove" if not wt.is_dir() else "preserved"
            report["bytes_freed"] = freed
            reports.append(report)
            continue
        manifest = _archive_worktree(wt, repo_root, branch, row["id"], build_cap_bytes)
        if not manifest["ok"]:
            report["action"] = "preserved"
            report["reason"] = manifest.get("error", "archive failed")
            reports.append(report)
            continue
        report["archived"] = manifest["archived"]
        report["dropped_large"] = manifest.get("dropped_large", [])
        # Work is archived — force-removal is safe by construction.
        r = _git(repo_root, "worktree", "remove", "--force", str(wt), timeout=120)
        if r.returncode != 0:
            # Fall back to manual teardown (stale admin dirs, locked files).
            for entry in sorted(wt.iterdir()):
                try:
                    shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
                except OSError:
                    pass
            r = _git(repo_root, "worktree", "prune", timeout=60)
        if branch.startswith("wt/"):
            _git(repo_root, "branch", "-D", branch, timeout=30)
        gone = not wt.is_dir() or not any(wt.iterdir())
        report["action"] = "archive+remove" if gone else "preserved"
        report["bytes_freed"] = size if gone else 0
        reports.append(report)
    conn.row_factory = prev_row_factory
    return reports
