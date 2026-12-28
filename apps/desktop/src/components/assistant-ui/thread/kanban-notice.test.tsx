import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { registry } from '@/contrib/registry'
import { toChatMessages } from '@/lib/chat-messages'
import { toRuntimeMessage } from '@/lib/chat-runtime'
import { TRANSCRIPT_DIRECTIVE_AREA, type TranscriptDirectiveContribution } from '@/lib/transcript-directives'
import type { SessionMessage } from '@/types/hermes'

import { stubThreadEnvironment, ThreadRuntime } from '../test-utils'

import { Thread } from '.'

stubThreadEnvironment()
afterEach(cleanup)

/** The passive final row a single kanban card delivers to the desktop chat
 *  (`gateway/wake.py::persist_kanban_passive_delivery`, display_kind=kanban_notice). */
function kanbanNotice(content: string): SessionMessage {
  return {
    role: 'user',
    content,
    display_kind: 'kanban_notice',
    display_metadata: { notification_category: 'result', message_uid: 'uid-test' },
    timestamp: 1
  } as SessionMessage
}

function renderNotice(content: string) {
  const messages = toChatMessages([kanbanNotice(content)]).map(toRuntimeMessage)

  return render(
    <ThreadRuntime messages={messages}>
      <Thread />
    </ThreadRuntime>
  )
}

describe('kanban_notice passive final row', () => {
  it('mounts the ::preview{file=…} artifact card instead of raw directive text', () => {
    const dispose = registry.register({
      id: 'test:preview',
      area: TRANSCRIPT_DIRECTIVE_AREA,
      source: 'plugin:test',
      data: {
        name: 'preview',
        render: ({ attrs }) => <div data-testid="preview-card">{attrs.file}</div>
      } satisfies TranscriptDirectiveContribution
    })

    try {
      const { container } = renderNotice(
        'Task t_x finished: result ready\n\n::preview{file="/home/hermes/workspaces/report.md"}\n\nCheck the result.'
      )

      expect(screen.getByTestId('preview-card').textContent).toBe('/home/hermes/workspaces/report.md')
      expect(container.textContent).not.toContain('::preview{')
    } finally {
      dispose()
    }
  })

  it('keeps a directive-free notice on the plain user-bubble path', () => {
    const { container } = renderNotice('Task t_x finished: plain status line.')

    expect(screen.getByText(/plain status line/)).toBeTruthy()
    expect(container.querySelector('[data-testid="preview-card"]')).toBeNull()
    expect(container.textContent).not.toContain('::preview')
  })

  it('leaves an ordinary user message with a ::preview directive as plain text', () => {
    const dispose = registry.register({
      id: 'test:preview',
      area: TRANSCRIPT_DIRECTIVE_AREA,
      source: 'plugin:test',
      data: {
        name: 'preview',
        render: ({ attrs }) => <div data-testid="preview-card">{attrs.file}</div>
      } satisfies TranscriptDirectiveContribution
    })

    try {
      const messages = toChatMessages([
        { role: 'user', content: 'look at ::preview{file="/tmp/x.png"} please', timestamp: 1 } as SessionMessage
      ]).map(toRuntimeMessage)

      render(
        <ThreadRuntime messages={messages}>
          <Thread />
        </ThreadRuntime>
      )

      expect(screen.queryByTestId('preview-card')).toBeNull()
    } finally {
      dispose()
    }
  })
})
