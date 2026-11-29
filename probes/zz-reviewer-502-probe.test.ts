/**
 * Independent reviewer's probe (t_f0a3636b): what does the USER actually receive in each case?
 *
 * Calls the real bridge path the renderer uses (`window.hermesDesktop.stageFileForAttach`)
 * and the composer drop path (`useComposerActions().attachDroppedItems`), then records the exact
 * error message / notification text to a JSON file. No production code is modified; this file is
 * added to an isolated `git archive` copy of the revision under test.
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

const OUT = process.env.REVIEWER_PROBE_OUT || '/tmp/reviewer-probe.jsonl'
const file = () => new File(['payload'], 'notes.txt', { type: 'text/plain' })

function record(label: string, data: Record<string, unknown>): void {
  appendFileSync(OUT, `${JSON.stringify({ case: label, ...data })}\n`)
}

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

async function bridgeWith(status: number, body: string) {
  Reflect.deleteProperty(window, 'hermesDesktop')
  seedWebappSession('test-token')
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status })))
  const installed = installBrowserDesktopBridge()
  $connection.set(await window.hermesDesktop!.getConnection('owner'))

  return installed
}

async function bothPaths() {
  const stageError: unknown = await window.hermesDesktop!.stageFileForAttach!(file()).catch((e: unknown) => e)
  const stage = stageError instanceof Error
    ? { ctor: stageError.constructor.name, message: stageError.message }
    : { ctor: typeof stageError, message: String(stageError) }

  const { result } = renderHook(() =>
    useComposerActions({ activeSessionId: null, currentCwd: '/workspace', requestGateway: vi.fn() })
  )
  let attached = true

  await act(async () => {
    attached = await result.current.attachDroppedItems([{ file: file(), path: '' }])
  })

  return {
    attached,
    chips: $composerAttachments.get().length,
    notices: $notifications.get().map(n => ({ kind: n.kind, message: String(n.message) })),
    stage
  }
}

describe('REVIEWER PROBE — user-visible failure text', () => {
  it('writes the probe record', async () => {
    writeFileSync(OUT, '')

    // A: proxy 502 (nginx) — the D1 regression
    await bridgeWith(502, '<html><body><h1>502 Bad Gateway</h1></body></html>')
    record('A:502-proxy-html', await bothPaths())

    // B: gateway starting — 503 gateway_not_ready
    await bridgeWith(503, JSON.stringify({ error: 'gateway_not_ready', state: 'plugins' }))
    record('B:503-gateway_not_ready', await bothPaths())

    // C: 503 identity_store_unavailable (outage, not starting)
    await bridgeWith(503, JSON.stringify({ error: 'identity_store_unavailable', detail: 'users file unreadable' }))
    record('C:503-identity_store_unavailable', await bothPaths())

    // D: 500 with a proxy-ish body
    await bridgeWith(500, '<html><body>upstream exploded</body></html>')
    record('D:500-html', await bothPaths())

    // E: 413 nginx (pre-existing size path must be unchanged)
    await bridgeWith(413, '<html><head><title>413 Request Entity Too Large</title></head></html>')
    record('E:413-nginx', await bothPaths())

    expect(true).toBe(true)
  })
})
