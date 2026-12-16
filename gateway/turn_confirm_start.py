"""Deterministic confirm-start replica + TTFT metrics for slow gateway turns.

When the first model token takes longer than ``gateway.confirm_start_delay_ms``
(default 2000 ms), the *gateway* answers the human with a fixed, model-free
acknowledgement instead of leaving them staring at silence.  The replica text is a
deterministic string (never a model output), travels only to the platform and never
into the system prompt, so prompt caching is unaffected.

Policy (``gateway.confirm_start``): ``auto`` (default) — only interactive human
turns get the replica; ``on`` — every streamed gateway turn; ``off`` — never
(identical to the current behaviour).  ``gateway.confirm_start_delay_ms`` sets the
>threshold in milliseconds.

No agent ``stream=True`` is introduced.  The existing draft-stream callback is
reused only as the "first token arrived" boundary, so both metrics feed the same
``[latency]`` log without a separate jsonl file:

- ``[latency] first_ack``    — the moment the replica's ``adapter.send`` succeeded;
- ``[latency] first_token``  — the moment the first model token arrived.

The interlock is a start timestamp plus a one-shot timer: the timer fires the ack if
no token has arrived; the first token cancels it.  Both run around the agent's sync
worker thread, so all state is guarded by a lock.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger("gateway.confirm_start")

DEFAULT_MODE = "auto"
DEFAULT_DELAY_MS = 2000

# Replacement ack string; the i18n layer is consulted with this key and falls back
# to the literal (deterministic either way).
_REPLICA_KEY = "gateway.confirm_start.replica"
_REPLICA_FALLBACK = "🔄 Думаю над ответом, подождите..."

# Platforms that are never an interactive human turn for ``auto`` mode.
_NON_INTERACTIVE_PLATFORMS = frozenset(("webhook", "api_server"))


def resolve_confirm_start_policy(user_config: Optional[dict]) -> tuple[str, int]:
    """Return ``(mode, delay_ms)`` for the turn from ``config.yaml``'s ``gateway:`` block.

    Defaults: ``("auto", 2000)``.  Unknown mode collapses to ``auto``; a non-positive
    or malformed delay collapses to the default so a user typo cannot disable safety.
    """
    gw = (user_config or {}).get("gateway") or {}
    if not isinstance(gw, dict):
        gw = {}
    mode = str(gw.get("confirm_start", DEFAULT_MODE)).strip().lower()
    if mode not in ("auto", "on", "off"):
        mode = DEFAULT_MODE
    try:
        delay = int(gw.get("confirm_start_delay_ms", DEFAULT_DELAY_MS))
    except (TypeError, ValueError):
        delay = DEFAULT_DELAY_MS
    if delay <= 0:
        delay = DEFAULT_DELAY_MS
    return mode, delay


def interactive_human_turn(ctx: Any) -> bool:
    """True only for a live human-facing gateway turn — the only kind ``auto`` acks.

    Turns with no human watching (heartbeats, muted/quiet notification replies,
    webhook/api_server egress, bot peers) are never interactive.
    """
    if getattr(ctx, "scheduled_heartbeat", False):
        return False
    if getattr(ctx, "mute_notification_reply", False):
        return False
    source = getattr(ctx, "source", None)
    if source is None:
        return False
    platform = getattr(getattr(source, "platform", None), "value", None)
    if platform in _NON_INTERACTIVE_PLATFORMS:
        return False
    if getattr(source, "is_bot", False) is True:
        return False
    return True


class StartConfirmation:
    """Races the first model token against a delay timer; emits the replica + metrics.

    Created and armed on the agent's sync worker thread just before the agent starts.
    ``mark_first_token()`` is called from the first stream-delta the agent emits (the
    same thread).  The timer callback and ``adapter.send`` hop onto the gateway loop
    through the injected ``schedule`` helper, so everything is coordinated under a
    single lock and a one-shot ``_fired`` flag.
    """

    def __init__(
        self,
        *,
        adapter: Any,
        chat_id: str,
        session: Optional[str],
        source: str,
        mode: str,
        delay_ms: int,
        interactive: bool,
        schedule: Callable[[Any, str], Any],
        metadata: Optional[dict] = None,
    ) -> None:
        self._adapter = adapter
        self._chat_id = chat_id
        self._session = session or ""
        self._source = source or ""
        self._mode = mode  # "auto" | "on"
        self._delay_s = max(0.001, int(delay_ms) / 1000.0)
        self._interactive = interactive
        self._schedule = schedule
        self._metadata = metadata
        self._lock = threading.Lock()
        self._start: Optional[float] = None  # monotonic, set by arm()
        self._fired = False  # replica already dispatched (or skipped)
        self._timer: Optional[threading.Timer] = None

    # ── lifecycle ────────────────────────────────────────────────────────────

    def arm(self) -> None:
        """Start the clock and the one-shot replica timer (unless already armed)."""
        with self._lock:
            if self._start is not None:
                return
            self._start = time.monotonic()
            if self._mode == "off" or self._adapter is None:
                self._fired = True  # nothing to send; disable the timer
                return
            timer = threading.Timer(self._delay_s, self._on_idle)
            timer.daemon = True
            timer.start()
            self._timer = timer

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - (self._start or time.monotonic())) * 1000)

    def _disable_timer(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.cancel()

    # ── first token arrived ──────────────────────────────────────────────────

    def mark_first_token(self) -> None:
        """Record the TTFT and cancel any pending replica.  Thread-safe, idempotent."""
        with self._lock:
            if self._start is None:
                return
            self._fired = True
            self._disable_timer()
            ms = self._elapsed_ms()
        logger.info("[latency] first_token (session=%s, source=%s, ms=%s)", self._session, self._source, ms)

    # ── timer fired before the first token ───────────────────────────────────

    def _on_idle(self) -> None:
        """Timer thread: the first token is late — send the replica (when entitled)."""
        with self._lock:
            if self._fired:
                return
            self._fired = True
            self._timer = None
            should_ack = (self._mode == "on") or self._interactive
            ack_ms = self._elapsed_ms()
        if not should_ack:
            return
        from agent.i18n import t
        try:
            text = t(_REPLICA_KEY)
        except Exception:
            text = _REPLICA_FALLBACK
        if not text or text == _REPLICA_KEY:
            text = _REPLICA_FALLBACK
        try:
            coro = self._adapter.send(self._chat_id, text, metadata=self._metadata)
        except Exception as exc:
            logger.debug("Confirm-start replica build failed: %s", exc)
            return
        fut = self._schedule(coro, "Confirm-start replica failed to schedule")
        if fut is None:
            return

        def _record(_fut: Any) -> None:
            try:
                _fut.result()
                logger.info(
                    "[latency] first_ack (session=%s, source=%s, ms=%s)",
                    self._session, self._source, ack_ms,
                )
            except Exception:
                logger.debug("Confirm-start replica send failed", exc_info=True)

        fut.add_done_callback(_record)
