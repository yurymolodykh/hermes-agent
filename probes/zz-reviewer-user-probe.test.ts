/**
 * Reviewer probe #4 (t_f0a3636b): the USER-VISIBLE notification text (what readableError renders)
 * for a server's own JSON 5xx detail and for a 503 while the gateway is starting.
 */
import { writeFileSync, appendFileSync } from 'node:fs'

import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useComposerActions } from '@/app/chat/hooks/use-composer-actions'
import { $composerAttachments } from '@/store/composer'
import { $notifications, clearNotifications } from '@/store/notifications'
import { $connection, $sessions } from '@/store/session'
import { clearWebappSession, seedWebappSession } from '@/test/webapp-session'

import { installBrowserDesktopBridge } from './browser-desktop-bridge'

const OUT = process.env.REVIEWER_PROBE_OUT || '/tmp/reviewer-probe4.jsonl'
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

async function dropWith(status: number, body: string) {
  clearNotifications()
  Reflect.deleteProperty(window, 'hermesDesktop')
  seedWebappSession('test-token')
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status })))
  expect(installBrowserDesktopBridge()).toBe(true)
  $connection.set(await window.hermesDesktop!.getConnection('owner'))

  const { result } = renderHook(() =>
    useComposerActions({ activeSessionId: null, currentCwd: '/workspace', requestGateway: vi.fn() })
  )
  let attached = true

  await act(async () => {
    attached = await result.current.attachDroppedItems([{ file: file(), path: '' }])
  })

  return {
    attached,
    notices: $notifications.get()
      .map(n => `${String(n.kind)}: ${String(n.message)}`)
      // last notification only: earlier ones are history from previous cases
      .slice(-1)
  }
}

describe('REVIEWER PROBE 4 — user-visible drop notification', () => {
  it('records', async () => {
    writeFileSync(OUT, '')

    const cases: [string, number, string][] = [
      ['500-server-json-detail', 500, JSON.stringify({ detail: 'attachment store is full' })],
      ['503-gateway_not_ready', 503, JSON.stringify({ error: 'gateway_not_ready', state: 'plugins' })],
      ['502-proxy-html', 502, '<html><body><h1>502 Bad Gateway</h1></body></html>'],
      ['413-nginx', 413, '<html><head><title>413 Request Entity Too Large</title></head></html>'],
      ['503-identity_store', 503, JSON.stringify({ error: 'identity_store_unavailable', detail: 'users file unreadable' })]
    ]

    for (const [label, status, body] of cases) {
      appendFileSync(OUT, `${JSON.stringify({ case: label, ...(await dropWith(status, body)) })}\n`)
    }
  })
})
