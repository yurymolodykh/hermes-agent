"""Dispatcher and maintenance verbs for ``hermes kanban``: ``dispatch``,
``daemon`` (deprecated standalone loop), ``tail``/``watch`` event streaming,
``gc`` and ``repair``.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_db_workspace as kbw
from hermes_cli.kanban_output import _err, _fmt_ts, _print_json


def _kanban_config() -> dict:
    """``config.yaml`` ``kanban:`` section, or ``{}`` when config can't be loaded."""
    try:
        from hermes_cli.config import load_config
        cfg = load_config()
        return (cfg.get("kanban", {}) if isinstance(cfg, dict) else {}) or {}
    except Exception:
        return {}


def _poll_loop(interval: float, tick) -> int:
    """Run ``tick()`` every ``interval`` seconds (floor 0.1) until Ctrl-C."""
    try:
        while True:
            tick()
            time.sleep(max(0.1, interval))
    except KeyboardInterrupt:
        print("\n(stopped)")
        return 0


def _resolve_failure_limit(cli_value, config_value) -> int:
    """``--failure-limit`` > ``kanban.failure_limit`` > ``DEFAULT_FAILURE_LIMIT``.

    A CLI flag is the more explicit signal; the config is what the operator
    actually wrote in ``config.yaml``; the module default is the last resort.
    Values below 1 fall through, matching the gateway's own sanity floor.
    """
    for candidate in (cli_value, config_value):
        try:
            value = int(candidate)
        except (TypeError, ValueError):
            continue
        if value >= 1:
            return value
    return kbd.DEFAULT_FAILURE_LIMIT


def _kanban_failure_limit_setting():
    """``kanban.failure_limit`` from config, or None when unreadable/unset.

    Reads through :func:`_kanban_config`, the same loader the gateway uses, so
    the CLI dispatch path and the gateway see the SAME threshold; a local
    default here is what made ``hermes kanban dispatch`` run at 2 while
    ``config.yaml`` said 3.
    """
    return _kanban_config().get("failure_limit")


def _cmd_tail(args: argparse.Namespace) -> int:
    last_id = 0
    print(f"Tailing events for {args.task_id}. Ctrl-C to stop.")

    def tick():
        nonlocal last_id
        with kbc.connect_closing() as conn:
            events = kb.list_events(conn, args.task_id)
        for e in events:
            if e.id > last_id:
                pl = f" {e.payload}" if e.payload else ""
                print(f"[{_fmt_ts(e.created_at)}] {e.kind}{pl}", flush=True)
                last_id = e.id

    return _poll_loop(args.interval, tick)


def _dispatch_hold() -> str | None:
    """Why NEW claims must be held right now, or ``None``.

    The same predicate the gateway's embedded dispatcher asks
    (``gateway.kanban_watchers_common._kanban_dispatch_allowed`` →
    ``cron.maintenance_window.effective_hold``): a planned restart's maintenance
    window, an update's own fence, a gateway drain request, or the global pause.

    Without this, the CLI was a second road into the board during a drain: a
    planned restart held the gateway's dispatcher, while ``hermes kanban dispatch``
    (by hand, or from the ``kanban-dispatch-backstop`` cron job) kept claiming
    cards. Live runs never reached zero, so the restart waited out its whole
    window on a board that could not empty — a pseudo-drain that only ever held
    the chat path.

    The gateway's own in-process restart gate is not read here: it is a flag in
    the gateway process and is always false in a fresh CLI process. Fails open
    when a probe is unimportable, exactly like the gateway predicate — a partial
    tree must not wedge the board.
    """
    try:
        from cron.maintenance_window import effective_hold

        reason = effective_hold()
        if reason:
            return str(reason)
    except Exception:
        pass
    try:
        import logging

        from agent.estop import check_paused

        if check_paused("kanban", logging.getLogger(__name__)):
            return "estop_paused"
    except Exception:
        pass
    return None


