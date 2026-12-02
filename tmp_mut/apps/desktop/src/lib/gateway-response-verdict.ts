/**
 * What an HTTP answer from the gateway actually MEANS for this client.
 *
 * The gateway already says, in machine-readable form, whether it is up. Two answers were being
 * collapsed into "failed" before this module existed:
 *
 *  * `503 {"error": "gateway_not_ready", "state": ...}` — the server is starting (cold boot,
 *    a plugin warm-up, a restart). The request did not fail, it arrived too early.
 *  * `503 {"error": "identity_store_unavailable"}` — the server is up and the session was NOT
 *    rejected; only its own users file could not be read. The answer is "retry".
 *
 * Neither may send the user to a login page, and neither may render as a hard failure: the
 * renderer shows "the server is starting (N s)" and keeps polling `/api/health`. A 401 is the one
 * and only sign-in trigger, and only when the body names the session as the reason — an expired
 * or revoked session, not an outage.
 *
 * Pure and framework-free so every branch is assertable with a plain object.
 */

/** Seconds of waiting before the boot screen starts explaining itself. */
export const BACKEND_STARTING_NOTICE_AFTER_S = 3

/** The gateway's own "I am still starting" error code (`gateway/run_api.py`). */
export const GATEWAY_NOT_READY = 'gateway_not_ready'

/** The gate's "my identity store is unreadable" error code (`dashboard_auth/request_utils.py`). */
export const IDENTITY_STORE_UNAVAILABLE = 'identity_store_unavailable'

export type GatewayResponseVerdict =
  /** Serve it. */
  | { kind: 'ready' }
  /** The server is starting; wait and poll again. `state` is the gateway's own phase name. */
  | { kind: 'starting'; state: string }
  /** A 5xx that is not a rejection: retry with backoff, never a login redirect. */
  | { kind: 'outage'; code: string; status: number }
  /** The session really is gone: the only verdict that navigates to `loginUrl`. */
  | { kind: 'reauth'; loginUrl: string; reason: string }
  /** Any other non-ok answer: the caller decides, but no redirect happens. */
  | { kind: 'rejected'; status: number }

export interface GatewayResponseLike {
  status: number
  /** Response body text, already decoded. */
  text?: string
}

function parseBody(text: string | undefined): Record<string, unknown> {
  if (!text) {
    return {}
  }

  try {
    const parsed: unknown = JSON.parse(text)

    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {}
  } catch {
    return {}
  }
}

function stringField(body: Record<string, unknown>, key: string): string {
  const value = body[key]

  return typeof value === 'string' ? value : ''
}

/**
 * Reasons a 401 legitimately names. `session_expired` / `unauthenticated` are the gate's `error`
 * values; `invalid_or_expired_session`, `credential_revoked` and `signed_out` are its `reason`
 * values (a credential that moved on is "sign in again", not an outage).
 */
const REAUTH_ERRORS = ['session_expired', 'unauthenticated', 'session_revoked']
const REAUTH_REASONS = ['invalid_or_expired_session', 'credential_revoked', 'signed_out', 'no_cookie']

/** The same-origin login URL a 401 carries, or `''` when it is missing or cross-origin. */
function loginUrlOf(body: Record<string, unknown>, origin: string): string {
  const raw = stringField(body, 'login_url')

  if (!raw) {
    return ''
  }

  try {
    const target = new URL(raw, origin || 'http://localhost')

    if (origin && target.origin !== origin) {
      return ''
    }

    return target.href
  } catch {
    return ''
  }
}

/**
 * Classify one gateway answer.
 *
 * `origin` is `window.location.origin` at the call site (the login URL must stay same-origin).
 * The 5xx branch is checked BEFORE any reauth reasoning, so an outage can never be mistaken for
 * a dead session even if a proxy rewrites the body.
 */
export function classifyGatewayResponse(
  response: GatewayResponseLike,
  origin = ''
): GatewayResponseVerdict {
  const { status } = response

  if (status >= 200 && status < 300) {
    return { kind: 'ready' }
  }

  const body = parseBody(response.text)
  const code = stringField(body, 'error')

  // `gateway_not_ready` arrives as a 503, and it means "arrived too early", not "failed": the
  // server is starting and will answer. Checked before the 5xx branch on purpose.
  if (code === GATEWAY_NOT_READY) {
    return { kind: 'starting', state: stringField(body, 'state') || 'starting' }
  }

  // 5xx: the server is up but cannot serve this moment. Never a redirect, never "signed out".
  if (status >= 500) {
    return {
      code: code || (status === 503 && stringField(body, 'detail').includes('unreachable') ? 'provider_unreachable' : ''),
      kind: 'outage',
      status
    }
  }

  if (status === 401) {
    const reason = stringField(body, 'reason')
    const loginUrl = loginUrlOf(body, origin)
    const namesSession = REAUTH_ERRORS.includes(code) || REAUTH_REASONS.includes(reason)

    // A 401 without a same-origin login target, or one that names something else entirely, is
    // not a sign-in instruction; the caller keeps whatever it was doing.
    if (namesSession && loginUrl) {
      return { kind: 'reauth', loginUrl, reason: reason || code }
    }
  }

  return { kind: 'rejected', status }
}

/** The boot overlay's copy for a waiting backend; `seconds` counts from the first failed try. */
export function backendStartingMessage(seconds: number, translate: (key: string, n?: number) => string): string {
  const waited = Math.max(0, Math.floor(seconds))

  return waited < BACKEND_STARTING_NOTICE_AFTER_S
    ? translate('boot.backend.starting')
    : translate('boot.backend.startingFor', waited)
}
