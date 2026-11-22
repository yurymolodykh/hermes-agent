"""Independent re-probe for card t_9be97024 (reviewer's own tooling, not the implementer's).

Checks, on the branch wt/t_61269209 checked out at t_61269209:
  A. each of the five _take() refusal stages -> exactly one notice naming that stage
  B. routine skips ("no changes", "empty tree") -> zero notices, no failure record
  C. preflight git add refusal does not overwrite the retry path's more specific record
  D. real SIGKILL while a lock is held -> the *next* run's checkpoint lands
  E. a lock held by a live process is never removed
  F. `hermes checkpoints locks --all-profiles` on the real fleet is read-only and clean
  G. `--clean` on a synthetic two-profile root journals one line per profile
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WT = Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_61269209")
sys.path.insert(0, str(WT))

results: dict = {}


def fresh_base(tag: str) -> Path:
    base = Path(tempfile.mkdtemp(prefix=f"probe-{tag}-", dir=os.environ["TMPDIR"])) / "checkpoints"
    import tools.checkpoint_manager as cpm
    cpm.CHECKPOINT_BASE = base
    return base


def make_project(tag: str) -> Path:
    d = Path(tempfile.mkdtemp(prefix=f"work-{tag}-", dir=os.environ["TMPDIR"]))
    (d / "main.py").write_text("print('x')\n", encoding="utf-8")
    return d


import tools.checkpoint_manager as cpm  # noqa: E402


# ---------------------------------------------------------------- A / B / C
def stage_probe() -> dict:
    """Inject a refusal at each stage; assert 1 notice + matching last_failure stage."""
    stages = {
        "unstage excluded": lambda a: a[:2] == ["ls-files", "--cached"]
        and any(x.startswith("--exclude-from=") for x in a),
        "oversize cleanup": lambda a: a == ["ls-files", "--cached", "-z"],
        "git write-tree": lambda a: a == ["write-tree"],
        "git commit-tree": lambda a: a[:1] == ["commit-tree"],
        "git update-ref": lambda a: a[:1] == ["update-ref"],
    }
    out = {}
    for stage, pred in stages.items():
        fresh_base("s")
        proj = make_project("s")
        real = cpm._run_git
        notices: list[str] = []

        def fake(args, *rest, **kw):
            if pred(list(args)):
                return False, "", f"injected refusal for {stage}"
            return real(args, *rest, **kw)

        mgr = cpm.CheckpointManager(enabled=True, max_snapshots=50)
        mgr.notice_callback = notices.append
        cpm._run_git = fake
        try:
            ok = mgr.ensure_checkpoint(str(proj), "probe")
        finally:
            cpm._run_git = real
        fail = mgr.lock_report()["last_failure"]
        out[stage] = {
            "taken": ok,
            "notice_count": len(notices),
            "notice_names_stage": any(stage in n for n in notices),
            "last_failure_stage": (fail or {}).get("stage"),
            "notice": notices[0][:160] if notices else "",
        }

    # benign skips
    benign = {}
    fresh_base("b")
    proj = make_project("b")
    mgr = cpm.CheckpointManager(enabled=True)
    notices2: list[str] = []
    mgr.notice_callback = notices2.append
    first = mgr.ensure_checkpoint(str(proj), "one")          # creates ref
    mgr.new_turn()
    second = mgr.ensure_checkpoint(str(proj), "no changes")  # no changes -> silent
    benign["first_taken"] = first
    benign["second_taken"] = second
    benign["notices"] = notices2
    benign["last_failure"] = mgr.lock_report()["last_failure"]

    fresh_base("e")
    empty = Path(tempfile.mkdtemp(prefix="empty-", dir=os.environ["TMPDIR"]))
    mgr2 = cpm.CheckpointManager(enabled=True)
    n3: list[str] = []
    mgr2.notice_callback = n3.append
    r = mgr2.ensure_checkpoint(str(empty), "empty tree")
    benign["empty_tree"] = {"taken": r, "notices": n3,
                            "last_failure": mgr2.lock_report()["last_failure"]}
    return {"stages": out, "benign": benign}


def preflight_record_probe() -> dict:
    """A refused `git add` must not replace the retry path's 'git add (index lock held)'."""
    fresh_base("p")
    proj = make_project("p")
    mgr = cpm.CheckpointManager(enabled=True)
    seen: list[str] = []
    mgr.notice_callback = seen.append
    mgr._record_failure(str(proj), "git add (index lock held)", "File exists: indexes/x.lock")
    mgr._record_stage_failure(str(proj), "generic git add failure")
    return {"stage": mgr.lock_report()["last_failure"]["stage"],
            "kept_specific": mgr.lock_report()["last_failure"]["stage"] == "git add (index lock held)"}


