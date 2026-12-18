import { BROWSER_NATIVE_DIAL, buildHermesWebSocketUrl, normalizeBasePath } from '@hermes/shared'

import type { HermesApiRequest } from '@/global'
import {
  beginTranscriptRead,
  cachedConditionalList,
  isConditionalList,
  rememberConditionalList,
  requestCacheKey,
  reuseTranscriptRead,
  transcriptKey
} from '@/lib/browser-fetch-conditioning'
import { readWebappSession, webappSignInRequired } from '@/lib/browser-launch-session'
import { classifyGatewayResponse } from '@/lib/gateway-response-verdict'
import { type BrowserHostGlobals, hasBrowserHostBootstrap } from '@/lib/platform'

export interface BrowserBootstrap {
  authRequired: boolean
  basePath: string
  /** Webapp on an unauthenticated bind: the operator's launch link is the only credential source. */
  privateSession: boolean
  token: string
}

const SESSION_HEADER = 'X-Hermes-Session-Token'
const DEFAULT_TIMEOUT_MS = 30_000
const REAUTH_EVENT = 'hermes:browser-reauth-required'

export class BrowserReauthRequiredError extends Error {
  readonly loginUrl: string
  readonly needsOauthLogin = true

  constructor(message: string, loginUrl: string) {
    super(message)
    this.name = 'BrowserReauthRequiredError'
    this.loginUrl = loginUrl
  }
}

export function browserBootstrap(): BrowserBootstrap | null {
  if (!hasBrowserHostBootstrap()) {return null}

  const win = window as Window & BrowserHostGlobals
  const authRequired = win.__HERMES_AUTH_REQUIRED__ === true
  const basePath = normalizeBasePath(win.__HERMES_BASE_PATH__)
  const privateSession = !authRequired && win.__HERMES_UI_SURFACE__ === 'webapp'
  const token = privateSession ? readWebappSession(basePath) : ''

  return {
    authRequired,
    basePath,
    privateSession,
    token
  }
}

export function endpointUrl(path: string, basePath: string, profile?: null | string): URL {
  const suffix = path.startsWith('/') ? path : `/${path}`
  const normalizedBase = normalizeBasePath(basePath)
  const url = new URL(`${normalizedBase}${suffix}`, window.location.origin)

  if (url.origin !== window.location.origin) {
    throw new Error('Hermes API paths must remain on the Webapp origin')
  }

  if (
    normalizedBase &&
    url.pathname !== normalizedBase &&
    !url.pathname.startsWith(`${normalizedBase}/`)
  ) {
    throw new Error('Hermes API paths must remain inside the configured base path')
  }

  if (profile && !url.searchParams.has('profile')) {
    url.searchParams.set('profile', profile)
  }

  return url
}

/** A socket URL on this origin; its only credential is a one-use ticket, never the session token. */
export function websocketUrl(
  basePath: string,
  path: string,
  credential: { ticket?: string },
  profile?: null | string
): string {
  return buildHermesWebSocketUrl({
    authParam: credential.ticket ? ['ticket', credential.ticket] : undefined,
    basePath,
    params: profile ? { profile } : undefined,
    path
  })
}

function reauthError(
  bootstrap: BrowserBootstrap,
  response: Response,
  text: string
): BrowserReauthRequiredError | null {
  // 401 only: a 5xx may carry a login_url too, and following it would log a healthy user out.
  if (!bootstrap.authRequired || response.status !== 401) {return null}

  let payload: { detail?: unknown; error?: unknown; login_url?: unknown } = {}

  try {
    payload = JSON.parse(text) as typeof payload
  } catch {
    return null
  }

  if (
    !['session_expired', 'unauthenticated'].includes(String(payload.error || '')) ||
    typeof payload.login_url !== 'string'
  ) {
    return null
  }

  let target: URL

  try {
    target = new URL(payload.login_url, window.location.origin)
  } catch {
    return null
  }

  if (target.origin !== window.location.origin) {return null}

  return new BrowserReauthRequiredError(
    `${String(payload.error)}: ${String(payload.detail || 'Unauthorized')}`,
    target.href
  )
}

/**
 * The gateway is starting (`503 gateway_not_ready`) or is momentarily unable to serve (`5xx`).
 *
 * Neither is a failure of the request and NEITHER may open a login page: the caller waits and
 * asks again, showing "the server is starting (N s)" instead of an error. Kept a distinct class so
 * retry loops can branch on it without sniffing message text.
 */
export class BackendUnavailableError extends Error {
  readonly kind: 'outage' | 'starting'
  readonly state: string
  /** The HTTP status the gateway answered with. A caller that reports the failure in its own
   *  words (an upload says `File upload failed (502)`) needs the number: this message carries the
   *  raw proxy body instead. 0 when the answer carried no status of its own. */
  readonly status: number

