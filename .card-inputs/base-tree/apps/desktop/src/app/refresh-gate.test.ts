import { afterEach, describe, expect, it, vi } from 'vitest'

import { _resetPollFloor, grantPoll, POLL_MIN_GAP_MS } from './refresh-gate'

// Card t_9ab999a8 — the desktop webapp polling contract: every POLLING dispatcher
// funnels through grantPoll, the single per-address floor, so no endpoint is polled
// more than once per POLL_MIN_GAP_MS no matter how many independent timers line up.

afterEach(() => {
  _resetPollFloor()
  vi.useRealTimers()
})

describe('grantPoll — one loading path, at most one issue per POLL_MIN_GAP_MS', () => {
  it('allows the first poll, declines a second inside the gap, allows one after it', () => {
    vi.useFakeTimers()

    expect(grantPoll('messaging')).toBe(true)
    expect(grantPoll('messaging')).toBe(false)

    vi.advanceTimersByTime(POLL_MIN_GAP_MS)

    expect(grantPoll('messaging')).toBe(true)
  })

  it('tracks each address independently', () => {
    vi.useFakeTimers()

    expect(grantPoll('messaging')).toBe(true)
    // A different address is a different endpoint: its own gap starts fresh.
    expect(grantPoll('sidebar')).toBe(true)
    expect(grantPoll('cron')).toBe(true)

    expect(grantPoll('messaging')).toBe(false)
    expect(grantPoll('sidebar')).toBe(false)
  })
})
