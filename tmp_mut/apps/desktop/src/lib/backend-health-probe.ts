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
}

/** How often the overlay asks while the backend is not ready. */
export const HEALTH_PROBE_INTERVAL_MS = 2_000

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
      return { detail: '', state: '', status: 'ok' }
    }

    if (verdict.kind === 'starting') {
      return { detail: GATEWAY_NOT_READY, state: verdict.state, status: 'stale' }
    }

    return {
      detail: verdict.kind === 'outage' ? `${verdict.status}${verdict.code ? ` ${verdict.code}` : ''}` : `${response.status}`,
      state: '',
      status: 'stale'
    }
  } catch (error) {
    return {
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
