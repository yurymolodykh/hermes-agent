/**
 * Per-address minimum-gap floor for the desktop webapp's POLLING dispatchers.
 *
 * The live ingress log saw one endpoint (`/api/sessions`, the messaging sidebar
 * slice) hit with a 1.0 s minimum gap because several independent polling
 * schedulers drive the same address — the trailing list coalescer in
 * `use-background-sync.ts` and the legacy `visiblePoll` (older backends that emit
 * no change events) are separate timers that do not serialize against each other,
 * so a busy-flush or a colliding tick could fire the same address twice within a
 * second. This floor is the single throttle for those dispatchers: no polling
 * path may ISSUE the same address more than once per {@link POLL_MIN_GAP_MS}.
 *
 * It is deliberately applied ONLY where background *polling* issues a read, never
 * inside the refresh entry points themselves, so direct / user-driven / racing
 * refreshes (e.g. reconnect reseed, a gateway-switch activation that legitimately
 * re-reads the page) stay unthrottled. Obsolete in-flight responses are already
 * discarded by the per-address request refs (`refreshSessionsRequestRef`, the
 * cron request generations) — this floor sits *before* the request, so a read it
 * declines never even starts and is covered by the next scheduled tick (or the
 * catch-up on returning to the window).
 */

/** The fastest two poll-issued reads of the same address may be spaced. The
 *  existing 30 s / 60 s schedulers sit far above this, so it only ever bites
 *  when two independent poll schedulers line up — exactly the measured 1.0 s
 *  gap this floor exists to remove. */
export const POLL_MIN_GAP_MS = 5_000

let lastIssuedAt = new Map<string, number>()

/** Reset shared state between tests (and only for tests). */
export function _resetPollFloor(): void {
  lastIssuedAt = new Map()
}

/**
 * Whether a poll MAY issue a read for `key` now. Returns `false` when a poll
 * issued one fewer than {@link POLL_MIN_GAP_MS} ago. A `false` is not an error
 * and not a deferred job: the next scheduled tick, or the catch-up on returning
 * to the window, covers it.
 */
export function grantPoll(key: string): boolean {
  const now = Date.now()
  const last = lastIssuedAt.get(key) ?? -Infinity

  if (now - last < POLL_MIN_GAP_MS) {
    return false
  }

  lastIssuedAt.set(key, now)

  return true
}
