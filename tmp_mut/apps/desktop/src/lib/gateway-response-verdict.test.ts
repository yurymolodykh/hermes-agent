import { describe, expect, it } from 'vitest'

import {
  BACKEND_STARTING_NOTICE_AFTER_S,
  backendStartingMessage,
  classifyGatewayResponse,
  GATEWAY_NOT_READY,
  IDENTITY_STORE_UNAVAILABLE
} from './gateway-response-verdict'

const ORIGIN = 'https://hermes.example'

const json = (value: unknown) => JSON.stringify(value)

describe('classifyGatewayResponse', () => {
  it('serves a 200', () => {
    expect(classifyGatewayResponse({ status: 200, text: '{}' }, ORIGIN)).toEqual({ kind: 'ready' })
  })

  it('treats 503 gateway_not_ready as "still starting", with the gateway phase', () => {
    const verdict = classifyGatewayResponse(
      { status: 503, text: json({ error: GATEWAY_NOT_READY, state: 'plugins' }) },
      ORIGIN
    )

    expect(verdict).toEqual({ kind: 'starting', state: 'plugins' })
  })

  it('treats a 503 identity_store_unavailable as an outage to retry, never a login', () => {
    const verdict = classifyGatewayResponse(
      { status: 503, text: json({ error: IDENTITY_STORE_UNAVAILABLE, detail: 'x' }) },
      ORIGIN
    )

    expect(verdict).toEqual({ code: IDENTITY_STORE_UNAVAILABLE, kind: 'outage', status: 503 })
    expect(verdict).not.toHaveProperty('loginUrl')
  })

  it('never redirects on a 500, even when the body looks like a session error', () => {
    const verdict = classifyGatewayResponse(
      { status: 500, text: json({ error: 'session_expired', login_url: '/login' }) },
      ORIGIN
    )

    expect(verdict.kind).toBe('outage')
    expect(verdict).not.toHaveProperty('loginUrl')
  })

  it('redirects on 401 invalid_or_expired_session to a same-origin login_url', () => {
    const verdict = classifyGatewayResponse(
      {
        status: 401,
        text: json({
          error: 'session_expired',
          reason: 'invalid_or_expired_session',
          login_url: '/login?next=%2F'
        })
      },
      ORIGIN
    )

    expect(verdict).toEqual({
      kind: 'reauth',
      loginUrl: `${ORIGIN}/login?next=%2F`,
      reason: 'invalid_or_expired_session'
    })
  })

  it('redirects on a revoked credential', () => {
    const verdict = classifyGatewayResponse(
      {
        status: 401,
        text: json({ error: 'session_revoked', reason: 'credential_revoked', login_url: '/login' })
      },
      ORIGIN
    )

    expect(verdict.kind).toBe('reauth')
  })

  it('does not redirect on a cross-origin login_url', () => {
    const verdict = classifyGatewayResponse(
      {
        status: 401,
        text: json({
          error: 'session_expired',
          reason: 'invalid_or_expired_session',
          login_url: 'https://evil.example/login'
        })
      },
      ORIGIN
    )

    expect(verdict).toEqual({ kind: 'rejected', status: 401 })
  })

  it('does not redirect on a 401 that names nothing about the session', () => {
    const verdict = classifyGatewayResponse({ status: 401, text: json({ detail: 'Unauthorized' }) }, ORIGIN)

    expect(verdict).toEqual({ kind: 'rejected', status: 401 })
  })

  it('does not redirect on an HTML 401 body', () => {
    expect(
      classifyGatewayResponse({ status: 401, text: '<!doctype html><h1>nope</h1>' }, ORIGIN)
    ).toEqual({ kind: 'rejected', status: 401 })
  })

  it('keeps a 503 with no body as a plain outage', () => {
    expect(classifyGatewayResponse({ status: 503 }, ORIGIN)).toEqual({
      code: '',
      kind: 'outage',
      status: 503
    })
  })
})

describe('backendStartingMessage', () => {
  const translate = (key: string, n?: number) => `${key}${n === undefined ? '' : `:${n}`}`

  it('shows the plain line before the notice threshold', () => {
    expect(backendStartingMessage(0, translate)).toBe('boot.backend.starting')
    expect(backendStartingMessage(BACKEND_STARTING_NOTICE_AFTER_S - 1, translate)).toBe(
      'boot.backend.starting'
    )
  })

  it('counts the seconds once the wait is worth explaining', () => {
    expect(backendStartingMessage(42, translate)).toBe('boot.backend.startingFor:42')
  })
})