  constructor(kind: 'outage' | 'starting', state: string, message: string, status = 0) {
    super(message)
    this.name = 'BackendUnavailableError'
    this.kind = kind
    this.state = state
    this.status = status
  }
}

export function navigateToBrowserLogin(error: BrowserReauthRequiredError): void {
  const event = new CustomEvent(REAUTH_EVENT, {
    cancelable: true,
    detail: { loginUrl: error.loginUrl }
  })

  if (window.dispatchEvent(event)) {window.location.assign(error.loginUrl)}
}

interface BrowserFetchRequest {
  body?: BodyInit
  headers?: HeadersInit
  method?: string
  path: string
  profile?: null | string
  timeoutMs?: number
}

export async function browserFetch(
  bootstrap: BrowserBootstrap,
  request: BrowserFetchRequest
): Promise<{ response: Response; text: string }> {
  if (!bootstrap.authRequired && !bootstrap.token) {throw webappSignInRequired()}

  const controller = request.timeoutMs === undefined ? null : new AbortController()
  const timeout = controller ? window.setTimeout(() => controller.abort(), request.timeoutMs) : null
  const headers = new Headers(request.headers)

  if (bootstrap.token) {headers.set(SESSION_HEADER, bootstrap.token)}

  try {
    const response = await fetch(endpointUrl(request.path, bootstrap.basePath, request.profile), {
      body: request.body,
      credentials: 'same-origin',
      headers,
      method: request.method || 'GET',
      signal: controller?.signal
    })

    const text = await response.text()

    if (!response.ok) {
      const verdict = classifyGatewayResponse({ status: response.status, text }, window.location.origin)

      // A starting or momentarily unavailable gateway is an EXPECTATION, not a failed request:
      // the caller backs off and asks again. Without this branch a cold boot surfaced as an error
      // and the boot screen spun forever waiting for a progress event that never came.
      if (verdict.kind === 'starting') {
        throw new BackendUnavailableError(
          'starting',
          verdict.state,
          `gateway starting (${verdict.state})`,
          response.status
        )
      }

      if (verdict.kind === 'outage') {
        throw new BackendUnavailableError(
          'outage',
          verdict.code,
          `${verdict.status}: ${text || response.statusText}`,
          verdict.status
        )
      }

      if (!bootstrap.authRequired && response.status === 401) {throw webappSignInRequired()}

      const authError = reauthError(bootstrap, response, text)

      if (authError) {
        navigateToBrowserLogin(authError)
        throw authError
      }
    }

    return { response, text }
  } finally {
    if (timeout !== null) {window.clearTimeout(timeout)}
  }
}

export async function browserApi<T>(bootstrap: BrowserBootstrap, request: HermesApiRequest): Promise<T> {
  const headers = new Headers()

  // Transcript GETs: share an in-flight read for the same (profile, path) and
  // reuse a window read that already completed within the coalescing window, so
  // an open chat never opens a second `/messages` request for the same window in
  // quick succession.
  const txnKey = transcriptKey(request)
  const reuse = txnKey === null ? undefined : reuseTranscriptRead<T>(txnKey)

  if (reuse !== undefined) {
    return reuse
  }

  // Conditional lists: send the validator we cached last time so an unchanged
  // list answers 304 instead of re-transferring its body.
  if (isConditionalList(request)) {
    const cached = cachedConditionalList<T>(requestCacheKey(request))

    if (cached && !headers.has('If-None-Match')) {
      headers.set('If-None-Match', cached.etag)
    }
  }

  let body: BodyInit | undefined

  if (request.upload) {
    const form = new FormData()

    const blob = new Blob([request.upload.bytes], {
      type: request.upload.contentType || 'application/octet-stream'
    })

    form.append('file', blob, request.upload.filename || 'file')
    body = form
  } else if (request.body !== undefined) {
    headers.set('Content-Type', 'application/json')
    body = JSON.stringify(request.body)
  }

  const run = async (): Promise<T> => {
    const { response, text } = await browserFetch(bootstrap, {
      body,
      headers,
      method: request.method,
      path: request.path,
      profile: request.profile,
      timeoutMs: request.timeoutMs ?? DEFAULT_TIMEOUT_MS
    })

    if (!response.ok) {
      // A 304 means the server validated our If-None-Match and the cached list
      // body is still current. Serve it; never fall into the error path (304 is
      // not 2xx) or parse the empty 304 body.
      if (response.status === 304) {
        const cached = cachedConditionalList<T>(requestCacheKey(request))

        if (cached) {
          return cached.body
        }
      }

      throw new Error(`${response.status}: ${text || response.statusText}`)
    }

    if (!text) {return null as T}

    if (/^\s*<(?:!doctype|html)/i.test(text)) {
      throw new Error(`Hermes API returned HTML for ${request.path}`)
    }

    const parsed: T = JSON.parse(text) as T

    // Cache the validator + body for the next conditional poll of this list.
    if (isConditionalList(request)) {
      const etag = response.headers.get('etag')

      if (etag) {
        rememberConditionalList(requestCacheKey(request), etag, parsed)
      }
    }

    return parsed
  }

  // A transcript GET that passed the reuse check becomes the shared in-flight
  // promise for this (profile, path) until it settles; concurrent callers return
  // it instead of opening another request.
  const promise = run()

  if (txnKey !== null) {
    beginTranscriptRead(txnKey, promise)
  }

  return promise
}

