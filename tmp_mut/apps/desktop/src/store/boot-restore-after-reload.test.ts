import { afterEach, expect, it, vi } from 'vitest'

import type * as ComposerStore from './composer'
import type * as SessionStore from './session'

/**
 * A reload must land the person back where they were — the chat they had open AND the message they
 * had typed into it — with no manual step.
 *
 * Both carriers already exist, but nothing asserted that they survive a reload *together*, which is
 * exactly what the boot overlay has to hand back: `boot.ready` restores the remembered session
 * (use-desktop-integrations) and the composer reads the stashed draft when it swaps onto that
 * session. A cold boot in between must not lose either.
 *
 * A second module instance is a reload: `vi.resetModules()` drops the in-memory maps, so anything
 * that comes back came from localStorage.
 */

async function reloadComposer(): Promise<typeof ComposerStore> {
  vi.resetModules()

  return import('./composer')
}

async function reloadSession(): Promise<typeof SessionStore> {
  vi.resetModules()

  return import('./session')
}

afterEach(() => {
  window.localStorage.clear()
})

it('a reload restores the open session id and the unsent message typed into it', async () => {
  window.localStorage.clear()
  const before = await reloadComposer()
  const beforeSession = await reloadSession()
  const sessionId = 'stored-session-7f3a'

  beforeSession.setRememberedSessionId(sessionId, 'default')
  before.stashSessionDraft(sessionId, 'half-typed message', [])

  // --- reload: nothing survives except localStorage ---
  const afterComposer = await reloadComposer()
  const afterSession = await reloadSession()

  expect(afterSession.getRememberedSessionId('default')).toBe(sessionId)
  expect(afterComposer.takeSessionDraft(sessionId).text).toBe('half-typed message')
})

it('a reload keeps the draft of a chat the person has not typed into yet', async () => {
  window.localStorage.clear()
  const before = await reloadComposer()
  // The fresh-chat lifecycle rotates its own key and persists it, so the very
  // first message of a brand-new chat must survive a reload just as a saved
  // session's draft does.
  before.rotateFreshDraftKey()
  before.stashSessionDraft(null, 'first message, never sent', [])

  const after = await reloadComposer()

  expect(after.takeSessionDraft(null).text).toBe('first message, never sent')
})

it('restoring is idempotent: a second reload still holds both', async () => {
  window.localStorage.clear()
  const first = await reloadComposer()
  first.stashSessionDraft('kept-session', 'kept draft', [])

  const second = await reloadComposer()
  const third = await reloadComposer()

  expect(second.takeSessionDraft('kept-session').text).toBe('kept draft')
  expect(third.takeSessionDraft('kept-session').text).toBe('kept draft')
})