def _cmd_dispatch(args: argparse.Namespace) -> int:
    # Honour kanban.default_assignee, kanban.max_in_progress,
    # kanban.max_in_progress_per_profile, kanban.max_spawn and
    # kanban.failure_limit with the same semantics as the gateway dispatch path.
    # ``--failure-limit`` stays an explicit opt-in: its parser default (None
    # below) must not mask the config the way a hardcoded DEFAULT_FAILURE_LIMIT
    # did — that silently ran this path at 2 while config.yaml said 3.
    hold = _dispatch_hold()
    if hold and not getattr(args, "ignore_hold", False):
        print(f"dispatch held: {hold} — new cards are not claimed while the install "
              f"is being taken out of service (planned restart / update / drain / pause). "
              f"One pass would refill the drain and the restart could never finish; "
              f"use --ignore-hold to claim anyway.", file=sys.stderr)
        if getattr(args, "json", False):
            _print_json({"held": [hold], "spawned": []}, ascii=True)
        return 2
    if hold:
        print(f"Hold BYPASSED (--ignore-hold): {hold} — claiming new cards anyway",
              file=sys.stderr)
    try:
        from hermes_cli.config import load_config
        _cfg = load_config()
        _kanban_cfg = _cfg.get("kanban", {}) if isinstance(_cfg, dict) else {}
        default_assignee = (_kanban_cfg.get("default_assignee") or "").strip() or None
        max_in_progress_per_profile = kbd._positive_int(
            _kanban_cfg.get("max_in_progress_per_profile"), None
        )
        # Memory-derived default when unset — same fallback the gateway applies.
        max_in_progress = kbd.resolve_max_in_progress(
            kbd._positive_int(_kanban_cfg.get("max_in_progress"), None)
        )
        # CLI --max is the more explicit signal, so it wins over kanban.max_spawn.
        cli_max = getattr(args, "max", None)
        max_spawn = (
            cli_max if cli_max is not None else kbd._positive_int(_kanban_cfg.get("max_spawn"), None)
        )
        failure_limit = _resolve_failure_limit(
            getattr(args, "failure_limit", None), _kanban_cfg.get("failure_limit"),
        )
    except Exception:
        default_assignee = max_in_progress_per_profile = max_in_progress = None
        max_spawn = getattr(args, "max", None)
        failure_limit = _resolve_failure_limit(getattr(args, "failure_limit", None), None)
    with kbc.connect_closing() as conn:
        res = kbd.dispatch_once(
            conn,
            dry_run=args.dry_run,
            max_spawn=max_spawn,
            max_in_progress=max_in_progress,
            failure_limit=failure_limit,
            default_assignee=default_assignee,
            max_in_progress_per_profile=max_in_progress_per_profile,
            ignore_load=bool(getattr(args, "ignore_load", False)),
        )
    if res.load_ignored:
        print("Load fuse BYPASSED (--ignore-load): workers may spawn despite host load",
              file=sys.stderr)
    if res.load_deferred:
        print(f"Load deferred: {res.load_deferred}", file=sys.stderr)
    if getattr(args, "json", False):
        _print_json({
            **{k: getattr(res, k)
               for k in ("reclaimed", "crashed", "timed_out", "stale", "auto_blocked", "promoted",
                         "reaped_terminal_workers")},
            "spawned": [
                {"task_id": tid, "assignee": who, "workspace": ws} for (tid, who, ws) in res.spawned
            ],
            "skipped_unassigned": res.skipped_unassigned,
            "skipped_nonspawnable": res.skipped_nonspawnable,
            "skipped_anonymous": res.skipped_anonymous,
            "skipped_per_profile_capped": [
                {"task_id": tid, "assignee": who, "current": current}
                for (tid, who, current) in res.skipped_per_profile_capped
            ],
            "auto_assigned_default": res.auto_assigned_default,
            "respawn_guarded": [
                {"task_id": tid, "reason": reason}
                for (tid, reason) in res.respawn_guarded
            ],
            "rate_limited": res.rate_limited,
            "key_slot_wait": res.key_slot_wait,
            "skipped_keypool_capped": res.skipped_keypool_capped,
            "skipped_no_capacity": res.skipped_no_capacity,
            "keypool_reaped": res.keypool_reaped,
            "skipped_locked": res.skipped_locked,
            "memory_pressure": res.memory_pressure,
            "load_deferred": res.load_deferred,
            "load_ignored": res.load_ignored,
        }, ascii=True)
        return 0
    print(f"Reclaimed:    {res.reclaimed}")
    if res.reaped_terminal_workers:
        print(f"Reaped workers of finished tasks: {', '.join(res.reaped_terminal_workers)}")
    for label, items in (
        ("Crashed:     ", res.crashed),
        ("Timed out:   ", res.timed_out),
        ("Stale:       ", res.stale),
        ("Auto-blocked:", res.auto_blocked),
    ):
        print(f"{label} {len(items)}")
        if items:
            print(f"  {', '.join(items)}")
    print(f"Promoted:     {res.promoted}")
    print(f"Spawned:      {len(res.spawned)}")
    tag = " (dry)" if args.dry_run else ""
    for tid, who, ws in res.spawned:
        print(f"  - {tid}  ->  {who}  @ {ws or '-'}{tag}")
    if res.auto_assigned_default:
        print(
            f"Auto-assigned to kanban.default_assignee={default_assignee!r}: "
            f"{', '.join(res.auto_assigned_default)}"
        )
    if res.skipped_unassigned:
        print(f"Skipped (unassigned): {', '.join(res.skipped_unassigned)}")
    for tid, who, current in res.skipped_per_profile_capped:
        print(f"Deferred ({who} at per-profile cap, {current} running): {tid}")
    if res.skipped_nonspawnable:
        print(
            f"Skipped (non-spawnable assignee — terminal lane, OK): "
            f"{', '.join(res.skipped_nonspawnable)}"
        )
    if res.skipped_anonymous:
        print(
            f"Skipped (authorless placeholder card on the live board — archive it or "
            f"give it a real author/assignee): {', '.join(res.skipped_anonymous)}"
        )
    for tid, reason in res.respawn_guarded:
        print(f"Guarded ({reason}): {tid}")
    if res.rate_limited:
        print(f"Rate-limited (released to ready, no failure counted): {', '.join(res.rate_limited)}")
    if res.key_slot_wait:
        print("Waited for a free card key (key pool full, no failure counted): "
              f"{', '.join(res.key_slot_wait)}")
    if res.skipped_keypool_capped:
        print(f"Deferred (no free card API key in the key pool): {', '.join(res.skipped_keypool_capped)}")
    if res.skipped_no_capacity:
        print(f"Deferred (no free provider slot): {', '.join(res.skipped_no_capacity)}")
    if res.skipped_locked:
        print("Skipped: another dispatcher holds this board's lock (no writes this tick)")
    if res.memory_pressure:
        print(f"Memory pressure {res.memory_pressure}: new workers restricted this tick")
    return 0


