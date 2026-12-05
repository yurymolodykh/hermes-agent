/**
 * Keep `boot.backendProbe` current while a boot surface is on screen.
 *
 * Shared by the full-screen cold-start overlay and the onboarding `Preparing` screen: both show
 * a spinner that used to have no signal behind it (the Electron boot channel never reports the
 * renderer's own `503 gateway_not_ready`). One poll, one clock — the seconds count from the FIRST
 * unsuccessful probe, so the copy does not restart every poll.
 *
 * Pacing: the readiness probe must NOT hammer the entry node. The fixed 2 s loop this replaced
 * produced a measured 36 005 "too often" answers in a single minute at a 1200/min cap — a storm
 * of `429` that both failed and told us to slow down. So the pause between probes GROWS
 * 1→2→4→8→…→30 s per consecutive failure, and after MAX_PROBE_ATTEMPTS consecutive failures the
 * probe stops pacing itself: it surfaces "занят" (busy, a 429) vs "недоступен" (unavailable) and
 * the overlay shows the owner alert — it never retries in a pause-less loop.
 */
import { useEffect } from 'react'

import { MAX_PROBE_ATTEMPTS, probeBackendHealth, probeDelayMs } from '@/lib/backend-health-probe'
import { setBackendProbe } from '@/store/boot'

export function useBackendProbe(active: boolean): void {
  useEffect(() => {
    if (!active) {
      return
    }

    let cancelled = false
    let since: number | null = null
    let consecutiveFailures = 0
    let timer: ReturnType<typeof setTimeout> | null = null

    const schedule = (delayMs: number) => {
      if (cancelled) {
        return
      }

      timer = setTimeout(() => void tick(), delayMs)
    }

    const tick = async () => {
      const result = await probeBackendHealth()

      if (cancelled) {
        return
      }

      if (result.status === 'ok') {
        // Healthy — reset the failure clock; the gateway opening tears the overlay down.
        since = null
        consecutiveFailures = 0
        setBackendProbe(
          { at: Date.now(), busy: result.busy, exhausted: false, state: result.state, status: result.status },
          since ?? undefined
        )
        schedule(probeDelayMs(0))

        return
      }

      if (since === null) {
        since = Date.now()
      }

      consecutiveFailures += 1
      const exhausted = consecutiveFailures >= MAX_PROBE_ATTEMPTS
      setBackendProbe(
        {
          at: Date.now(),
          busy: result.busy,
          exhausted,
          state: result.state,
          status: result.status
        },
        since
      )

      if (exhausted) {
        // Попытки исчерпаны: «занят»/«недоступен» + тревога владельцу уже выставлены в overlay.
        // Не повторяем дальше в цикле — только внешнее действие (повторный boot) перезапустит пробу.
        return
      }

      schedule(probeDelayMs(consecutiveFailures))
    }

    void tick()

    return () => {
      cancelled = true

      if (timer) {
        clearTimeout(timer)
      }
    }
  }, [active])
}
