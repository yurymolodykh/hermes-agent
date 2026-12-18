import { afterEach, describe, expect, it, vi } from 'vitest'

import { BackendUnavailableError, browserFetch, type BrowserBootstrap } from './browser-transport'
import { GATEWAY_NOT_READY, IDENTITY_STORE_UNAVAILABLE } from './gateway-response-verdict'

const boot: BrowserBootstrap = {
  authRequired: true,
  basePath: '',
  privateSession: false,
  token: ''
}

const json = (value: unknown) => JSON.stringify(value)

function stubFetch(status: number, body: string) {
  const mock = vi.fn(async () => new Response(body, { status }))
  vi.stubGlobal('fetch', mock)

  return mock
}

/** Every `hermes:browser-reauth-required` the transport dispatched during the test. */
function watchReauth() {
  const seen: string[] = []
  window.addEventListener(
    'hermes:browser-reauth-required',
    event => {
      event.preventDefault()
      seen.push(String((event as CustomEvent<{ loginUrl?: string }>).detail.loginUrl || ''))
    },
    { once: true }
  )

  return seen
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('browserFetch and the three answers that must not be confused', () => {
  it('503 gateway_not_ready waits: no reauth, a starting error naming the phase', async () => {
    stubFetch(503, json({ error: GATEWAY_NOT_READY, state: 'plugins' }))
    const reauth = watchReauth()

    const error = await browserFetch(boot, { path: '/api/sessions' }).catch(e => e)

    expect(error).toBeInstanceOf(BackendUnavailableError)
    expect(error.kind).toBe('starting')
    expect(error.state).toBe('plugins')
    expect(reauth).toEqual([])
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1)
  })

  it('503 identity_store_unavailable retries: server is up, the session is NOT rejected', async () => {
    stubFetch(503, json({ error: IDENTITY_STORE_UNAVAILABLE, detail: 'users file unreadable' }))
    const reauth = watchReauth()

    const error = await browserFetch(boot, { path: '/api/auth/me' }).catch(e => e)

    expect(error).toBeInstanceOf(BackendUnavailableError)
    expect(error.kind).toBe('outage')
    expect(reauth).toEqual([])
  })

  it('500 never redirects, even when the body names a session', async () => {
    stubFetch(500, json({ error: 'session_expired', login_url: '/login' }))
    const reauth = watchReauth()

    const error = await browserFetch(boot, { path: '/api/auth/me' }).catch(e => e)

    expect(error).toBeInstanceOf(BackendUnavailableError)
    expect(error.kind).toBe('outage')
    expect(reauth).toEqual([])
  })

  it('401 invalid_or_expired_session is the only redirect', async () => {
    stubFetch(
      401,
      json({
        detail: 'Session expired',
        error: 'session_expired',
        login_url: '/login?next=%2F',
        reason: 'invalid_or_expired_session'
      })
    )

    await expect(browserFetch(boot, { path: '/api/auth/me' })).rejects.toMatchObject({
      name: 'BrowserReauthRequiredError',
      loginUrl: `${window.location.origin}/login?next=%2F`
    })
  })

  it('a 401 that names no session does not redirect', async () => {
    stubFetch(401, json({ detail: 'Unauthorized' }))
    const reauth = watchReauth()

    // browserFetch answers with the response; browserApi is what turns a non-ok into an error.
    const { response } = await browserFetch(boot, { path: '/api/auth/me' })

    expect(response.status).toBe(401)
    expect(reauth).toEqual([])
  })
})
