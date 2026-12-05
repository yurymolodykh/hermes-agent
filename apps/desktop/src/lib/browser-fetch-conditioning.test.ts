import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  beginTranscriptRead,
  cachedConditionalList,
  isConditionalList,
  rememberConditionalList,
  resetBrowserFetchConditioning,
  reuseTranscriptRead,
  TRANSCRIPT_COALESCE_MS,
  transcriptKey
} from './browser-fetch-conditioning'

afterEach(() => {
  resetBrowserFetchConditioning()
  vi.useRealTimers()
})

const listGet = (path: string) => ({ path, method: 'GET' })

describe('isConditionalList', () => {
  it('matches the ETag-served list endpoints', () => {
    expect(isConditionalList(listGet('/api/sessions?limit=40&offset=0&order=created'))).toBe(true)
    expect(isConditionalList(listGet('/api/cron/jobs'))).toBe(true)
    expect(isConditionalList(listGet('/api/cron/jobs?profile=alice'))).toBe(true)
    expect(isConditionalList(listGet('/api/profiles/sessions/sidebar'))).toBe(true)
    expect(isConditionalList(listGet('/api/profiles/sessions?limit=40&profile=all'))).toBe(true)
    expect(isConditionalList(listGet('/api/plugins/kanban/board'))).toBe(true)
  })

  it('does not match per-session sub-resources or writes', () => {
    expect(isConditionalList(listGet('/api/sessions/abc123/messages?limit=120'))).toBe(false)
    expect(isConditionalList(listGet('/api/sessions/abc123'))).toBe(false)
    expect(isConditionalList({ path: '/api/sessions?limit=40', method: 'POST' })).toBe(false)
    expect(isConditionalList(listGet('/api/status'))).toBe(false)
  })
})

describe('conditional list cache', () => {
  it('round-trips a body + etag and scopes by profile', () => {
    const key = '/api/cron/jobs'
    expect(cachedConditionalList(key)).toBeNull()

    rememberConditionalList(key, 'W/"abc"', [{ id: 'j1' }])
    const cached = cachedConditionalList(key)
    expect(cached?.etag).toBe('W/"abc"')
    expect(cached?.body).toEqual([{ id: 'j1' }])

    // A different profile key has no entry.
    const profiled = '/api/cron/jobs?profile=alice'
    expect(cachedConditionalList(profiled)).toBeNull()
  })

  it('remembers under the resolved requestCacheKey that conditioning reads', async () => {
    // The browser-transport wiring passes requestCacheKey(request) which nulls on
    // non-GET; conditional-list GETs always resolve to a concrete key.
    const { requestCacheKey } = await import('./browser-fetch-conditioning')
    const req = { path: '/api/cron/jobs', method: 'GET' }
    const key = requestCacheKey(req)
    expect(key).not.toBeNull()
    rememberConditionalList(key, '"etag-1"', [1, 2, 3])
    expect(cachedConditionalList(key)?.body).toEqual([1, 2, 3])
  })
})

describe('transcript coalescing', () => {
  const txn = (id = 'sess-1', profile?: string) => ({ path: `/api/sessions/${id}/messages?limit=120`, method: 'GET', profile })

  it('keys only /messages GETs', () => {
    expect(transcriptKey(txn())).toBeTruthy()
    expect(transcriptKey({ path: '/api/sessions?limit=40', method: 'GET' })).toBeNull()
    expect(transcriptKey({ path: '/api/sessions/sess-1', method: 'GET' })).toBeNull()
    expect(transcriptKey({ path: '/api/sessions/sess-1/messages', method: 'POST' })).toBeNull()
  })

  it('shares an in-flight transcript read across concurrent callers', async () => {
    const key = transcriptKey(txn())!

    let resolve: (v: unknown) => void = () => {}

    const first = new Promise(resolveFn => {
      resolve = resolveFn
    })

    beginTranscriptRead(key, first)

    // A second caller for the same key gets the same promise, not a new fetch.
    const shared = reuseTranscriptRead(key)
    expect(shared).toBe(first)

    resolve({ ok: true })
    await shared
    // After settlement it is no longer in flight.
    expect(reuseTranscriptRead(key)).not.toBe(first)
  })

  it('reuses a window read that completed recently (within the coalescing window)', async () => {
    vi.useFakeTimers()
    const key = transcriptKey(txn())!
    const promise = Promise.resolve({ messages: ['a'] })
    beginTranscriptRead(key, promise)
    await promise

    // Inside the window: serve the recent body without a request.
    const reused = reuseTranscriptRead(key)
    expect(reused).toEqual({ messages: ['a'] })

    // Outside the window: undefined → caller fetches again.
    vi.advanceTimersByTime(TRANSCRIPT_COALESCE_MS + 1)
    expect(reuseTranscriptRead(key)).toBeUndefined()
  })

  it('coalesces per (profile, path), not across sessions', async () => {
    const keyA = transcriptKey(txn('A'))!
    const keyB = transcriptKey(txn('B'))!
    const promise = Promise.resolve({ messages: ['a'] })
    beginTranscriptRead(keyA, promise)
    await promise
    expect(reuseTranscriptRead(keyA)).toEqual({ messages: ['a'] })
    expect(reuseTranscriptRead(keyB)).toBeUndefined()
  })
})
