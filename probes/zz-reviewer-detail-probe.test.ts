/**
 * Reviewer probe #2 (t_f0a3636b): is a server's own JSON 5xx detail still delivered to the user
 * after the D1 fix? Records the exact text for each case.
 */
import { writeFileSync, appendFileSync } from 'node:fs'

import { cleanup } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { $composerAttachments } from '@/store/composer'
import { $notifications, clearNotifications } from '@/store/notifications'
import { $connection, $sessions } from '@/store/session'
import { clearWebappSession, seedWebappSession } from '@/test/webapp-session'

import { installBrowserDesktopBridge } from './browser-desktop-bridge'

const OUT = process.env.REVIEWER_PROBE_OUT || '/tmp/reviewer-probe2.jsonl'
const file = () => new File(['payload'], 'notes.txt', { type: 'text/plain' })

afterEach(() => {
  cleanup()
  clearNotifications()
  $composerAttachments.set([])
  $sessions.set([])
  $connection.set(null)
  Reflect.deleteProperty(window, 'hermesDesktop')
  clearWebappSession()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function stageWith(status: number, body: string) {
  Reflect.deleteProperty(window, 'hermesDesktop')
  seedWebappSession('test-token')
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status })))
  expect(installBrowserDesktopBridge()).toBe(true)
  $connection.set(await window.hermesDesktop!.getConnection('owner'))

  const error: unknown = await window.hermesDesktop!.stageFileForAttach!(file()).catch((e: unknown) => e)

  return error instanceof Error
    ? { ctor: error.constructor.name, message: error.message }
    : { ctor: typeof error, message: String(error) }
}

describe('REVIEWER PROBE 2 — server JSON detail on 5xx', () => {
  it('records', async () => {
    writeFileSync(OUT, '')

    const cases: [string, number, string][] = [
      ['500-json-detail', 500, JSON.stringify({ detail: 'attachment store is full' })],
      ['503-identity-store', 503, JSON.stringify({ error: 'identity_store_unavailable', detail: 'users file unreadable' })],
      ['502-json-detail', 502, JSON.stringify({ detail: 'upstream connect error' })],
      ['502-text-plain', 502, 'Bad Gateway']
    ]

    for (const [label, status, body] of cases) {
      appendFileSync(OUT, `${JSON.stringify({ case: label, ...(await stageWith(status, body)) })}\n`)
    }
  })
})
