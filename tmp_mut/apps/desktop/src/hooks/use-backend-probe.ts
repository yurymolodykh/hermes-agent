/**
 * Keep `boot.backendProbe` current while a boot surface is on screen.
 *
 * Shared by the full-screen cold-start overlay and the onboarding `Preparing` screen: both show
 * a spinner that used to have no signal behind it (the Electron boot channel never reports the
 * renderer's own `503 gateway_not_ready`). One poll, one clock — the seconds count from the FIRST
 * unsuccessful probe, so the copy does not restart every 2 s.
 */
import { useEffect } from 'react'

import { HEALTH_PROBE_INTERVAL_MS, probeBackendHealth } from '@/lib/backend-health-probe'
import { setBackendProbe } from '@/store/boot'

export function useBackendProbe(active: boolean): void {
  useEffect(() => {
    if (!active) {
      return
    }

    let cancelled = false
    let since: number | null = null

    const tick = async () => {
      const result = await probeBackendHealth()

      if (cancelled) {
        return
      }

      if (result.status === 'ok') {
        since = null
      } else if (since === null) {
        since = Date.now()
      }

      setBackendProbe({ at: Date.now(), state: result.state, status: result.status }, since ?? undefined)
    }

    void tick()
    const timer = window.setInterval(() => void tick(), HEALTH_PROBE_INTERVAL_MS)

    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [active])
}
