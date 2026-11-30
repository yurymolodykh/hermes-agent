import { describe, expect, it, vi } from 'vitest'

import { healthUrl, probeBackendHealth } from './backend-health-probe'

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

describe('probeBackendHealth', () => {
  it('reports ok on 200', async () => {
    const fetchImpl = vi.fn(async () => response(200, json({ status: 'ok' })))

    await expect(probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })).resolves.toEqual({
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
  })

  it('reports stale on an identity-store 503 (server up, retry)', async () => {
    const fetchImpl = vi.fn(async () => response(503, json({ error: 'identity_store_unavailable' })))

    const result = await probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })

    expect(result.status).toBe('stale')
    expect(result.detail).toContain('identity_store_unavailable')
  })

  it('reports stale on a transport failure instead of throwing', async () => {
    const fetchImpl = vi.fn(async () => {
      throw new Error('ECONNREFUSED')
    })

    const result = await probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })

    expect(result.status).toBe('stale')
    expect(result.detail).toContain('ECONNREFUSED')
  })

  it('reports stale on 401 without inventing a session verdict', async () => {
    const fetchImpl = vi.fn(async () => response(401, json({ detail: 'Unauthorized' })))

    await expect(probeBackendHealth({ fetchImpl: fetchImpl as unknown as typeof fetch })).resolves.toMatchObject({
      status: 'stale'
    })
  })
})
