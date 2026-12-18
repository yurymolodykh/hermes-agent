import { describe, expect, it, vi } from 'vitest'

import { healthUrl, MAX_PROBE_ATTEMPTS, probeBackendHealth, probeDelayMs } from './backend-health-probe'

const response = (status: number, text: string) => new Response(text, { status })
const json = (value: unknown) => JSON.stringify(value)

describe('healthUrl', () => {
  it('uses the bare path with no base path', () => {
    expect(healthUrl()).toBe('/api/health')
    expect(healthUrl('/')).toBe('/api/health')
  })

  it('keeps a gateway prefix', () => {
    expect(healthUrl('/hermes/')).toBe('/hermes/api/health')
  })
})

describe('probeDelayMs — growing pause for the readiness probe', () => {
  it('grows the pause 1→2→4→8→16 and caps at 30 s', () => {
    // No pause before the first probe; the FIRST retry waits 1 s, then 2, 4, 8, 16, then it caps at 30.
    expect(probeDelayMs(0)).toBe(1_000)
    expect(probeDelayMs(1)).toBe(2_000)
    expect(probeDelayMs(2)).toBe(4_000)
    expect(probeDelayMs(3)).toBe(8_000)
    expect(probeDelayMs(4)).toBe(16_000)
    // Cap at 30 s — never faster, never a pause-less retry.
    expect(probeDelayMs(5)).toBe(30_000)
    expect(probeDelayMs(20)).toBe(30_000)
  })

  it('defaults a non-positive or fractional attempt to 1 s', () => {
    expect(probeDelayMs(-1)).toBe(1_000)
    expect(probeDelayMs(1.5)).toBe(1_000)
  })

  it('bounds the readiness probe to a small attempt budget', () => {
    // The measured storm was a pause-less loop; the client must give up after a hard ceiling
    // and alert the owner instead of re-probing forever.
    expect(MAX_PROBE_ATTEMPTS).toBeGreaterThan(0)
    expect(MAX_PROBE_ATTEMPTS).toBeLessThanOrEqual(5)
  })
})

describe('probeBackendHealth', () => {
  it('reports ok on 200', async () => {
    const fetchImpl = vi.fn(async () => response(200, json({ status: 'ok' })))

    await expect(probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })).resolves.toEqual({
      busy: false,
      detail: '',
      state: '',
      status: 'ok'
    })
    expect(fetchImpl).toHaveBeenCalledWith('/api/health', expect.objectContaining({ credentials: 'same-origin' }))
  })

  it('reports stale with the gateway phase on 503 gateway_not_ready', async () => {
    const fetchImpl = vi.fn(async () => response(503, json({ error: 'gateway_not_ready', state: 'plugins' })))

    const result = await probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })

    expect(result.status).toBe('stale')
    expect(result.state).toBe('plugins')
    // 503 (starting) is "недоступен", never "занят".
    expect(result.busy).toBe(false)
  })

  it('reports busy on 429 — the entry node saying "slow down", not unavailable', async () => {
    const fetchImpl = vi.fn(async () => response(429, json({ detail: 'too often' })))

    const result = await probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })

    expect(result.status).toBe('stale')
    expect(result.busy).toBe(true)
  })

  it('reports stale on an identity-store 503 (server up, retry)', async () => {
    const fetchImpl = vi.fn(async () => response(503, json({ error: 'identity_store_unavailable' })))

    const result = await probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })

    expect(result.status).toBe('stale')
    expect(result.detail).toContain('identity_store_unavailable')
    expect(result.busy).toBe(false)
  })

  it('reports stale on a transport failure instead of throwing', async () => {
    const fetchImpl = vi.fn(async () => {
      throw new Error('ECONNREFUSED')
    })

    const result = await probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })

    expect(result.status).toBe('stale')
    expect(result.detail).toContain('ECONNREFUSED')
    expect(result.busy).toBe(false)
  })

  it('reports stale on 401 without inventing a session verdict', async () => {
    const fetchImpl = vi.fn(async () => response(401, json({ detail: 'Unauthorized' })))

    await expect(probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })).resolves.toMatchObject({
      status: 'stale'
    })
  })
})
