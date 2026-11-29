/**
 * Reviewer probe #3 (t_f0a3636b): the transport's own 503 classification, called directly —
 * proves the boot-waiting signal (`kind: 'starting'`, phase name) is unchanged by the fix.
 */
import { writeFileSync, appendFileSync } from 'node:fs'

import { afterEach, describe, expect, it, vi } from 'vitest'

import { BackendUnavailableError, browserFetch, type BrowserBootstrap } from './browser-transport'

const OUT = process.env.REVIEWER_PROBE_OUT || '/tmp/reviewer-probe3.jsonl'
const boot: BrowserBootstrap = { authRequired: true, basePath: '', privateSession: false, token: '' }

afterEach(() => {
  vi.unstubAllGlobals()
})

async function call(status: number, body: string) {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status })))
  const error: unknown = await browserFetch(boot, { path: '/api/sessions' }).catch((e: unknown) => e)

  return error instanceof BackendUnavailableError
    ? { ctor: error.constructor.name, kind: error.kind, message: error.message, state: error.state, status: error.status }
    : { ctor: error instanceof Error ? error.constructor.name : typeof error, message: String(error) }
}

describe('REVIEWER PROBE 3 — transport classification', () => {
  it('records', async () => {
    writeFileSync(OUT, '')

    appendFileSync(OUT, `${JSON.stringify({ case: '503-gateway_not_ready', ...(await call(503, JSON.stringify({ error: 'gateway_not_ready', state: 'plugins' }))) })}\n`)
    appendFileSync(OUT, `${JSON.stringify({ case: '502-proxy-html', ...(await call(502, '<html><body><h1>502 Bad Gateway</h1></body></html>')) })}\n`)
    appendFileSync(OUT, `${JSON.stringify({ case: '503-identity_store', ...(await call(503, JSON.stringify({ error: 'identity_store_unavailable', detail: 'x' }))) })}\n`)
  })
})
