"""Kanban board watcher methods for GatewayRunner.

Background loops that subscribe to kanban boards, deliver notifications and
artifacts, and drive the multi-agent dispatcher. They use only ``self`` state,
so they live on a mixin ``GatewayRunner`` inherits. Per-tick work lives in
``kanban_watchers_notifier`` / ``kanban_watchers_dispatcher``; shared plumbing
in ``kanban_watchers_common``.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Optional

from gateway.kanban_watchers_common import (
    _acquire_singleton_lock,
    _kanban_dispatch_allowed,
    _release_singleton_lock,
    _resolve_auto_decompose_settings,
    _resolve_triage_repair_settings,
    _gc_retention_days,
    _to_thread_process_service,
    logger,
)
from gateway.kanban_watchers_notifier import _KanbanNotification, _notifier_collect
from gateway.kanban_watchers_dispatcher import (
    _KanbanDispatcher,
    _log_spawn_results,
    _resolve_dispatcher_settings,
)

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".3gp"}
_GC_INTERVAL_SECONDS = 3600.0
_HEALTH_WINDOW = 6


def _stamp_caption(task_id: str) -> str:
    """Two-line card-stamp caption for an artifact that leaves to its recipient.

    Read-only on the board, resolves the active board, never raises and never invents a
    verdict — an unreadable card is stamped ``СТАТУС НЕ ОПРЕДЕЛЁН``.
    """
    try:
        from gateway.kanban_stamp import stamp_text
        return stamp_text(task_id)
    except Exception:  # health: allow BLE001 -- a caption must never break an upload
        return f"карточка {task_id}\nсостояние карточки не прочитано"


class GatewayKanbanWatchersMixin:
    """Kanban watcher / notifier / dispatcher loops for GatewayRunner."""

    def _owns_kanban_dispatcher_lock(self) -> bool:
        return getattr(self, "_kanban_dispatcher_lock_handle", None) is not None

    def _release_kanban_dispatcher_lock(self) -> None:
        """Clear notifier-visible ownership before releasing the OS lock."""
        handle = getattr(self, "_kanban_dispatcher_lock_handle", None)
        self._kanban_dispatcher_lock_handle = None
        _release_singleton_lock(handle)

    async def _sleep_between_ticks(self, interval: float) -> None:
        """Sleep *interval* (floored to 1s) in 1s slices so stop() never waits a full interval."""
        interval = max(interval, 1.0)
        slept = 0.0
        while slept < interval and self._running:
            await asyncio.sleep(min(1.0, interval - slept))
            slept += 1.0

    async def _kanban_notifier_watcher(self, interval: float = 5.0) -> None:
        """Poll ``kanban_notify_subs`` and deliver terminal events to users.

        Per subscription, claims ``task_events`` newer than the stored cursor
        (kinds in TERMINAL_KINDS), sends one message per event, then advances
        the cursor. The subscription is removed only when the task is
        ``archived``: ``done`` is reversible, so the cursor — not unsubscribing
        — is the dedup mechanism (unsub-on-terminal dropped users when the
        dispatcher respawned a crashed task). All SQLite work runs in a thread;
        one tick's failure never stops the next.
        """
        try:
            from hermes_cli.config import load_config as _load_config

            cfg = _load_config()
            kanban_cfg = cfg.get("kanban", {}) if isinstance(cfg, dict) else {}
        except Exception as exc:
            logger.warning("kanban notifier: cannot load config (%s); continuing enabled", exc)
            kanban_cfg = {}
        if not kanban_cfg.get("notify_in_gateway", True):
            logger.info("kanban notifier: disabled via config kanban.notify_in_gateway=false")
            return

        from gateway.config import Platform as _Platform
        try:
            from hermes_cli import kanban_db as _kb
        except Exception:
            logger.warning("kanban notifier: kanban_db not importable; notifier disabled")
            return

        sub_fail_counts: dict[tuple, int] = getattr(self, "_kanban_sub_fail_counts", {})
        self._kanban_sub_fail_counts = sub_fail_counts
        notifier_profile = getattr(self, "_kanban_notifier_profile", None) or self._active_profile_name()
        self._kanban_notifier_profile = notifier_profile

        # Initial delay so the gateway can finish wiring adapters.
        await asyncio.sleep(5)

        # Stale done-sub GC: subs survive ``done``, so boards that never
        # archive would accumulate rows scanned every tick. One DELETE per
        # board, at startup (0 → first tick) and at most hourly.
        _gc_next_at = 0.0

        while self._running:
            try:
                _gc_due = time.monotonic() >= _gc_next_at
                _retention = 30
                if _gc_due:
                    _gc_next_at = time.monotonic() + _GC_INTERVAL_SECONDS
                    _retention = _gc_retention_days()

                deliveries = await asyncio.to_thread(
                    _notifier_collect, self, _kb,
                    notifier_profile=notifier_profile, gc_due=_gc_due, gc_retention_days=_retention,
                )
                for d in deliveries:
                    await _KanbanNotification(
                        self, d, platform_cls=_Platform, sub_fail_counts=sub_fail_counts,
                    ).deliver()
            except Exception as exc:
                logger.warning("kanban notifier tick failed: %s", exc)
            await self._sleep_between_ticks(interval)

    async def _kanban_mission_summary_watcher(self, interval: Optional[float] = None) -> None:
        """One unified picture of the active missions, into the owner's home channels.

        Card notifications follow the chat that spawned the card — right for detail, and it
        leaves the owner with no single view of the board (t_79f5dc98: 48 card messages across
        7 chats overnight, none in the chat they actually work in). This loop builds one
        summary from ``tasks`` + ``task_events`` and posts it to the owner's Telegram and
        desktop chat on a night cadence plus one morning issue; the rhythm, the silence rule
        and every number live in :mod:`gateway.kanban_mission_summary`.

        Cheap by construction: the tick plans first (a clock comparison) and only opens the
        board when a send is actually due, so a quiet tick costs a stat, not a query.
        """
        from gateway.kanban_mission_summary import load_settings_from_config, run_mission_summary_tick

        settings = load_settings_from_config()
        if not settings.enabled:
            logger.info("kanban mission summary: disabled via kanban.mission_summary.enabled=false")
            return
        tick = float(interval or settings.tick_seconds)
        # Initial delay so the Telegram adapter finishes connecting: an issue that reaches no
        # channel is a wasted issue, and the ledger is not advanced on a failed send anyway.
        await asyncio.sleep(10)
        while self._running:
            try:
                await run_mission_summary_tick(self, settings=settings)
            except Exception as exc:  # health: allow BLE001 -- a failed tick must not kill the loop; traceback is logged
                logger.warning("kanban mission summary tick failed: %s", exc, exc_info=True)
            await self._sleep_between_ticks(tick)

    def _kanban_sub_op(self, board: Optional[str], op: str, sub: dict, **extra: Any) -> None:
        """Sync helper (runs in to_thread): call ``kanban_db_notify.<op>`` for one subscription on its board."""
        from hermes_cli import kanban_db as _kb
        from hermes_cli import kanban_db_connect as _kbc
        from hermes_cli import kanban_db_notify as _kbn
        # Cursor writes are machine flow: the sub's board slug must resolve
        # through the env pin on a dispatcher-pinned box (same as the notifier
        # tick), or advance/rewind land on a per-slug DB the notifier never
        # reads and cursors silently reset.
        with _kb.pin_first_board_resolution():
            conn = _kbc.connect(board=board)
            try:
                getattr(_kbn, op)(
                    conn, task_id=sub["task_id"], platform=sub["platform"], chat_id=sub["chat_id"],
                    thread_id=sub.get("thread_id") or "", **extra,
                )
            finally:
                conn.close()

    def _kanban_advance(self, sub: dict, cursor: int, board: Optional[str] = None) -> None:
        self._kanban_sub_op(board, "advance_notify_cursor", sub, new_cursor=cursor)

    def _kanban_unsub(self, sub: dict, board: Optional[str] = None) -> None:
        self._kanban_sub_op(board, "remove_notify_sub", sub)

    def _kanban_rewind(self, sub: dict, claimed_cursor: int, old_cursor: int, board: Optional[str] = None) -> None:
        """Undo a claimed notification cursor after send failure."""
        self._kanban_sub_op(board, "rewind_notify_cursor", sub, claimed_cursor=claimed_cursor, old_cursor=old_cursor)

    async def _deliver_kanban_artifacts(self, *, adapter, chat_id: str, metadata: dict, event_payload: Optional[dict], task,
                                        relation_task=None, event_kind: str = "") -> str:
        """Upload artifact files referenced by a completed kanban task.

        Sources, in priority order: ``event_payload['artifacts']``,
        ``event_payload['summary']``, then ``task.result`` (legacy). Paths are
        deduplicated, missing files are skipped (may be mentioned for
        reference only), and upload errors are logged, never raised.

        Returns the attachment OUTCOME, which is what the mirror seam needs:
        ``"no-artifacts"`` (nothing to send), ``"refused:<reason>"`` (the handoff was
        withheld), ``"delivered:<n>"`` (the transport confirmed the upload) or
        ``"unconfirmed:<failed>/<n>"`` (the transport answered ``success=False`` or
        raised — the case where a ``local`` channel merely ANNOUNCES the file and the
        owner must still get it). A ``SendResult(success=False)`` is an unconfirmed
        upload, not a delivery: ``BasePlatformAdapter``'s media fallback answers exactly
        that way, and counting it as delivered is the silent loss this method used to have.

        Every handoff is journalled (``<HERMES_HOME>/logs/notify-delivery.jsonl``) with the
        recipient and the relation verdict, and a refusal is a JOURNAL ROW — the point of the
        check is that "nothing arrived" is never the whole story. The relation itself is
        :func:`hermes_acl_results.card_verdict`; by the owner's standing decision card
        materials are shared, so a recipient outside the card's row is still served
        (``reason: materials-shared``) unless ``kanban.shared_card_materials`` says otherwise.
        """
        from gateway import kanban_delivery

        platform_str = str(getattr(getattr(adapter, "platform", ""), "value", "") or "")
        # ``relation_task`` is the card the RECIPIENT is checked against, passed even when
        # ``task`` is None (the owner delivery policy narrows the payload but still knows
        # which card it belongs to).
        card = relation_task if relation_task is not None else task
        recipient = ""
        if isinstance(metadata, dict):
            recipient = str(metadata.get("customer_subject") or "").strip()
        if not recipient and card is not None:
            recipient = str(getattr(card, "created_by", "") or "").strip()
        task_id = str(getattr(card, "id", "") or "") if card is not None else ""
        raw_paths: list[str] = []
        prose_paths: list[str] = []
        if isinstance(event_payload, dict):
            raw = event_payload.get("artifacts")
            if isinstance(raw, (list, tuple)):
                raw_paths += [item for item in raw if isinstance(item, str)]
            summary = event_payload.get("summary")
            if isinstance(summary, str) and summary:
                prose_paths += adapter.extract_local_files(summary)[0]
        if task is not None and getattr(task, "result", None):
            prose_paths += adapter.extract_local_files(str(task.result))[0]
        # A staged copy and the scratch original it was copied from are the
        # same deliverable; on a review handoff the original still exists, so
        # prose mentions of it must not upload the file a second time.
        staged_names = {os.path.basename(p) for p in raw_paths}
        raw_paths += [p for p in prose_paths if os.path.basename(p) not in staged_names]
        candidates: list[str] = []
        for path in raw_paths:
            expanded = os.path.expanduser(path) if path else ""
            if expanded and expanded not in candidates and os.path.isfile(expanded):
                candidates.append(expanded)
        if not candidates:
            return "no-artifacts"

        from gateway.platforms.base import BasePlatformAdapter
        # The card's recipient is who gets the artefacts; when the card names nobody this is
        # ``""`` — "no recipient", which delivers as before instead of dropping every artefact
        # (a kanban handoff has no turn actor at all; #L2-c must not eat card deliverables).
        candidates = BasePlatformAdapter.filter_local_delivery_paths(candidates, subject=recipient)
        if not candidates:
            return "no-artifacts"

        # Who is this file going to, and does that recipient have anything to do with the
        # card? The answer is journalled either way: a refusal that leaves no record is
        # indistinguishable from a lost message. ``task`` is None when the owner delivery
        # policy narrowed the payload (the caller passes it for the shared path), so fall
        # back to the payload's own task id and deliver as before rather than inventing a row.
        verdict, reason = "delivered", "no-card-context"
        if card is not None:
            verdict, reason = kanban_delivery.verdict_for(recipient, card)
        if verdict != kanban_delivery.VERDICT_DELIVERED:
            # A refusal is a ROW: "nothing arrived" must never be the whole story.
            kanban_delivery.record_delivery(
                task_id=task_id, platform=platform_str, chat_id=chat_id, verdict=verdict,
                reason=reason, subject=recipient, event_kind=event_kind, artifacts=len(candidates))
            logger.info("kanban notifier: artifact handoff for %s to %s refused (%s)",
                        task_id or "?", chat_id, reason)
            return f"refused:{reason}"

        from urllib.parse import quote as _quote

        # A channel WITHOUT a native file transport does not fail the upload — its base
        # ``send_document`` posts a text notice and returns the *notice's* result, i.e.
        # ``success=True``. Counting that as ``delivered`` is the silent loss this outcome
        # exists to prevent (live 2026-12-03: desktop card t_bf9a78a6 → ``delivered:1`` in
        # notify-delivery.jsonl while Telegram never saw the file). Decide the outcome by the
        # transport's shape, and let the per-file results below only refine a real transport.
        from gateway.kanban_owner_mirror import adapter_can_attach_files

        can_attach = adapter_can_attach_files(adapter)

        # Every file that leaves carries the two-line card stamp — the owner must be able to
        # tell an accepted result from a working version on the caption alone. Computed once,
        # read-only on the board, never an invented verdict.
        caption = _stamp_caption(task_id)

        # Images ride one send_multiple_images call (batch uploads on Signal/Slack).
        image_paths = [p for p in candidates if Path(p).suffix.lower() in _IMAGE_EXTS]
        other_paths = [p for p in candidates if Path(p).suffix.lower() not in _IMAGE_EXTS]
        failed = 0
        problems: list[str] = []
        if image_paths:
            try:
                batch = [(f"file://{_quote(p)}", caption) for p in image_paths]
                result = await adapter.send_multiple_images(chat_id=chat_id, images=batch, metadata=metadata)
                if getattr(result, "success", True) is False:
                    failed += len(image_paths)
                    problems.append(f"images: {getattr(result, 'error', None) or 'upload failed'}")
            except Exception as exc:
                logger.warning("kanban notifier: image batch upload failed: %s", exc)
                failed += len(image_paths)
                problems.append(f"images: {exc}")
        for path in other_paths:
            try:
                if Path(path).suffix.lower() in _VIDEO_EXTS:
                    result = await adapter.send_video(chat_id=chat_id, video_path=path, metadata=metadata, caption=caption)
                else:
                    result = await adapter.send_document(chat_id=chat_id, file_path=path, metadata=metadata, caption=caption)
                # ``success=False`` without an exception is a FAILED upload — the local channel's
                # media fallback answers exactly this way while still "sending" a text notice.
                if getattr(result, "success", True) is False:
                    failed += 1
                    problems.append(f"{Path(path).name}: {getattr(result, 'error', None) or 'upload failed'}")
            except Exception as exc:
                logger.warning("kanban notifier: artifact upload (%s) failed: %s", path, exc)
                failed += 1
                problems.append(f"{Path(path).name}: {exc}")
        if problems:
            # The transport's own words: ``success=False`` is logged here because it arrives
            # without an exception, and it is the exact cause the mirror journals.
            logger.warning("kanban notifier: artifact upload for %s to %s unconfirmed: %s",
                           task_id or "?", chat_id, "; ".join(problems))
        # The row records what actually happened, not what was attempted: a transport
        # failure downgrades the verdict instead of leaving a "delivered" line for a file
        # that never arrived. The transport's own cause stays in the log line above and in the
        # outcome the mirror journals — this row's ``reason`` shape is a pinned contract.
        kanban_delivery.record_delivery(
            task_id=task_id, platform=platform_str, chat_id=chat_id,
            verdict=kanban_delivery.VERDICT_FAILED if (failed or not can_attach) else verdict,
            reason=((f"upload-failed:{failed}/{len(candidates)}" if failed
                     else f"attachment-unsupported:{len(candidates)}") if (failed or not can_attach) else reason),
            subject=recipient, event_kind=event_kind, artifacts=len(candidates))
        if failed:
            return f"unconfirmed:{failed}/{len(candidates)};" + "; ".join(problems)[:200]
        if not can_attach:
            # Every file "succeeded" only because the fallback posted a notice. Nothing was
            # attached, so report the unattempted upload — the mirror's cue to carry the file.
            logger.info("kanban notifier: artifact upload for %s to %s unconfirmed: transport "
                        "cannot attach files (%s)", task_id or "?", chat_id, platform_str or "?")
            return f"unconfirmed:{len(candidates)}/{len(candidates)}; transport cannot attach files"
        return f"delivered:{len(candidates)}"

    def _kanban_dispatcher_boot(self) -> Optional[tuple]:
        """Resolve config, kanban_db and the singleton lock; None when the dispatcher must not run.

        Config is read once at boot (restart to apply), except the auto-decompose
        toggle which is re-read every tick. The env var is an escape hatch to
        disable without editing YAML.
        """
        try:
            from hermes_cli.config import load_config as _load_config
        except Exception:
            logger.warning("kanban dispatcher: config loader unavailable; disabled")
            return None
        env_override = os.environ.get("HERMES_KANBAN_DISPATCH_IN_GATEWAY", "").strip().lower()
        if env_override in {"0", "false", "no", "off"}:
            logger.info("kanban dispatcher: disabled via HERMES_KANBAN_DISPATCH_IN_GATEWAY env")
            return None
        try:
            cfg = _load_config()
        except Exception as exc:
            logger.warning("kanban dispatcher: cannot load config (%s); disabled", exc)
            return None
        kanban_cfg = cfg.get("kanban", {}) if isinstance(cfg, dict) else {}
        if not kanban_cfg.get("dispatch_in_gateway", True):
            logger.info("kanban dispatcher: disabled via config kanban.dispatch_in_gateway=false")
            return None
        try:
            from hermes_cli import kanban_db as _kb
        except Exception:
            logger.warning("kanban dispatcher: kanban_db not importable; dispatcher disabled")
            return None

        # Single-dispatcher backstop (see _acquire_singleton_lock). The lock
        # lives at the machine-global kanban root, so it serialises ALL gateways.
        self._kanban_dispatcher_lock_handle = None
        _lock_path = _kb.kanban_home() / "kanban" / ".dispatcher.lock"
        _lock_handle, _lock_state = _acquire_singleton_lock(_lock_path)
        if _lock_state == "contended":
            logger.info("kanban dispatcher: another gateway already holds the dispatcher "
                        "lock (%s); this gateway will NOT dispatch.", _lock_path)
            return None
        if _lock_state == "held":
            self._kanban_dispatcher_lock_handle = _lock_handle  # hold for process lifetime
            logger.info("kanban dispatcher: holding singleton dispatcher lock (%s)", _lock_path)
        else:
            logger.warning("kanban dispatcher: advisory lock unavailable at %s; proceeding "
                           "on config control alone.", _lock_path)
        return _load_config, _kb, kanban_cfg

    async def _kanban_dispatcher_watcher(self) -> None:
        """Embedded kanban dispatcher — one tick every `dispatch_interval_seconds`.

        Gated by `kanban.dispatch_in_gateway` (default True); when false the
        loop exits and an external `hermes kanban daemon` is expected. Each
        tick runs :func:`kanban_db_dispatch.dispatch_once` in a thread; one tick's
        failure never stops the next. Shutdown: ``self._running`` is checked
        between ticks and the in-flight ``to_thread`` returns on its own.
        """
        boot = self._kanban_dispatcher_boot()
        if boot is None:
            return
        _load_config, _kb, kanban_cfg = boot
        settings = _resolve_dispatcher_settings(kanban_cfg, _kb)
        interval = settings.interval

        # Initial delay so adapters are wired before workers spawn (matches the notifier).
        await asyncio.sleep(5)

        # Health telemetry (mirrors `_cmd_daemon`): warn when the ready queue
        # is non-empty but spawns are 0 for N consecutive ticks — usually a
        # broken PATH, missing venv, or credential loss.
        bad_ticks = 0
        last_warn_at = 0
        last_saturated_at = 0
        results: Optional[list] = None
        dispatcher = _KanbanDispatcher(_kb, settings)
        # Откладывание по НАГРУЗКЕ — отдельный класс (не «насыщение мощностями» и
        # не «застревание»): свой счётчик, тревога владельцу при >= warn_at тактов,
        # повтор не чаще 30 минут, одно сообщение о восстановлении.
        from hermes_cli.kanban_db_load_stall import (
            LoadStallTracker,
            deliver_load_stall_action as _deliver_load_stall,
        )
        load_stall = LoadStallTracker(interval_s=interval or 60.0)

        def _gate_reading():
            """(load1, ceiling, live_runs) текущего гейта нагрузки; fail-open к None/0."""
            from hermes_cli.kanban_db_load_gate import (
                configured_load_ceiling,
                read_gate_reading,
            )
            try:
                gr = read_gate_reading()
                return gr.load1, configured_load_ceiling(), (gr.live_runs or 0)
            except Exception:
                return None, None, 0

        logger.info("kanban dispatcher: embedded in gateway (interval=%.1fs)", interval)
        while self._running:
            try:
                # Reap zombies before per-board work so a board DB failure
                # cannot block cleanup of unrelated workers.
                from hermes_cli import kanban_db_dispatch as _kbd
                pids = await _to_thread_process_service(_kbd.reap_worker_zombies)
                if pids:
                    logger.info("kanban dispatcher: reaped %d zombie worker(s), pids=%s", len(pids), pids)
            except Exception:
                logger.exception("kanban dispatcher: zombie reaper failed")

            try:
                # Emergency stop (`hermes pause`): no auto-decompose or
                # dispatch while paused; running workers finish naturally.
                if not _kanban_dispatch_allowed():
                    bad_ticks = 0
                else:
                    # Re-read the auto-decompose toggle live so disabling it
                    # takes effect on the next tick, not on restart.
                    _ad_enabled, _ad_per_tick = _resolve_auto_decompose_settings(_load_config)
                    # See #49638.
                    if _ad_enabled:
                        await _to_thread_process_service(dispatcher.auto_decompose_tick, _ad_per_tick)
                    # Triage repair (owner ruling 12.12.2026): machine-triaged cards
                    # get a decision card instead of waiting for a human. Live-read
                    # like auto_decompose; runs before dispatch so a repaired card can
                    # be picked up on this same tick.
                    _tr_enabled, _tr_max_rounds, _tr_per_tick = _resolve_triage_repair_settings(_load_config)
                    if _tr_enabled:
                        await _to_thread_process_service(
                            dispatcher.triage_repair_tick, _tr_per_tick, _tr_max_rounds,
                        )
                    results = await _to_thread_process_service(dispatcher.tick_once)
                    any_spawned = _log_spawn_results(results)
                    ready_pending = await _to_thread_process_service(dispatcher.ready_nonempty)
                    load1, ceiling, live_runs = _gate_reading()
                    ready_count = 0
                    try:
                        ready_count = await _to_thread_process_service(dispatcher.spawnable_count)
                    except Exception:
                        logger.debug("kanban dispatcher: spawnable_count failed", exc_info=True)
                    # Классы придержанного такта РАЗДЕЛЬНЫ:
                    #   * откладывание по нагрузке — свой счётчик и тревога владельцу
                    #     (шаблон: «доска стоит по нагрузке N мин, load X > потолок Y, …»);
                    #   * насыщение мощностями — рабочие уже есть, хост здоров (INFO);
                    #   * всё остальное — «застревание», предупреждение оператору.
                    load_deferred_ticks = bool(ready_pending) and not any_spawned and any(
                        getattr(res, "load_deferred", None)
                        for _slug, res in (results or []) if res is not None)
                    if load_deferred_ticks:
                        action = load_stall.tick(
                            load1=load1, ceiling=ceiling, load_deferred=True,
                            spawn_occurred=False, ready_count=ready_count,
                            running_count=live_runs)
                        if action:
                            _deliver_load_stall(action)
                    else:
                        # Return to normal for the load tracker (spawn appeared OR
                        # load below ceiling): one recovery message when applicable.
                        action = load_stall.tick(
                            load1=load1, ceiling=ceiling, load_deferred=False,
                            spawn_occurred=any_spawned, ready_count=ready_count,
                            running_count=live_runs)
                        if action:
                            _deliver_load_stall(action)
                        # A tick that held every ready card back because the pool /
                        # per-profile capacity is full is saturated, not stuck: the
                        # running workers prove the host is healthy. Warn only on
                        # holds the operator can act on (env, credentials, quota,
                        # memory, dispatch lock) — the old bare zero-spawn test
                        # sent a 21.11 investigation into a venv with no defect.
                        saturated = bool(ready_pending) and not any_spawned and _kbd.capacity_bound(
                            res for _slug, res in (results or []))
                        if saturated:
                            bad_ticks = 0
                            if int(time.time()) - last_saturated_at >= 300:
                                held = _kbd.describe_suppression(
                                    res for _slug, res in (results or []))
                                logger.info(
                                    "kanban dispatcher saturated: ready queue non-empty "
                                    "but every card was deferred by capacity (%s); "
                                    "workers are running, this is not a stall.",
                                    held or "capacity",
                                )
                                last_saturated_at = int(time.time())
                        else:
                            bad_ticks = bad_ticks + 1 if ready_pending and not any_spawned else 0
                now = int(time.time())
                if bad_ticks >= _HEALTH_WINDOW and now - last_warn_at >= 300:
                    held = _kbd.describe_suppression(res for _slug, res in (results or []))
                    logger.warning(
                        "kanban dispatcher stuck: ready queue non-empty for "
                        "%d consecutive ticks but 0 workers spawned.%s Check "
                        "profile health (venv, PATH, credentials) and "
                        "`hermes kanban list --status ready`.",
                        bad_ticks, f" Last tick held back: {held}." if held else "",
                    )
                    last_warn_at = now
            except asyncio.CancelledError:
                logger.debug("kanban dispatcher: cancelled")
                self._release_kanban_dispatcher_lock()
                raise
            except Exception:
                logger.exception("kanban dispatcher: unexpected watcher error")

            await self._sleep_between_ticks(interval)

        self._release_kanban_dispatcher_lock()
