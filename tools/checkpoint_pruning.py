"""Checked history rewrites shared by snapshot limits and store maintenance."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import time
from typing import Callable

logger = logging.getLogger(__name__)


class PruneError(RuntimeError):
    """Pruning stopped without permission to discard another snapshot."""


GC_PENDING_NAME = ".gc-pending"

# Name of the per-store marker that bounds how often a whole-pack repack may rebuild
# the pack. ``git gc`` rewrites the entire pack (~392 MiB for profile 02) regardless of
# how many objects actually changed, so a repack on every over-cap overrun / gc-pending
# drain amortizes into the write-budget leak the attribution measured (t_0a2b4be1 §3e:
# up to 12 whole-pack rewrites in 10 min under load). The bound lives INSIDE ``reclaim()``
# (not just at the 24h marker on the periodic caller), so no caller — the daily prune
# cron, ``enforce_size``'s per-round loop, or an over-cap take — can repack more often
# than ``REPACK_MIN_INTERVAL_SECONDS``. A throttled reclaim still expires the reflog and
# leaves ``.gc-pending`` so the real (once-per-interval) repack reclaims the space later;
# the cheap ref rewrite is never thickened.
REPACK_MARKER_NAME = ".last-repack"
REPACK_MIN_INTERVAL_SECONDS = 24 * 3600

# How long a *snapshot* waits for the store lock before giving up. The holder is another
# process's snapshot, and one snapshot is not atomic: measured on a 24k-file tree, a single
# ``ensure_checkpoint`` holds the lock for ~15 s and ``git add -A`` alone is ~12 s of it. A second
# taker must therefore be able to WAIT through a sibling snapshot instead of being refused at
# t=0 (t_312ea8d7/t_977db51b/t_33063b55 lost every checkpoint of a run to that refusal). The
# bound stays finite so a wedged holder still surfaces as a visible failure, never a hang.
#
# ``STORE_LOCK_TIMEOUT_SECONDS`` is the same defect measured from the other side (independent
# fix, branch wt/t_9f42e621): the queue a caller gets when it does not name its own bound. It is
# kept as the named constant the acceptance of that branch reads, while every production caller
# below still passes its own bound (snapshot 120 s, ledger 2 s, destructive 0) — a single
# "default" for all of them would either stall a turn behind maintenance or refuse a snapshot.
SNAPSHOT_LOCK_TIMEOUT_SECONDS = 120.0
STORE_LOCK_TIMEOUT_SECONDS = 5.0

# Destructive maintenance (clear, clear_legacy) and the periodic prune must NOT queue behind a
# live writer: they are grab-or-skip operations whose refusal is the documented contract.
NONBLOCKING = 0.0

# A best-effort ledger append is bounded far tighter than a snapshot: it runs before every
# write_file/patch, and stalling a turn to record a hash is worse than losing it. Two seconds is
# enough to wait out a sibling ledger write; anything longer is a snapshot, which will finish on
# its own and the ledger mark can be dropped.
LEDGER_LOCK_TIMEOUT_SECONDS = 2.0


def store_lock_path(base: Path) -> Path:
    base = base.resolve()
    return base.with_name(f".{base.name}.lock")


def lock_holder_hint(lock: Path) -> str:
    """Who to blame when ``lock`` could not be taken: the live holder, or that none is visible.

    ``hermes_cli._early_recovery._held_open`` is the one authority on "does a running process
    still own this path" (on Linux it reads every process's fds through /proc, on macOS/BSD it
    asks ``lsof``); a third probe must not grow here. Every answer is honest: a visible holder is
    named with its pid and command line, an unknown one is reported as unknown, and neither is
    invented. The label is folded to one line and clipped — a worker's argv can be a whole script,
    and the failure line ends up in a card comment.
    """
    try:
        from hermes_cli._early_recovery import _held_open

        verdict = _held_open(Path(lock))
    except (ImportError, OSError) as exc:
        # A diagnostic must never replace the failure it explains; log it so a broken probe is
        # visible rather than silently reported as "unknown".
        logging.getLogger(__name__).debug("checkpoint lock holder probe failed: %s", exc, exc_info=True)
        return "holder unknown (probe unavailable)"
    if verdict is True or verdict is None:
        return "holder unknown (the platform could not inspect open files)"
    if verdict is False:
        return "no live process holds a descriptor on the lock file"
    label = " ".join(str(verdict).split())
    return f"held by {label[:120]}{'…' if len(label) > 120 else ''}"


@contextmanager
def store_lock(base: Path, *, timeout: float | None = NONBLOCKING, purpose: str = "operation"):
    """Serialize whole operations, including GC and clear, across processes.

    ``timeout`` is how long to wait for a holder before failing. ``NONBLOCKING`` (0) keeps the
    original grab-or-refuse behaviour for destructive callers; a positive value lets an
    interactive snapshot ride out a sibling snapshot. ``None`` waits forever and is reserved for
    callers that must eventually run. Callers that name no bound keep the fail-fast default on
    purpose: ``checkpoint_maintenance.clear_all`` and ``data_cleanup_holders`` must not queue
    behind a live writer (measured contract, ``test_destructive_maintenance_does_not_queue``).

    ``pm.filesystem.lock_path`` does the waiting: besides the bounded retry it re-checks that the
    held descriptor is still the file at the path, so a lock file unlinked while held cannot hand
    two processes "the" lock.
    """
    from pm.filesystem import lock_path

    base.parent.mkdir(parents=True, exist_ok=True)
    # Outside base so clear_all and legacy migration cannot replace its inode.
    lock = store_lock_path(base)
    started = time.monotonic()
    fd = lock_path(lock, timeout=timeout, create_dir=True)
    waited = time.monotonic() - started
    if fd is None:
        # Named, not anonymous: a bare "store is busy" cost a whole card's rollback points and
        # left the operator with no way to tell a wedged holder from a dead-lock file.
        gave_up = (
            f"; gave up after {waited:.1f}s of waiting" if timeout is not None else ""
        )
        raise PruneError(
            f"checkpoint store is busy: {base} — waited {waited:.1f}s for {purpose}"
            f"{gave_up}; {lock_holder_hint(lock)} ({lock})"
        )
    try:
        if waited >= 0.5:
            # Honest record: a snapshot that took 12 s of someone else's ``git add`` is a fact the
            # operator needs, not a silent success.
            logger.info(
                "checkpoint store lock: waited %.1fs for %s on %s", waited, purpose, base
            )
        yield
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Pruner:
    run_git: Callable
    store: Path
    cwd: str
    timeout: int
    dir_size: Callable[[Path], int]
    refs_prefix: str
    repack_interval_seconds: int = REPACK_MIN_INTERVAL_SECONDS

    def _git(self, args: list[str], **kwargs) -> str:
        ok, output, error = self.run_git(args, self.store, self.cwd, **kwargs)
        if not ok:
            raise PruneError(f"checkpoint {args[0]} failed: {error}")
        return output

    def reclaim(self) -> None:
        """Full ``git gc`` — tens of seconds on a GB store, at most once per
        ``repack_interval_seconds``. A ref rewrite that ran without it leaves a marker
        so the next eligible reclaim re-runs it. The interval is marker-bounded here (by
        default 24 h), not just on the periodic caller, so a burst of over-cap visits can
        never rewrite the whole pack more than once per day; a throttled call still
        expires the reflog and leaves ``.gc-pending`` for the next eligible run."""
        self._git(["reflog", "expire", "--expire=now", "--all"])
        marker = self.store / REPACK_MARKER_NAME
        if not self.gc_repack_eligible(marker):
            # Defer the expensive repack to the next eligible run. Keep (or set) the
            # ``.gc-pending`` flag so a change that reached us still gets reclaimed by the
            # next eligible reclaim; the cheap ref rewrite is never thickened.
            self._mark_gc_pending()
            return
        self._git(["gc", "--prune=now", "--quiet"], timeout=self.timeout * 3)
        # Bare stores must remain usable when gc packs all refs.
        for name in ("refs/heads", "branches"):
            (self.store / name).mkdir(parents=True, exist_ok=True)
        try:
            self._write_repack_marker(marker)
        except OSError:
            pass
        try:
            (self.store / GC_PENDING_NAME).unlink()
        except OSError:
            pass

    def gc_repack_eligible(self, marker: Path) -> bool:
        """True when a whole-pack repack is due: no marker yet, or the last one is older
        than ``repack_interval_seconds``."""
        if self.repack_interval_seconds <= 0:
            return True
        try:
            last = float(marker.read_text(encoding="utf-8-sig").strip())
        except (OSError, ValueError):
            return True
        return time.time() - last >= self.repack_interval_seconds

    def _write_repack_marker(self, marker: Path) -> None:
        marker.write_text(str(time.time()), encoding="utf-8")

    def gc_pending(self) -> bool:
        return (self.store / GC_PENDING_NAME).exists()

    def _mark_gc_pending(self) -> None:
        try:
            (self.store / GC_PENDING_NAME).touch()
        except OSError:
            pass

    def _commits(self, ref: str) -> list[str]:
        commits = self._git(["rev-list", "--reverse", ref]).splitlines()
        if not commits:
            raise PruneError(f"checkpoint ref has no readable history: {ref}")
        return commits

    def _rewrite(self, ref: str, original: list[str], keep: list[str], *, gc: bool) -> None:
        parent = None
        for sha in keep:
            metadata = self._git(["log", "-1", "--format=%T%x00%aI%x00%cI%x00%B", sha])  # whole body: keeps the take-time line
            fields = metadata.split("\x00", 3)
            if len(fields) != 4:
                raise PruneError(f"invalid checkpoint metadata: {sha}")
            tree, author_date, committer_date, message = fields
            args = ["commit-tree", tree, "--no-gpg-sign", "-m", message]
            if parent is not None:
                args += ["-p", parent]
            parent = self._git(args, extra_env={"GIT_AUTHOR_DATE": author_date, "GIT_COMMITTER_DATE": committer_date})
            if not parent:
                raise PruneError("commit-tree returned no checkpoint identity")
        if parent is None:
            raise PruneError("cannot remove a project's last snapshot")
        # Never overwrite a snapshot published since we read this history.
        self._git(["update-ref", ref, parent, original[-1]])
        if gc:
            self.reclaim()
        else:
            self._mark_gc_pending()

    def trim(self, ref: str, keep_count: int) -> None:
        """Snapshot-count budget on the checkpoint-take path: rewrites the ref, defers the gc."""
        commits = self._commits(ref)
        keep_count = max(1, keep_count)
        if len(commits) > keep_count:
            self._rewrite(ref, commits, commits[-keep_count:], gc=False)

    def drop_one_round(self, cap_bytes: int) -> bool:
        """Over the cap on the take path: drop the oldest snapshot of every project once and
        defer the gc. One round per checkpoint converges over turns; the full loop measured
        against an unchanging pack once flattened every project to a single snapshot."""
        if cap_bytes <= 0 or self.dir_size(self.store) <= cap_bytes:
            return False
        changed = False
        for ref in self._git(["for-each-ref", "--format=%(refname)", self.refs_prefix]).splitlines():
            commits = self._commits(ref)
            if len(commits) > 1:
                self._rewrite(ref, commits, commits[1:], gc=False)
                changed = True
        return changed

    def enforce_size(self, cap_bytes: int) -> bool:
        """Periodic size-cap prune. A snapshot cut only frees a byte when a following whole-pack
        ``git gc`` prunes it out of the pack, and that repack is bounded to one per
        ``repack_interval_seconds``. So: while the repack is throttled, cut nothing — every cut
        now would hollow projects toward a single snapshot for space the next eligible repack
        frees anyway (the review's 8,8 -> 1,1 data loss), and the honest answer is "not fitting
        yet". When the repack is due, cut the oldest snapshot of the first project that still
        has history, run that single allowed repack, and measure the post-repack pack.
        A failed Git step raises immediately."""
        if cap_bytes <= 0 or self.dir_size(self.store) <= cap_bytes:
            return True
        if not self.gc_repack_eligible(self.store / REPACK_MARKER_NAME):
            return False
        for ref in self._git(["for-each-ref", "--format=%(refname)", self.refs_prefix]).splitlines():
            commits = self._commits(ref)
            if len(commits) <= 1:
                continue
            # One cut, then the one allowed repack; after it the pack cannot shrink again this
            # pass, so the reachable set after this repack is the honest decision.
            self._rewrite(ref, commits, commits[1:], gc=True)
            return self.dir_size(self.store) <= cap_bytes
        return self.dir_size(self.store) <= cap_bytes
