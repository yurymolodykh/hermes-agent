import type { HermesApiRequest } from '@/global'

/**
 * Conditional revalidation, in-flight dedup and recent-window coalescing for the
 * browser-hosted Webapp's GET traffic, at the single HTTP choke point every
 * renderer REST request crosses (`browserFetch`/`browserApi` in
 * browser-transport.ts).
 *
 * The backend serves strong, order-independent ETags for the list endpoints
 * below (hermes_cli/web_routers/_conditional.py). The dashboard got its
 * client half in t_132106c9; this module is the Webapp's half: send the cached
 * validator back with If-None-Match so an unchanged list answers 304 with an
 * empty body instead of re-transferring (and the Webapp re-parsing) the same
 * payload, deduplicate simultaneous transcript reads, and never re-request a
 * transcript window that was loaded in the last few seconds.
 *
 * Nothing here invents network behaviour the server does not already have — if
 * the request is not one of the ETag-served GETs it is passed through untouched.
 */

/** The ETag-served list GETs that answer If-None-Match with a 304 (see
 *  `_conditional.py`). The trailing `/api/sessions?` match keeps the URL's
 *  query string (limit/offset/order/filters) while excluding
 *  `/api/sessions/{id}/messages` and other per-session sub-resources, which the
 *  server does not tag. */
const CONDITIONAL_LIST_PREFIXES = [
  '/api/sessions?',
  '/api/cron/jobs',
  '/api/profiles/sessions/sidebar',
  '/api/profiles/sessions?',
  '/api/plugins/kanban/board'
]

/** Bodies are cached for conditional lists so a 304 can reuse the last parsed
 *  JSON instead of re-reading the response (and, across the wire, the re-sent
 *  body) — keyed by the fully-scoped path so two profiles never share a row. */
const _conditionalCache = new Map<string, { etag: string; body: unknown }>()

/**
 * The transcript GET coalescing key, or null for any request this module does not
 * touch. Dedup and the recent-window guard both key on the request identity:
 * profile + path (the exact URL, so different pagination windows stay distinct).
 */
function conditionalKey(request: HermesApiRequest): string | null {
  if ((request.method ?? 'GET').toUpperCase() !== 'GET') {
    return null
  }

  return request.profile && request.profile.length ? `${request.profile}\u0000${request.path}` : request.path
}

/** Public identity key for module bookkeeping: the same (profile, path) pairing
 *  `cachedConditionalList`/`rememberConditionalList` use. */
export function requestCacheKey(request: HermesApiRequest): string | null {
  return conditionalKey(request)
}

export function isConditionalList(request: HermesApiRequest): boolean {
  if ((request.method ?? 'GET').toUpperCase() !== 'GET') {
    return false
  }

  return CONDITIONAL_LIST_PREFIXES.some(prefix => request.path.startsWith(prefix))
}

/** Transcript reads (`/api/sessions/{id}/messages`): concurrent identical GETs
 *  for one session share a single in-flight request, and a window read in the
 *  last `TRANSCRIPT_COALESCE_MS` is served from that recent result instead of
 *  opening a new request — an open chat that gets two refresh signals inside the
 *  window issues one GET, not two. */
const TRANSCRIPT_PATH_RE = /\/api\/sessions\/[^/]+\/messages/
export const TRANSCRIPT_COALESCE_MS = 10_000

const _transcriptInflight = new Map<string, Promise<unknown>>()
const _transcriptRecent = new Map<string, { at: number; body: unknown }>()

/** The key for a transcript GET, else null. */
export function transcriptKey(request: HermesApiRequest): string | null {
  if ((request.method ?? 'GET').toUpperCase() !== 'GET') {
    return null
  }

  if (!TRANSCRIPT_PATH_RE.test(request.path)) {
    return null
  }

  return conditionalKey(request)
}

/** If a transcript GET for this key is already in flight or was read within the
 *  coalescing window, return the promise/body to reuse; the caller sends no
 *  request and resolves with this instead. `undefined` means "go fetch". */
export function reuseTranscriptRead<T>(key: string): Promise<T> | T | undefined {
  const inflight = _transcriptInflight.get(key)

  if (inflight) {
    return inflight as Promise<T>
  }

  const recent = _transcriptRecent.get(key)
  if (recent && Date.now() - recent.at < TRANSCRIPT_COALESCE_MS) {
    return recent.body as T
  }

  return undefined
}

/** Remember that a transcript GET has started so a concurrent caller shares it. */
export function beginTranscriptRead<T>(key: string, promise: Promise<T>): void {
  _transcriptInflight.set(key, promise)
  void promise.then(
    body => {
      _transcriptRecent.set(key, { at: Date.now(), body })
      // A settled row is only reusable while it is genuinely fresh; never keep
      // it so long it could hand back a stale transcript to a later refresh.
      if (_transcriptInflight.get(key) === promise) {
        _transcriptInflight.delete(key)
      }
    },
    () => {
      if (_transcriptInflight.get(key) === promise) {
        _transcriptInflight.delete(key)
      }
    }
  )
}

/** The cached {etag, body} for a conditional-list GET, else null. */
export function cachedConditionalList<T>(key: string | null): { etag: string; body: T } | null {
  if (key === null) {
    return null
  }

  const entry = _conditionalCache.get(key)
  return entry ? { etag: entry.etag, body: entry.body as T } : null
}

/** Store a freshly-fetched conditional-list body + its ETag for the next poll. */
export function rememberConditionalList<T>(key: string | null, etag: string, body: T): void {
  if (key === null) {
    return
  }

  _conditionalCache.set(key, { etag, body })
}

/** Module-state reset for tests / HMR. */
export function resetBrowserFetchConditioning(): void {
  _conditionalCache.clear()
  _transcriptInflight.clear()
  _transcriptRecent.clear()
}
