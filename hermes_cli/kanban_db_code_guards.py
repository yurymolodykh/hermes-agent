"""Two machine guards that stop a code card from losing its work silently.

Both exist because a card (`t_f73bae50`) reported a commit that had never reached the
repository: the worker ran 44 green tests in a disposable scratch directory, reported
`4e80b1731155`, and completion cleaned the directory up — the commit, the files and the
report were all gone while the handoff was honest.

1. **Reported-commit gate** (:func:`verify_reported_commits`). A handoff that names a
   commit must name one that exists *as an object* in a repository we can see, and that
   is reachable from some ref (a dangling object is garbage for ``git gc``). Checked
   across **every** candidate repo, not one: part of the board's cards legitimately live
   in the ops repository, and a single-repo check would refuse them (probe: 17 of 18
   historical handoffs resolve, in both trees; `t_e7b45598`'s `a861733` is an ops commit,
   `t_40d830b1`'s branch is already deleted after a merge though the commit is reachable).

   The claim is read from the structured handoff (``metadata`` keys) **and** from the
   handoff prose (:func:`reported_prose_commits`). Prose is the rarer channel, not the
   common one: across the board's history code profiles carry 87 structured claims against
   11 prose ones. ``t_f73bae50`` is the incident that motivated the gate at all, not an
   example of prose slipping through: it closed on 01.12 08:26, twelve hours before the
   first gate existed, and its phantom sha (``4e80b1731155``) was in ``metadata.commit``
   and the attached report, never in its ``summary``/``result``. Reading prose is a
   forward-looking safety net — 11 historical prose claims, 0 of them phantom. Prose is
   read narrowly, because a false refusal is its own failure: only full 40-hex ids, only
   next to a claim marker (``commit``, ``коммит``, ``sha``, ``хед``) on the same line or
   inside the same paragraph, only for
   code profiles (a document card quoting a sha is not claiming one), and a hash any repo
   simply *holds* is never a refusal.

2. **Code-card branch guard** (:func:`code_card_workspace_kind`). A development profile's
   card created without an explicit workspace kind gets a **worktree** (and therefore a
   branch), never the disposable scratch directory whose cleanup deletes the work — or,
   with no repository to anchor it, an outright refusal.

Fail-open is deliberate and narrow: when no candidate repository exists at all (throwaway
boards, unit-test fixtures) there is nothing to verify against, and a gate that invents a
refusal would break every other card. The live board always has its repository.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

#: Handoff keys that carry a commit id. ``commit`` is what every real handoff uses;
#: ``commit_sha`` is the alias some cards have emitted.
COMMIT_KEYS = ("commit", "commit_sha", "commits")

#: A full git object id. Abbreviated ids (``4b0cf32``, ``4e80b1731155``) are deliberately
#: not read from prose: they are what a handoff quotes when it is *narrating* something
#: (a merge, a sibling card) and git resolves them ambiguously across repositories.
FULL_SHA_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])")

#: Words that turn a neighbouring hash into a claim rather than a quotation. ``хед`` is
#: bounded on both sides: «в хедере указан <sha>» is a narrative, not a claim.
CLAIM_MARKER_RE = re.compile(r"(?i)(?:\bcommit|\bcommits|\bкоммит|\bsha\b|\bхед\b)")

#: How far from the hash a marker still counts as "next to it" inside one paragraph.
CLAIM_WINDOW = 200

#: Prose fields a handoff claim may appear in, in reading order.
PROSE_FIELDS = ("result", "summary")

#: The refusal text the board contract names verbatim.
COMMIT_MISSING_MESSAGE = "заявленный коммит не найден в репозитории"

#: Development profiles: their cards edit code, so a disposable directory is a loss.
DEFAULT_CODE_PROFILES = ("02-hermes-platform", "03-software-engineer", "15-sre-qa")
CODE_CARD_NEEDS_BRANCH_MESSAGE = "код-карточке нужна ветка"

#: Body marker a code-profile card uses to say it will NOT change platform code.
#: A code profile's card keeps a full tree copy (``worktree``) by DEFAULT — losing
#: a branch because a directory was disposable is a far worse failure than paying
#: for one extra copy. A measurement/read-only card that changes no code carries
#: the opt-out line and lands in the shared/temp ``scratch`` dir instead
#: (t_93eecffb). Opt-out is deliberate: forgetting the line costs a copy, never
#: work.
BODY_NO_TREE_MARKER = "БЕЗ-КОПИИ-ДЕРЕВА: ДА"


def body_marks_no_tree(body: Optional[str]) -> bool:
    """True when *body* opts the card out of a tree copy.

    The check is exact and case/whitespace-insensitive on the marker line, so an
    affirmative opt-out anywhere in the body keeps the code profile's card on
    ``scratch``. Any other value (or absence) means the card may edit code and
    keeps its own checkout.
    """
    if not body:
        return False
    marker = BODY_NO_TREE_MARKER.split(":", 1)[1].strip().lower()
    for line in body.splitlines():
        if ":" not in line:
            continue
        head, value = line.split(":", 1)
        if head.strip().lower() == "без-копии-дерева" and value.strip().lower() == marker:
            return True
    return False


class ReportedCommitError(ValueError):
    """A handoff names a commit that no visible repository holds.

    A ``ValueError`` so tool error handlers treat it as recoverable: the worker can fix
    the claim (or the missing push) and complete again.
    """

    def __init__(self, task_id: str, commit: str, detail: str):
        self.task_id = task_id
        self.commit = commit
        self.detail = detail
        super().__init__(
            f"{COMMIT_MISSING_MESSAGE}: {commit} ({detail}) — карточка {task_id} не закрыта"
        )


def _git(cwd: Path, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    """``git -C cwd args`` with hooks/filters disabled; never raises on a non-zero exit."""
    from hermes_cli._subprocess_compat import noninteractive_repo_git_env

    env = noninteractive_repo_git_env(cwd)
    if env is None:
        return subprocess.CompletedProcess(["git", "-C", str(cwd), *args], 1, "", "git env unavailable")
    try:
        return subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
            stdin=subprocess.DEVNULL, env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # health: allow BLE001 -- a failed probe is "unknown"
        return subprocess.CompletedProcess(["git", "-C", str(cwd), *args], 1, "", str(exc))


def _common_repo(path: Path) -> Optional[Path]:
    """The main repository behind *path* (for a linked worktree: its common dir).

    A card worktree shares commit objects with the checkout it was cut from, so the
    common dir — not the worktree path — is what can answer "do we hold this object".
    """
    proc = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text:
        return None
    common = Path(text)
    return common.parent if common.name == ".git" else common


def _ops_root() -> Optional[Path]:
    """The ops working repository, where a legitimate share of code cards lands.

    Gated on the checkout existing, not on which board is asking: a copy of the live
    board (an acceptance run) must see it exactly as production does, and a board whose
    commit sits in ops must verify. Tests stay isolated by pinning ``OPS_ROOT`` to a
    fixture repo; with no such checkout (CI, a fresh host) there is nothing extra to
    check, which is the correct answer there too.
    """
    raw = os.environ.get("OPS_ROOT")
    if not raw:
        raw = "/home/hermes/workspaces/01-orchestrator/ops"
    path = Path(raw).expanduser()
    return path if path.is_dir() else None


def candidate_repos(
    workspace_path: Optional[str], board_default_workdir: Optional[str],
    extra: Iterable[str] = (), *, live_board: bool = True,
) -> list[Path]:
    """Every repository a reported commit may legitimately live in, deduplicated."""
    found: list[Path] = []
    ops = _ops_root()
    for raw in (workspace_path, board_default_workdir, *extra, str(ops or "")):
        if not raw:
            continue
        path = Path(raw).expanduser()
        if not path.exists():
            continue
        repo = _common_repo(path)
        if repo is None:
            continue
        key = str(repo)
        if key not in {str(p) for p in found}:
            found.append(repo)
    return found


def _commit_state(repo: Path, commit: str) -> str:
    """``missing`` (no such object), ``reachable`` (on some ref), ``dangling`` (neither)."""
    if _git(repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        return "missing"
    refs = _git(repo, "for-each-ref", f"--contains={commit}", "--format=%(refname)")
    if refs.returncode == 0 and (refs.stdout or "").strip():
        return "reachable"
    return "dangling"


def _object_exists(repo: Path, sha: str) -> bool:
    """Does the repository hold *sha* at all — as any object kind?

    Prose claims are judged on presence only (:func:`verify_reported_commits`): a card
    legitimately names a tree ("merge-коммит X, дерево Y") or a blob ("sha Z — blob
    содержимого AGENTS.md"), and rule 3 of the contract says an object that exists
    anywhere is skipped silently, whatever its type. ``cat-file -e`` resolves the sha
    against whatever object it is; no ``^{commit}`` peeling, which would turn trees and
    blobs into "missing" and refuse an honest handoff.
    """
    return _git(repo, "cat-file", "-e", sha).returncode == 0


def _branch_contains(repo: Path, branch: str, commit: str) -> bool:
    return _git(repo, "merge-base", "--is-ancestor", commit, f"refs/heads/{branch}").returncode == 0


def reported_commits(metadata: Any) -> list[str]:
    """Commit ids a handoff claims, in declaration order, deduplicated."""
    if not isinstance(metadata, dict):
        return []
    values: list[str] = []
    for key in COMMIT_KEYS:
        raw = metadata.get(key)
        if isinstance(raw, str) and raw.strip():
            values.append(raw.strip())
        elif isinstance(raw, (list, tuple)):
            values.extend(str(item).strip() for item in raw if str(item).strip())
    return list(dict.fromkeys(values))


@dataclass(frozen=True)
class ProseClaim:
    """A full-length hash that the handoff prose presents as *its* commit."""

    commit: str
    field: str
    where: str


def _paragraph_bounds(text: str, start: int) -> tuple[int, int]:
    """The blank-line-delimited paragraph around *start* (``(begin, end)``)."""
    begin = text.rfind("\n\n", 0, start)
    begin = 0 if begin < 0 else begin + 2
    end = text.find("\n\n", start)
    return begin, (len(text) if end < 0 else end)


def _near_marker(text: str, start: int, end: int, lo: int, hi: int) -> bool:
    """Is a claim marker within :data:`CLAIM_WINDOW` characters of ``text[start:end]``?"""
    reach_lo, reach_hi = max(lo, start - CLAIM_WINDOW), min(hi, end + CLAIM_WINDOW)
    return any(m.start() >= reach_lo and m.end() <= reach_hi
               for m in CLAIM_MARKER_RE.finditer(text, reach_lo, reach_hi))


def reported_prose_commits(text: Optional[str], field: str = "result") -> list[ProseClaim]:
    """Full 40-hex ids the prose names as a commit claim.

    A hash counts only when a claim marker (``commit``/``коммит``/``sha``/``хед``) sits
    within the same *line*, or within :data:`CLAIM_WINDOW` characters inside the same
    paragraph. Everything else is a quotation — a card narrating a merge, a sibling's sha
    in a "контекст" section, an abbreviation like ``4b0cf32`` — and must not be gated,
    because a refusal on quoted text breaks honest cards.
    """
    if not text:
        return []
    claims: list[ProseClaim] = []
    for match in FULL_SHA_RE.finditer(text):
        start, end = match.span()
        line_begin = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", start)
        line_end = len(text) if line_end < 0 else line_end
        if not _near_marker(text, start, end, line_begin, line_end):
            para_begin, para_end = _paragraph_bounds(text, start)
            if not _near_marker(text, start, end, para_begin, para_end):
                continue
        excerpt = " ".join(text[line_begin:line_end].split())
        claims.append(ProseClaim(match.group(0), field, excerpt[:160]))
    return claims


def _task_row(conn, task_id: str):
    return conn.execute(
        "SELECT workspace_path, branch_name, workspace_kind, assignee, "
        "result FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()


def verify_reported_commits(
    conn, task_id: str, metadata: Any, *, board: Optional[str] = None,
    live_board: Optional[bool] = None,
    result: Optional[str] = None, summary: Optional[str] = None,
) -> Optional[dict]:
    """Refuse a handoff whose commit no repository holds; returns the verdict.

    Reads claims from the structured handoff *and* from the handoff prose
    (:func:`reported_prose_commits`, code profiles only). Returns ``None`` when nothing
    was claimed (the common case) or when no candidate repository exists (nothing to
    verify against). Raises :class:`ReportedCommitError` when a claimed commit is absent
    everywhere, or when a ``metadata`` claim exists only as a dangling object that
    ``git gc`` would delete.

    Prose claims are held to a weaker rule on purpose: a hash that exists in any visible
    repository — as **any** object kind (commit, tree, blob, tag) and even if it is
    dangling — is accepted, because the prose is the weaker evidence, a handoff
    legitimately names the tree beside its merge commit or a blob as byte evidence, and a
    false refusal on a card narrating its history costs more than the leftover-object risk.
    """
    claims = reported_commits(metadata)
    row = _task_row(conn, task_id)
    workspace_path = row["workspace_path"] if row else None
    meta_branch = metadata.get("branch") if isinstance(metadata, dict) else None
    branch = (row["branch_name"] if row else None) or meta_branch
    board_default = None
    extra: list[str] = []
    prose_claims: list[ProseClaim] = []
    profile_guarded = False
    try:
        from hermes_cli.kanban_db_boards import read_board_metadata
        from hermes_cli.config import load_config_readonly

        board_default = (read_board_metadata(board).get("default_workdir") or "") or None
        guard = ((load_config_readonly().get("kanban") or {}).get("code_card_guards") or {})
        extra = [str(p) for p in (guard.get("repos") or []) if str(p).strip()]
        if guard.get("enabled") is False:
            return None
        assignee = (row["assignee"] if row else None) or ""
        profile_guarded = assignee.strip() in code_profiles(guard)
    except Exception:  # health: allow BLE001 -- config/board metadata are advisory here
        pass
    if not claims and not profile_guarded:
        return None
    if profile_guarded:
        fields = {"result": result if result is not None else (row["result"] if row else None),
                  "summary": summary}
        for name in PROSE_FIELDS:
            prose_claims.extend(reported_prose_commits(fields.get(name), name))
    if not claims and not prose_claims:
        return None
    if live_board is None:
        from hermes_cli.kanban_db import _conn_db_path, path_is_live_board

        live_board = path_is_live_board(_conn_db_path(conn))
    repos = candidate_repos(workspace_path, board_default, extra, live_board=live_board)
    if not repos:
        return None
    verdicts = {}
    for commit in claims:
        states = {str(repo): _commit_state(repo, commit) for repo in repos}
        verdicts[commit] = states
        if "reachable" in states.values():
            continue
        detail = (
            "объект не найден ни в одном репозитории: " + ", ".join(sorted(states))
            if "missing" in states.values()
            else "объект есть, но не достижим ни из одной ссылки (его удалит git gc): "
            + ", ".join(sorted(states))
        )
        raise ReportedCommitError(task_id, commit, detail)
    for claim in prose_claims:
        if claim.commit in verdicts:
            continue
        holders = [str(repo) for repo in repos if _object_exists(repo, claim.commit)]
        verdicts[claim.commit] = {str(repo): ("present" if str(repo) in holders else "missing")
                                  for repo in repos}
        if holders:
            continue  # exists somewhere — as commit, tree, blob, tag: not a lost claim
        detail = (
            f"объект не найден ни в одном репозитории (найден в тексте сдачи, поле "
            f"{claim.field}: «{claim.where}»): " + ", ".join(sorted(verdicts[claim.commit]))
        )
        raise ReportedCommitError(task_id, claim.commit, detail)
    # Advisory only: a card's auto-generated ``wt/<id>`` branch is deleted once its
    # work is merged (probe: t_40d830b1), so a deleted branch is not a lost commit.
    on_branch = True
    if branch:
        for commit in claims:
            holder = next((r for r in repos if _commit_state(r, commit) == "reachable"), None)
            if holder is not None and not _branch_contains(holder, str(branch), commit):
                on_branch = False
    return {"commits": claims, "repos": [str(r) for r in repos], "on_declared_branch": on_branch}


def code_profiles(guard: dict) -> tuple[str, ...]:
    listed = guard.get("profiles")
    if isinstance(listed, (list, tuple)) and listed:
        return tuple(str(p) for p in listed)
    return DEFAULT_CODE_PROFILES


def code_card_workspace_kind(
    conn, *, assignee: Optional[str], board: Optional[str], live_board: bool,
    body: Optional[str] = None,
):
    """Workspace kind for a code profile's card created without an explicit one.

    A development profile's card usually edits code, and such a card must not land
    in the disposable scratch directory: that directory is deleted on completion,
    taking an unmerged branch and its commit with it. Returns ``"worktree"`` (the
    card gets ``wt/<id>`` and its own checkout) whenever the board names a
    repository to anchor it, raises ``ValueError`` when no anchor exists on the
    live board, and keeps ``"scratch"`` for every card that does not change code —
    a code profile's measurement/read-only card that carries the opt-out line in
    its body included (t_93eecffb). Opt-out rather than opt-in on purpose: a
    forgotten marker costs one redundant copy, while the opposite default silently
    loses a finished branch.
    """
    if not live_board:
        return "scratch"
    profile = (assignee or "").strip()
    anchor = None
    try:
        from hermes_cli.kanban_db_boards import read_board_metadata
        from hermes_cli.config import load_config_readonly

        guard = ((load_config_readonly().get("kanban") or {}).get("code_card_guards") or {})
        if guard.get("enabled") is False:
            return "scratch"
        if profile not in code_profiles(guard):
            return "scratch"
        if body_marks_no_tree(body):
            return "scratch"
        anchor = (read_board_metadata(board).get("default_workdir") or "").strip() or None
    except Exception:  # health: allow BLE001 -- unreadable config cannot justify a refusal
        return "scratch"
    if not anchor:
        anchor = str(_ops_root() or "") or None
    if anchor and _common_repo(Path(anchor).expanduser()) is not None:
        return "worktree"
    raise ValueError(
        f"{CODE_CARD_NEEDS_BRANCH_MESSAGE}: карточка профиля {profile} правит код, а у доски "
        f"{board or 'default'!r} нет default_workdir с git-репозиторием. Задай "
        "workspace_kind='worktree' с workspace_path (репозиторий) или создай карточку "
        "в проекте (project=...); одноразовый каталог для такой карточки — гарантированная "
        "потеря работы при уборке."
    )
