import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { PanelApproval, PanelSession, PanelState } from '../types'

const PANE = 'babysitter-panel'
const COMMAND = 'babysitter-panel'
const SERVER_KEY = 'agent-babysitter'
const SERVER_FALLBACK = 'plugin:agent-babysitter:agent-babysitter'
const POLL_MS = 2000

const EMPTY: PanelState = {
  sessions: [],
  approvals: [],
  counts: {},
  activeSlots: 0,
  maxConcurrent: 16,
  connected: false,
  error: null,
  fetchedAt: 0,
}

// The panel's own value: a snapshot of the babysitter's sessions, refreshed
// by the poll below and redrawn when it changes.
const panel = atom({ plugin: 'agent-babysitter', key: 'panel' } as const, EMPTY, {
  shape: 'panel-1',
})

const GLYPH: Record<string, string> = {
  running: '●',
  queued: '○',
  waiting_approval: '◐',
  live: '◉',
  completed: '✓',
  failed: '✗',
  stopped: '■',
}

function age(iso: string | null | undefined): string {
  if (!iso) return ''
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return ''
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m`
  const hours = Math.floor(minutes / 60)
  return `${hours}h${String(minutes % 60).padStart(2, '0')}`
}

function shortId(id: string): string {
  return id.length > 8 ? id.slice(-8) : id
}

function countsLine(state: PanelState): string {
  const parts: string[] = []
  const running = state.counts.running ?? 0
  const queued = state.counts.queued ?? 0
  const waiting = state.counts.waiting_approval ?? 0
  const live = state.counts.live ?? 0
  const done = state.counts.completed ?? 0
  const failed = state.counts.failed ?? 0
  if (running) parts.push(`${running} running`)
  if (queued) parts.push(`${queued} queued`)
  if (waiting) parts.push(`${waiting} waiting approval`)
  if (live) parts.push(`${live} live`)
  if (done) parts.push(`${done} done`)
  if (failed) parts.push(`${failed} failed`)
  return parts.length ? parts.join(' · ') : 'no sessions'
}

function activeSessions(sessions: PanelSession[]): PanelSession[] {
  const order: Record<string, number> = {
    waiting_approval: 0,
    running: 1,
    queued: 2,
    live: 3,
    failed: 4,
    completed: 5,
    stopped: 6,
  }
  return [...sessions].sort(
    (a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9),
  )
}

// The server the babysitter's tools live on; the panel talks to the same
// server the model does.
let server: string | null = null

const callTool = async (
  $: EngineInterface,
  tool: string,
  args: Record<string, unknown>,
): Promise<Record<string, any>> => {
  const target = server ?? SERVER_FALLBACK
  const result = await $.mcp.call(target, tool, args)
  const text = result.content.find(block => block.type === 'text')?.text ?? '{}'
  if (result.isError) {
    throw new Error(text || `babysitter ${tool} failed`)
  }
  return JSON.parse(text) as Record<string, any>
}

const poll = async ($: EngineInterface): Promise<void> => {
  try {
    const [status, approvals] = await Promise.all([
      callTool($, 'babysitter_status', { limit: 100 }),
      callTool($, 'babysitter_approvals', { status: 'pending' }),
    ])
    await update($, panel, previous => ({
      ...previous,
      sessions: (status.sessions ?? []) as PanelSession[],
      approvals: (approvals.approvals ?? []) as PanelApproval[],
      counts: (status.counts ?? {}) as Record<string, number>,
      activeSlots: status.active_slots ?? 0,
      maxConcurrent: status.max_concurrent ?? 16,
      connected: true,
      error: null,
      actionError: previous.actionError ?? null,
      fetchedAt: Date.now(),
    }))
  } catch (err) {
    await update($, panel, previous => ({
      ...previous,
      connected: false,
      error: err instanceof Error ? err.message : String(err),
    }))
  }
}

const decide = async (
  $: EngineInterface,
  approvalId: string,
  decision: 'approve' | 'deny',
): Promise<void> => {
  try {
    await callTool($, 'babysitter_decide', {
      approval_id: approvalId,
      decision,
    })
  } catch (err) {
    await update($, panel, previous => ({
      ...previous,
      actionError: err instanceof Error ? err.message : String(err),
    }))
    return
  }
  await update($, panel, previous => ({ ...previous, actionError: null }))
  await poll($)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    try {
      await $.command.register({
        name: COMMAND,
        description: 'Show the background agent sessions and any pending approvals',
      })
    } catch {
      // A refused command name must not abort hook setup.
    }

    try {
      const connected = await $.mcp.connect(SERVER_KEY)
      server = connected.isConnected ? connected.server : SERVER_FALLBACK
    } catch {
      server = SERVER_FALLBACK
    }

    void poll($)
    $.clock.every(POLL_MS, () => {
      void poll($)
    })

    return next(e)
  })

  on('command.run', { command: COMMAND }, async $ => {
    const opened = await $.ui.open({ id: PANE, title: 'Background agents', focus: true })
    if (opened && opened.isPlaced === false) {
      return { text: `Could not open Background agents panel: ${opened.reason ?? 'unavailable'}` }
    }
    return { text: 'Background agents panel opened.' }
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) {
      return next(e)
    }

    const state = await read($, panel)
    const busy = state.sessions.some(
      s => s.status === 'running' || s.status === 'queued' || s.status === 'waiting_approval'
        || s.status === 'live',
    )
    if (!busy && state.approvals.length === 0) {
      return next(e)
    }

    const { Box, Text, Button } = $.ui.resolve(e)

    return (
      <Box flexDirection="row">
        <Text dimColor>babysitter: {countsLine(state)}</Text>
        <Button
          key="open-panel"
          label="open"
          hotkey="1"
          plain
          onPress={async () => {
            await $.ui.open({ id: PANE, title: 'Background agents', focus: true })
          }}
        />
      </Box>
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const state = await read($, panel)

    if (!state.connected && state.error) {
      return (
        <Box flexDirection="column">
          <Text>babysitter is not reachable.</Text>
          <Text dimColor>{state.error}</Text>
        </Box>
      )
    }

    if (e.props.placement === 'widget') {
      return (
        <Box flexDirection="column">
          <Text dimColor>{countsLine(state)}</Text>
          {state.approvals.length > 0 && <Text>{state.approvals.length} need approval</Text>}
        </Box>
      )
    }

    const room = Math.max(1, (e.viewport?.rows ?? 24) - 3)
    const live = activeSessions(state.sessions)
    const pending = state.approvals

    return (
      <Box flexDirection="column">
        <Text dimColor>
          {countsLine(state)} · slots {state.activeSlots}/{state.maxConcurrent}
        </Text>
        {state.actionError ? <Text>{state.actionError}</Text> : null}

        {live.length === 0 && pending.length === 0 && (
          <Text dimColor>No background sessions yet.</Text>
        )}

        {live.slice(0, room).map(session => (
          <Box key={session.id} flexDirection="column">
            <Box flexDirection="row">
              <Text>{GLYPH[session.status] ?? '·'}</Text>
              <Text>{shortId(session.id)}</Text>
              <Text dimColor>
                {session.provider}
                {session.model ? `/${session.model}` : ''}
                {session.backend && session.backend !== session.provider ? ` (${session.backend})` : ''}
                {session.tier ? ` · ${session.tier}` : ''}
              </Text>
              <Text dimColor>{age(session.updated_at)}</Text>
              {session.error ? <Text dimColor>{session.error.slice(0, 80)}</Text> : null}
            </Box>
            {session.last_message ? (
              <Text dimColor>  {session.last_message.slice(0, 120)}</Text>
            ) : null}
          </Box>
        ))}

        {pending.map((approval, index) => (
          <Box key={approval.approval_id} flexDirection="column">
            <Text>approval needed: {approval.reason}</Text>
            <Text dimColor>  {approval.prompt.slice(0, 200)}</Text>
            <Box flexDirection="row">
              <Button
                key={`approve-${approval.approval_id}`}
                label="approve"
                variant="primary"
                hotkey={index < 9 ? String(index + 1) : undefined}
                onPress={async () => {
                  await decide($, approval.approval_id, 'approve')
                }}
              />
              <Button
                key={`deny-${approval.approval_id}`}
                label="deny"
                hotkey={index === 0 ? 'd' : undefined}
                onPress={async () => {
                  await decide($, approval.approval_id, 'deny')
                }}
              />
            </Box>
          </Box>
        ))}
      </Box>
    )
  })
}