# ---------------------------------------------------------------- D / E
def crash_probe() -> dict:
    """A real `git` killed with SIGKILL while it holds the index lock; next run must checkpoint."""
    base = fresh_base("c")
    proj = make_project("c")
    mgr = cpm.CheckpointManager(enabled=True)
    assert mgr.ensure_checkpoint(str(proj), "before-crash"), "seed checkpoint failed"
    store = cpm._store_path(base)
    index_file = cpm._index_path(store, cpm._project_hash(str(proj)))
    lock = index_file.with_name(index_file.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    # a real git process that keeps a live lock: hold it via GIT_INDEX_FILE + a sleep-y hook
    env = dict(os.environ)
    env["GIT_DIR"] = str(store)
    env["GIT_INDEX_FILE"] = str(index_file)
    victim = subprocess.Popen(
        ["git", "update-index", "--index-info"], stdin=subprocess.PIPE, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(proj), start_new_session=True)
    deadline = time.time() + 10
    while time.time() < deadline and not lock.exists():
        time.sleep(0.05)
    lock_existed = lock.exists()
    os.killpg(os.getpgid(victim.pid), signal.SIGKILL)
    victim.wait(timeout=10)
    lock_survived = lock.exists()
    (proj / "main.py").write_text("print('after crash')\n", encoding="utf-8")
    mgr2 = cpm.CheckpointManager(enabled=True)
    notes: list[str] = []
    mgr2.notice_callback = notes.append
    taken = mgr2.ensure_checkpoint(str(proj), "after-crash")
    listed = mgr2.list_checkpoints(str(proj))
    return {
        "victim_rc": victim.returncode,
        "lock_existed_before_kill": lock_existed,
        "lock_survived_kill": lock_survived,
        "lock_after_next_run": lock.exists(),
        "checkpoint_taken_after_crash": taken,
        "checkpoint_count": len(listed),
        "notices": notes[:3],
        "released": mgr2.lock_report()["released"],
    }


def live_holder_probe() -> dict:
    """A lock held open by a live process must be kept (never removed)."""
    base = fresh_base("h")
    proj = make_project("h")
    cpm.CheckpointManager(enabled=True).ensure_checkpoint(str(proj), "seed")
    store = cpm._store_path(base)
    index_file = cpm._index_path(store, cpm._project_hash(str(proj)))
    lock = index_file.with_name(index_file.name + ".lock")
    env = dict(os.environ)
    env["GIT_DIR"] = str(store)
    env["GIT_INDEX_FILE"] = str(index_file)
    holder = subprocess.Popen(["git", "update-index", "--index-info"],
                              stdin=subprocess.PIPE, env=env, cwd=str(proj),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 10
    while time.time() < deadline and not lock.exists():
        time.sleep(0.05)
    stamp = time.time() - 7200
    os.utime(lock, (stamp, stamp))
    from tools.checkpoint_locks import release_dead_lock, sweep_index_locks
    res = sweep_index_locks(store, journal=False)
    released = release_dead_lock(lock, store=store, journal=False)
    out = {
        "holder_pid": holder.pid,
        "lock_exists": lock.exists(),
        "sweep_removed": res.removed_paths,
        "sweep_kept_reason": [d.reason for d in res.kept],
        "release_dead_lock_returned": released,
        "lock_still_present": lock.exists(),
    }
    holder.kill()
    holder.wait(timeout=10)
    try:
        lock.unlink()
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- F
def fleet_report_probe() -> dict:
    """Read-only fleet report on the real install; must report zero removable locks."""
    py = "/home/hermes/.hermes/installs/019d0d114d22b7e6/environments/4831fa747fdf4be5bdbe97803c50d69e/venv/bin/python"
    env = dict(os.environ)
    env["PYTHONPATH"] = "/home/hermes/t72venv/lib/python3.14/site-packages"
    env.pop("HERMES_KANBAN_TASK", None)
    before = {}
    root = Path("/home/hermes/.hermes")
    for j in sorted((root).glob("profiles/*/checkpoints/lock-sweep.jsonl")) + [root / "checkpoints/lock-sweep.jsonl"]:
        if j.exists():
            before[str(j)] = j.stat().st_size
    proc = subprocess.run([py, "-m", "hermes_cli.main", "checkpoints", "locks", "--all-profiles"],
                          cwd=str(WT), env=env, capture_output=True, text=True, timeout=180)
    after = {}
    for j in sorted((root).glob("profiles/*/checkpoints/lock-sweep.jsonl")) + [root / "checkpoints/lock-sweep.jsonl"]:
        if j.exists():
            after[str(j)] = j.stat().st_size
    return {"rc": proc.returncode, "stdout_tail": proc.stdout.strip().splitlines()[-14:],
            "stderr_tail": proc.stderr.strip().splitlines()[-4:],
            "journal_sizes_unchanged": before == after,
            "journals": {k: v for k, v in after.items()}}


# ---------------------------------------------------------------- G
def clean_journal_probe() -> dict:
    """`--clean` on a synthetic two-profile root: removes both, one journal line per profile."""
    root = Path(tempfile.mkdtemp(prefix="fleetroot-", dir=os.environ["TMPDIR"]))
    (root / "checkpoints").mkdir()
    made = []
    for profile in ("p1", "p2"):
        base = root / "profiles" / profile / "checkpoints"
        store = base / "store"
        (store / "indexes").mkdir(parents=True)
        lock = store / "indexes" / "deadbeef.lock"
        lock.write_bytes(b"")
        old = time.time() - 7200
        os.utime(lock, (old, old))
        made.append((profile, base, lock))
    code = (
        "import sys, json\n"
        "from pathlib import Path\n"
        "import hermes_constants\n"
        f"hermes_constants.get_default_hermes_root = lambda *a, **k: Path({str(root)!r})\n"
        "from hermes_cli.checkpoints import cmd_locks\n"
        "import argparse\n"
        "ns = argparse.Namespace(all_profiles=True, clean=True)\n"
        "rc = cmd_locks(ns)\n"
        "print('RC', rc)\n"
    )
    py = "/home/hermes/.hermes/installs/019d0d114d22b7e6/environments/4831fa747fdf4be5bdbe97803c50d69e/venv/bin/python"
    env = dict(os.environ)
    env["PYTHONPATH"] = "/home/hermes/t72venv/lib/python3.14/site-packages"
    proc = subprocess.run([py, "-c", code], cwd=str(WT), env=env, capture_output=True, text=True, timeout=180)
    per_profile = {}
    for profile, base, lock in made:
        j = base / "lock-sweep.jsonl"
        lines = [json.loads(x) for x in j.read_text().splitlines() if x.strip()] if j.exists() else []
        per_profile[profile] = {"lock_gone": not lock.exists(), "journal_lines": len(lines),
                                "actions": [d.get("action") for d in lines]}
    return {"rc": proc.returncode, "stdout": proc.stdout.strip().splitlines()[-12:],
            "stderr": proc.stderr.strip().splitlines()[-3:], "profiles": per_profile}


if __name__ == "__main__":
    out = {}
    for name, fn in (("stages", stage_probe), ("preflight", preflight_record_probe),
                     ("crash", crash_probe), ("live_holder", live_holder_probe),
                     ("fleet", fleet_report_probe), ("clean", clean_journal_probe)):
        try:
            out[name] = fn()
        except Exception as exc:  # a probe crash is a finding, not a silent skip
            out[name] = {"probe_error": f"{type(exc).__name__}: {exc}"}
        print(f"## {name}: done", file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