export interface FileEndpointQuery {
  path: string
  profile?: null | string
  session_id?: string
}

/**
 * Where each ticketed file URL reads. A download uses the workspace route native Desktop downloads
 * with, which reads an SSH-backed profile's files on that machine, like the file tree that lists
 * them; media plays through the managed stream route.
 */
export const FILE_ENDPOINTS = { download: '/api/fs/download', stream: '/api/files/stream' } as const

/**
 * URL for a download link or media element, which cannot send the session
 * header. Gated hosts authenticate it with the same-origin cookie. A token
 * session mints a ticket bound to this exact route and query: the session
 * token grants host shells, so it must never reach download history or a
 * copyable media address.
 */
export async function fileEndpointUrl(
  bootstrap: BrowserBootstrap,
  route: 'download' | 'stream',
  query: FileEndpointQuery
): Promise<URL> {
  const params = Object.fromEntries(Object.entries(query).filter(([, value]) => value)) as Record<string, string>
  const url = endpointUrl(FILE_ENDPOINTS[route], bootstrap.basePath)

  Object.entries(params).forEach(([key, value]) => url.searchParams.set(key, value))

  if (bootstrap.token) {
    const result = await browserApi<null | { ticket?: string }>(bootstrap, {
      body: { ...params, route },
      method: 'POST',
      path: '/api/files/ticket'
    })

    const ticket = String(result?.ticket || '')

    if (!ticket) {throw new Error('Hermes did not return a file ticket')}
    url.searchParams.set('ticket', ticket)
  }

  return url
}

/**
 * The sockets a Webapp page dials, each with a one-use ticket minted for that socket alone by an
 * authenticated request on this same origin (the session header on a loopback Webapp, the sign-in
 * cookie on a gated host), so the session token never rides a socket URL that logs, history and
 * proxies keep. Each maps to its name in `POST /api/webapp/socket-ticket?socket=`.
 */
const TICKET_SOCKETS = {
  '/api/audio/speak-stream': 'speak-stream',
  '/api/audio/transcribe-stream': 'transcribe-stream',
  '/api/host-terminal': 'host-terminal',
  '/api/ws': 'gateway'
} as const

export type TicketSocketPath = keyof typeof TICKET_SOCKETS
export type AudioSocketPath = '/api/audio/speak-stream' | '/api/audio/transcribe-stream'

/**
 * Socket *path*'s URL for one dial, carrying a ticket minted for it alone; a failed mint is the
 * reason to show. The gateway socket's mint also checks *profile*, and its `native_dial` makes the
 * client speak the gateway's canonical contract and move the ticket into the socket's subprotocol.
 */
export async function ticketedWebsocketUrl(
  bootstrap: BrowserBootstrap,
  path: TicketSocketPath,
  profile?: null | string
): Promise<string> {
  const gateway = path === '/api/ws'

  const result = await browserApi<null | { ticket?: string }>(bootstrap, {
    method: 'POST',
    path: `/api/webapp/socket-ticket?socket=${TICKET_SOCKETS[path]}`,
    profile: gateway ? profile : undefined
  })

  const ticket = String(result?.ticket || '').trim()

  if (!ticket) {throw new Error(`Hermes did not return a ticket for ${path}`)}

  if (!gateway) {return websocketUrl(bootstrap.basePath, path, { ticket }, profile)}

  const url = new URL(gatewaySocketUrl(bootstrap, profile))
  url.searchParams.set('ticket', ticket)

  return url.toString()
}

/** The credential-free canonical socket URL a browser connection descriptor reports. */
export function gatewaySocketUrl(bootstrap: BrowserBootstrap, profile?: null | string): string {
  const url = new URL(websocketUrl(bootstrap.basePath, '/api/ws', {}, profile))
  url.searchParams.set('native_dial', BROWSER_NATIVE_DIAL)

  return url.toString()
}