_DAEMON_DEPRECATED = (
    "hermes kanban daemon: DEPRECATED — the dispatcher now runs\ninside the gateway. To use "
    "kanban:\n\n    hermes gateway start       # starts the gateway + embedded dispatcher\n\nReady "
    "tasks will be picked up on the next dispatcher tick\n(default: every 60 seconds). Configure "
    "via config.yaml:\n\n    kanban:\n      dispatch_in_gateway: true      # default\n      "
    "dispatch_interval_seconds: 60\n      failure_limit: 2              # consecutive non-success "
    "attempts before auto-block\n\nRunning both the gateway AND this standalone daemon will\nrace "
    "for claims. If you truly need the old standalone\ndaemon (no gateway available), rerun with "
    "--force."
)


def _cmd_daemon(args: argparse.Namespace) -> int:
    """Deprecated — the dispatcher now runs inside the gateway. Kept so old
    scripts/systemd units get a clear migration message; ``--force`` (hidden
    from --help) keeps the standalone loop for hosts that truly cannot run the
    gateway. The default path exits 2 so nobody accidentally runs two
    dispatchers against the same kanban.db."""
    if not getattr(args, "force", False):
        return _err(_DAEMON_DEPRECATED, 2)

    # Init before printing "started" so the DB path is right and init errors
    # surface immediately.
    kb.init_db()

    pidfile = getattr(args, "pidfile", None)
    if pidfile:
        try:
            Path(pidfile).parent.mkdir(parents=True, exist_ok=True)
            Path(pidfile).write_text(str(os.getpid()), encoding="utf-8")
        except OSError as exc:
            print(f"warning: could not write pidfile {pidfile}: {exc}", file=sys.stderr)

    verbose = bool(getattr(args, "verbose", False))
    print(
        f"Kanban dispatcher running STANDALONE via --force (interval={args.interval}s, "
        f"pid={os.getpid()}). Ctrl-C to stop. NOTE: if a gateway is also running with "
        f"dispatch_in_gateway=true (default), you have two dispatchers racing for claims.",
        file=sys.stderr,
    )

    # Health telemetry: warn when every tick finds ready work but spawns
    # nothing (broken profile, PATH drift, missing venv, credential loss) —
    # the per-task breaker auto-blocks quietly, so the operator needs a signal.
    HEALTH_WINDOW = 6  # ticks (default 30s at interval=5)
    health_state = {"bad_ticks": 0, "last_warn_at": 0, "last_saturated_at": 0}

    def _ready_queue_nonempty() -> bool:
        """Is there a ready+assigned+unclaimed task the dispatcher would spawn for?
        Control-plane lanes pulled via ``claim_task`` are correctly idle, not stuck."""
        try:
            with kbc.connect_closing() as conn:
                return kbd.has_spawnable_ready(conn)
        except Exception:
            return False

    def _on_tick(res):
        ready_pending = bool(res.skipped_unassigned) or _ready_queue_nonempty()
        # Capacity holds (every card key leased / assignee at its per-profile
        # cap) are saturation, not a stall: running workers already prove the
        # host is healthy, so this tick must not advance the "stuck" counter.
        saturated = ready_pending and not res.spawned and kbd.capacity_bound([res])
        if saturated:
            health_state["bad_ticks"] = 0
            now = int(time.time())
            if now - health_state["last_saturated_at"] >= 300:
                held = kbd.describe_suppression([res]) or "capacity"
                print(
                    f"[{_fmt_ts(now)}] INFO dispatcher saturated: ready queue non-empty "
                    f"but every card was deferred by capacity ({held}); workers are "
                    f"running, this is not a stall.",
                    file=sys.stderr, flush=True,
                )
                health_state["last_saturated_at"] = now
        elif ready_pending and not res.spawned:
            health_state["bad_ticks"] += 1
        else:
            health_state["bad_ticks"] = 0
        # Warn once per HEALTH_WINDOW bad ticks, at most every 5 minutes.
        if health_state["bad_ticks"] >= HEALTH_WINDOW:
            now = int(time.time())
            if now - health_state["last_warn_at"] >= 300:
                held = kbd.describe_suppression([res])
                held = f" Last tick held back: {held}." if held else ""
                print(
                    f"[{_fmt_ts(now)}] WARN dispatcher stuck: ready queue non-empty for "
                    f"{health_state['bad_ticks']} consecutive ticks but 0 workers spawned "
                    f"successfully.{held} Check profile health (venv, PATH, credentials) and `hermes "
                    f"kanban list --status ready` / `hermes kanban list --status blocked` for "
                    f"recent spawn_failed tasks.",
                    file=sys.stderr, flush=True,
                )
                health_state["last_warn_at"] = now
        if not verbose:
            return
        did_work = (
            res.reclaimed or res.crashed or res.timed_out or res.promoted
            or res.spawned or res.auto_blocked or res.stale
        )
        if did_work:
            print(
                f"[{_fmt_ts(int(time.time()))}] reclaimed={res.reclaimed} "
                f"crashed={len(res.crashed)} timed_out={len(res.timed_out)} stale={len(res.stale)} "
                f"promoted={res.promoted} spawned={len(res.spawned)} "
                f"auto_blocked={len(res.auto_blocked)}",
                flush=True,
            )

    # DAEMON_HOLD_SKIP: тот же hold, что спрашивает CLI-проход и шлюз. Без него
    # standalone-цикл --force оставался ещё одной дверью в доску во время окна
    # обслуживания/дрейна: карточки клеймились, и окно не наступало никогда.
    held_ticks = {"n": 0}

    def _tick_guard() -> bool:
        hold = _dispatch_hold()
        if not hold:
            return False
        held_ticks["n"] += 1
        n = held_ticks["n"]
        if n in (1, 10) or n % 120 == 0:
            print(f"dispatcher held: {hold} - tick skipped (no claims while the install "
                  f"is out of service); {n} held tick(s) so far",
                  file=sys.stderr, flush=True)
        return True

    try:
        kbd.run_daemon(
            interval=args.interval,
            max_spawn=args.max,
            should_hold=_tick_guard,
            failure_limit=_resolve_failure_limit(
                getattr(args, "failure_limit", None), _kanban_failure_limit_setting(),
            ),
            on_tick=_on_tick,
        )
    finally:
        if pidfile:
            try:
                Path(pidfile).unlink()
            except OSError:
                pass
    print("(dispatcher stopped)")
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    """Live-stream task_events to the terminal."""
    kinds = {k.strip() for k in args.kinds.split(",") if k.strip()} if args.kinds else None
    print(f"Watching kanban events (initial board '{kb.get_current_board()}'). Ctrl-C to stop.", flush=True)
    # Seed cursor at the latest id so we don't replay history.
    with kbc.connect_closing() as conn:
        cursor = int(conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM task_events").fetchone()["m"])

    def tick():
        nonlocal cursor
        with kbc.connect_closing() as conn:
            rows = conn.execute(
                "SELECT e.id, e.task_id, e.kind, e.payload, e.created_at,        t.assignee, "
                "t.tenant FROM task_events e LEFT JOIN tasks t ON t.id = e.task_id WHERE e.id > ? "
                "ORDER BY e.id ASC LIMIT 200",
                (cursor,),
            ).fetchall()
        for r in rows:
            cursor = max(cursor, int(r["id"]))
            if (kinds and r["kind"] not in kinds) or (args.assignee and r["assignee"] != args.assignee) \
                    or (args.tenant and r["tenant"] != args.tenant):
                continue
            try:
                payload = json.loads(r["payload"]) if r["payload"] else None
            except Exception:
                payload = None
            pl = f" {payload}" if payload else ""
            print(
                f"[{_fmt_ts(kb._to_epoch(r['created_at']))}] {r['task_id']:10s} "
                f"{r['kind']:18s} (@{r['assignee'] or '-'}){pl}",
                flush=True,
            )

    return _poll_loop(args.interval, tick)


def _cmd_gc(args: argparse.Namespace) -> int:
    """Remove archived tasks' scratch workspaces, old events, and old worker logs."""
    import shutil
    event_days = getattr(args, "event_retention_days", 30)
    log_days = getattr(args, "log_retention_days", 30)
    if event_days < 0 or log_days < 0:
        return _err("kanban gc: retention days must be >= 0 (0 disables that sweep)", 2)
    scratch_root = kb.workspaces_root()
    removed_ws = 0
    preserved_ws = 0
    with kbc.connect_closing() as conn:
        rows = conn.execute(
            "SELECT id, workspace_kind, workspace_path, branch_name FROM tasks "
            "WHERE status = 'archived'"
        ).fetchall()
        for row in rows:
            if row["workspace_kind"] == "worktree":
                # Backstop for worktrees that escaped the completion/archive hook.
                # Same safety predicate: only clean, fully-pushed worktrees go.
                wt_path = row["workspace_path"]
                if wt_path and Path(wt_path).is_dir():
                    if kbw._defer_shared_worktree_cleanup(conn, row["id"], wt_path):
                        continue
                    kbw._cleanup_worktree_workspace(row["id"], wt_path, row["branch_name"])
                    if not Path(wt_path).is_dir():
                        removed_ws += 1
                continue
            if row["workspace_kind"] != "scratch":
                continue
            path = Path(row["workspace_path"] or (scratch_root / row["id"]))
            # Same containment predicate as completion cleanup (#28818): strictly below a
            # managed root, never the root itself (which holds every task's scratch dir).
            # Cheap existence/symlink check first: most rows were already cleaned at
            # completion, and rmtree refuses a symlink (so it must not be counted).
            if not path.is_dir() or path.is_symlink() or not kbw._is_managed_scratch_path(path):
                continue
            if kbw._defer_shared_workspace_cleanup(conn, row["id"], path):
                continue
            # A directory holding unsaved git work (local commits, uncommitted
            # changes) is exactly what completion refused to delete; `gc` must not
            # be the back door that destroys it.
            if kbw._preserve_scratch_workspace(conn, row["id"], path):
                preserved_ws += 1
                continue
            shutil.rmtree(path, ignore_errors=True)
            if not path.exists():
                removed_ws += 1

    removed_events = 0
    if event_days:
        with kbc.connect_closing() as conn:
            removed_events = kb.gc_events(conn, older_than_seconds=event_days * 24 * 3600)
    removed_logs = kb.gc_worker_logs(older_than_seconds=log_days * 24 * 3600) if log_days else 0
    preserved_paths = _reap_preserved_workspaces()
    print(f"GC complete: {removed_ws} workspace(s), "
          f"{removed_events} event row(s), {removed_logs} log file(s) removed"
          + (f"; {preserved_ws} preserved for unsaved git work" if preserved_ws else ""))
    wt_ttl_days = getattr(args, "worktree_ttl_days", 0)
    if wt_ttl_days:
        from hermes_cli import kanban_db_sweep
        with kbc.connect_closing() as conn:
            reports = kanban_db_sweep.sweep_closed_card_worktrees(
                conn, wt_ttl_days, dry_run=bool(getattr(args, "dry_run", False)))
        if getattr(args, "json", False):
            _print_json(reports)
        else:
            freed = sum(r.get("bytes_freed", 0) for r in reports)
            print(f"Worktree TTL sweep ({wt_ttl_days}d): {len(reports)} tree(s) considered, "
                  f"{freed} bytes freed")
            for r in reports:
                print(f"  {r['task']} [{r['action']}] {r['path']} "
                      f"({r['bytes']} B"
                      + (f", archived: {', '.join(r['archived'])}" if r.get("archived") else "")
                      + (f", dropped large: {len(r['dropped_large'])}" if r.get("dropped_large") else "")
                      + (f", reason: {r['reason']}" if r.get("reason") else "") + ")")
    if preserved_paths:
        # A preserved dir is only recoverable if the operator can name it; the
        # counter above is not a path (verdict t_896b6548, Д3). Header says
        # "registered", not "on disk": an entry whose parent we cannot read is
        # reported too, and claiming it exists would be a guess.
        print(f"Registered preserved scratch workspaces ({len(preserved_paths)}):")
        for entry in preserved_paths:
            print(f"  {entry['path']}")
            print(f"    task {entry['task_id']}: {entry['reason']}")
        print("  Recover the work, then remove the directory — `kanban gc` drops")
        print("  each entry (and its retained event) once the path is gone.")
    return 0


def _reap_preserved_workspaces() -> list[dict]:
    """Adopt legacy events, prune reliably-gone entries, return the rest (Д3/Д7)."""
    from hermes_cli import kanban_preserved_workspaces as kpw

    try:
        with kbc.connect_closing() as conn:
            # Cards preserved before the registry existed keep their pointer in
            # `task_events` only; adopt first so a sweep never reports a
            # half-migrated board (and so retention's retained event has a
            # registry twin).
            kpw.adopt(conn)
            kpw.prune_gone(conn)
            # An event `adopt` could not migrate (its directory is already
            # gone) has no registry row, and `prune_gone` only walks rows —
            # without this sweep it outlives retention forever (Д-нов-4).
            kpw.reap_orphan_events(conn)
            return kpw.entries(conn)
    except (sqlite3.Error, OSError, ValueError, KeyError) as exc:
        # A broken board must not fail the whole sweep; the directories are
        # still on disk and the next run retries.
        kb._log.warning("kanban gc: cannot read the preserved-workspace registry: %s", exc)
        return []


def _cmd_repair(args: argparse.Namespace) -> int:
    """Integrity check + narrow index-REINDEX auto-repair. Dispatched BEFORE
    the auto ``kb.init_db()`` (init refuses corrupt DBs). Exit 0 = healthy /
    repaired / no DB file, 1 = still corrupt."""
    try:
        report = kbc.repair_db()
    except Exception as exc:  # locked/busy probe, unexpected I/O
        return _err(f"kanban repair: {exc}")

    if getattr(args, "json", False):
        _print_json({
            "status": report.status,
            "db_path": str(report.db_path),
            "messages": report.messages,
            "post_repair_messages": report.post_repair_messages,
            "backup_path": str(report.backup_path) if report.backup_path else None,
            "reindexed": report.reindexed,
        }, ascii=True)
        return 0 if report.status in {"ok", "repaired", "missing"} else 1

    if report.status == "missing":
        print(f"No kanban DB at {report.db_path} — nothing to repair.")
        return 0
    if report.status == "ok":
        print(f"{report.db_path}: integrity_check ok — no repair needed.")
        return 0
    if report.status == "repaired":
        print(f"{report.db_path}: repaired.")
        print(f"  reindexed: {', '.join(report.reindexed)}")
        if report.backup_path:
            print(f"  pre-repair backup: {report.backup_path}")
        print("  integrity_check now ok.")
        return 0
    # still corrupt
    def err(line: str) -> None:
        print(line, file=sys.stderr)

    err(f"{report.db_path}: CORRUPT.")
    for line in (report.messages or [])[:10]:
        err(f"  {line}")
    if report.reindexed:
        err(f"  REINDEX ({', '.join(report.reindexed)}) attempted but integrity_check is still failing:")
        for line in (report.post_repair_messages or [])[:10]:
            err(f"    {line}")
    else:
        err("  Not an index-only failure — automatic REINDEX repair does not apply (fail-closed).")
    if report.backup_path:
        err(f"  corrupt copy quarantined at: {report.backup_path}")
    err(
        "  Recover manually (copy kanban.db aside FIRST, then run "
        "`sqlite3 <copy> \".recover\"` into a fresh file — never against "
        "the live path, a WAL-reset-vulnerable sqlite3 CLI can corrupt it "
        "further) or move the file aside to start a new board."
    )
    return 1
