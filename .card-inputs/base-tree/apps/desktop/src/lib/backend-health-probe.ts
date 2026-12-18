/**
 * The renderer's own look at `/api/health` while the backend is coming up.
 *
 * The Electron boot channel reports the steps MAIN knows about. During a cold start the renderer's
 * requests meet `503 {"error":"gateway_not_ready"}` and nothing on that channel says so, which is
 * why the `Preparing` screen used to spin forever. This poll gives the overlay a real signal:
 * whether the gateway answers, which phase it names, and for how long we have been waiting.
 *
 * Pure aside from the injected `fetch`/clock so the loop is testable without a browser.
 */
import { classifyGatewayResponse, GATEWAY_NOT_READY } from '@/lib/gateway-response-verdict'

export type HealthProbeStatus = 'ok' | 'stale' | 'unknown'

export interface HealthProbeResult {
  status: HealthProbeStatus
  /** The gateway's own phase name, when it reported `gateway_not_ready`. */
  state: string
  /** Short human detail for diagnostics; never shown raw to the user. */
  detail: string
  /**
   * True when the backend is UP but rate-limited this client (an HTTP 429 —
   * "занят" / busy), as opposed to genuinely unreachable or still starting
   * ("недоступен" / unavailable). The probe must draw that line separately so
   * the UI says "busy" instead of "unavailable" and so it knows not to hammer
   * the entry node: a 429 is the node telling us to slow down.
   */
  busy: boolean
}

/**
 * Growing pause between probes while the backend is not answering, ms:
 * 1→2→4→8→16→30 (capped at 30 s). The old fixed 2 s loop hammered the entry
 * node — measured 36 005 "too often" answers in one minute at a 1200/min cap.
 * `attempt` is the number of consecutive unsuccessful probes already done, so
 * the FIRST retry waits 1 s, the second 2 s, and so on.
 */
export function probeDelayMs(attempt: number): number {
  if (!Number.isInteger(attempt) || attempt <= 0) {
    return 1_000
  }

  return Math.min(1_000 * 2 ** attempt, 30_000)
}

/**
 * Hard ceiling on consecutive unsuccessful probes before the readiness check
 * gives up and surfaces "занят"/"недоступен" + the owner alert. After this
 * many failures the client stops re-probing on its own (no pause-less loop).
 */
export const MAX_PROBE_ATTEMPTS = 3

/** Health endpoint on this origin, honouring a base path (a gateway behind a prefix). */
export function healthUrl(basePath = ''): string {
  const normalized = basePath && basePath !== '/' ? basePath.replace(/\/+$/, '') : ''

  return `${normalized}/api/health`
}

/**
 * One health probe. Never throws: a transport failure, a timeout and a 5xx all read `stale` —
 * "the backend is not answering yet" — which is exactly what the overlay must show.
 */
export async function probeBackendHealth(
  options: { basePath?: string; fetchImpl?: typeof fetch; timeoutMs?: number } = {}
): Promise<HealthProbeResult> {
  const fetchImpl = options.fetchImpl ?? globalThis.fetch
  const controller = typeof AbortController === 'undefined' ? null : new AbortController()
  const timeout = controller ? setTimeout(() => controller.abort(), options.timeoutMs ?? 5_000) : null

  try {
    const response = await fetchImpl(healthUrl(options.basePath), {
      cache: 'no-store',
      // A cookie session must ride the probe: an unauthenticated probe cannot tell "starting"
      // from "signed out", and a 401 is not something this probe acts on.
      credentials: 'same-origin',
      signal: controller?.signal
    })

    const text = await response.text()
    const verdict = classifyGatewayResponse({ status: response.status, text })

    if (verdict.kind === 'ready') {
      return { busy: false, detail: '', state: '', status: 'ok' }
    }

    // A 429 is the entry node saying "slow down — I am busy with you" (the
    // rate-limit the client was hammering). It is NOT an outage and NOT
    // "still starting": it is the one signal that must pace us down and be
    // shown as "занят" (busy), never as "недоступен" (unavailable).
    if (response.status === 429) {
      return { busy: true, detail: '429', state: '', status: 'stale' }
    }

    if (verdict.kind === 'starting') {
      return { busy: false, detail: GATEWAY_NOT_READY, state: verdict.state, status: 'stale' }
    }

    return {
      busy: false,
      detail: verdict.kind === 'outage' ? `${verdict.status}${verdict.code ? ` ${verdict.code}` : ''}` : `${response.status}`,
      state: '',
      status: 'stale'
    }
  } catch (error) {
    return {
      busy: false,
      detail: error instanceof Error ? error.message : 'probe failed',
      state: '',
      status: 'stale'
    }
  } finally {
    if (timeout !== null) {
      clearTimeout(timeout)
    }
  }
}
