// Read-only view of the babysitter's on-disk state.
// Never writes: the server owns these files.
import { closeSync, fstatSync, openSync, readFileSync, readSync, statSync } from 'node:fs'
import { join } from 'node:path'

const TRANSIENT_FS_CODES = new Set(['EBUSY', 'EPERM', 'EACCES'])

function sleepSync(ms) {
  try {
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms)
  } catch {
    // SharedArrayBuffer unavailable: fall back to immediate retry
  }
}

function readJson(path, fallback) {
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      return JSON.parse(readFileSync(path, 'utf-8'))
    } catch (err) {
      if (err && TRANSIENT_FS_CODES.has(err.code) && attempt < 2) {
        sleepSync(15)
        continue
      }
      return fallback
    }
  }
  return fallback
}

function eventText(ev) {
  if (!ev || typeof ev !== 'object') return ''
  if (typeof ev.text === 'string' && ev.text) return ev.text
  const kind = ev.kind || 'event'
  if (kind === 'approval_paused') return `approval ${ev.approval_id || ''} paused: ${ev.reason || ''}`
  if (kind === 'approval_granted') return `approval ${ev.approval_id || ''} granted${ev.note ? ': ' + ev.note : ''}`
  if (kind === 'approval_denied') return `approval ${ev.approval_id || ''} denied${ev.note ? ': ' + ev.note : ''}`
  if (kind === 'approval_granted_no_resume') return `approval ${ev.approval_id || ''} granted (session already stopped)`
  if (kind === 'mode_change_paused') return `mode change paused: ${ev.old_mode || ''} -> ${ev.mode || ''}`
  if (kind === 'mode_changed') return `mode ${ev.from || ''} -> ${ev.to || ''}`
  if (kind === 'mode_change_denied') return `mode change denied${ev.note ? ': ' + ev.note : ''}`
  if (kind === 'model_switched') return `model ${ev.from || ''} -> ${ev.to || ''}`
  if (kind === 'routing') return ev.routing || ''
  return ''
}

function readTailText(path, maxBytes) {
  try {
    const fd = openSync(path, 'r')
    try {
      const size = fstatSync(fd).size
      const start = Math.max(0, size - maxBytes)
      const len = size - start
      const buf = Buffer.alloc(len)
      const read = len > 0 ? readSync(fd, buf, 0, len, start) : 0
      let text = buf.subarray(0, read).toString('utf-8')
      if (start > 0) {
        const nl = text.indexOf('\n')
        if (nl !== -1) text = text.slice(nl + 1)
      }
      return text
    } finally {
      closeSync(fd)
    }
  } catch {
    return ''
  }
}

function fallbackCategory(kind, tool, text) {
  const k = String(kind || '').toLowerCase()
  if (tool) return 'tool'
  if (k === 'prompt') return 'prompt'
  if (k === 'stderr') return 'stderr'
  if (k === 'error' || k === 'failed' || k.endsWith('.error')) return 'error'
  if (k === 'result' || k === 'final' || k.endsWith('.result')) return 'result'
  if (k === 'approval_paused' || k === 'approval_granted' || k === 'approval_denied'
    || k === 'approval_granted_no_resume' || k === 'mode_change_paused'
    || k === 'mode_changed' || k === 'mode_change_denied' || k === 'model_switched'
    || k === 'routing') return 'gate'
  if (k === 'assistant' || k === 'text' || k === 'message' || k === 'item.completed'
    || k === 'assistant.message' || k === 'agent_message') return text ? 'assistant' : 'system'
  if (k === 'system' || k === 'status' || k.endsWith('.started') || k.endsWith('.completed')) {
    return 'system'
  }
  return text ? 'assistant' : 'system'
}

function normalizeTool(tool) {
  if (!tool || typeof tool !== 'object') return null
  const name = String(tool.name || '').trim()
  const detail = String(tool.detail || '').trim()
  if (!name && !detail) return null
  const out = { name: name || 'tool', detail }
  if (tool.status && ['ok', 'error', 'running'].includes(String(tool.status))) {
    out.status = String(tool.status)
  }
  return out
}

function logPhase(logsDir, id) {
  const text = readTailText(join(logsDir, `${id}.jsonl`), 4096)
  if (!text) return ''
  const lines = text.trim().split('\n')
  for (let i = lines.length - 1; i >= 0; i--) {
    let ev
    try { ev = JSON.parse(lines[i]) } catch { continue }
    if (!ev || typeof ev !== 'object') continue
    const tool = normalizeTool(ev.tool)
    const kind = ev.category || fallbackCategory(ev.kind, tool, ev.text)
    if (kind === 'tool' && tool) return 'Using ' + tool.name
    if (kind === 'prompt') return 'Starting'
    if (kind === 'assistant') return 'Responding'
    if (kind === 'result') return 'Finishing'
    if (kind === 'gate') return ev.kind === 'approval_paused' ? 'Waiting for approval' : 'Updating mode'
    if (kind === 'error') return 'Error'
    if (ev.text) return ''
  }
  return ''
}

function usageRow(usage) {
  if (!usage || typeof usage !== 'object') return null
  const input = Math.max(0, Number(usage.input_tokens || 0) || 0)
  const output = Math.max(0, Number(usage.output_tokens || 0) || 0)
  const cacheRead = Math.max(0, Number(usage.cache_read_tokens || 0) || 0)
  const cacheWrite = Math.max(0, Number(usage.cache_write_tokens || 0) || 0)
  const cost = Math.max(0, Number(usage.cost_usd || 0) || 0)
  let total = input + output + cacheRead + cacheWrite
  if (!total) total = Math.max(0, Number(usage.total_tokens || 0) || 0)
  if (!total && !cost) return null
  return {
    inputTokens: input,
    outputTokens: output,
    cacheReadTokens: cacheRead,
    cacheWriteTokens: cacheWrite,
    totalTokens: total,
    costUsd: cost,
  }
}

function statusPhase(status) {
  if (status === 'queued') return 'Queued'
  if (status === 'running') return 'Working'
  if (status === 'waiting_approval') return 'Waiting for approval'
  if (status === 'live') return 'Waiting for message'
  if (status === 'completed') return 'Done'
  if (status === 'failed') return 'Failed'
  if (status === 'stopped') return 'Stopped'
  return ''
}

function sessionRows(sessionsObj, logsDir) {
  const rows = []
  for (const [id, s] of Object.entries(sessionsObj || {})) {
    if (!s || typeof s !== 'object') continue
    let lastMessage = typeof s.last_message === 'string' ? s.last_message : ''
    if (!lastMessage && logsDir) {
      lastMessage = logTailText(logsDir, id)
    }
    const status = s.status || 'unknown'
    const active = ['queued', 'running', 'waiting_approval', 'live'].includes(status)
    rows.push({
      id: s.id || id,
      name: s.name || '',
      provider: s.provider || '',
      status,
      mode: s.mode || null,
      model: s.model || '',
      tier: s.tier || '',
      backend: s.backend || '',
      director: s.director || '',
      cwd: s.cwd || '',
      updatedAt: s.updated_at || '',
      finishedAt: s.finished_at || '',
      turns: Number(s.turns || 0),
      exitCode: s.exit_code ?? null,
      lastMessage,
      phase: active && logsDir ? (logPhase(logsDir, s.id || id) || statusPhase(status)) : statusPhase(status),
      usage: usageRow(s.usage),
      error: s.error || null,
      pendingApprovalId: s.pending_approval_id || null,
    })
  }
  rows.sort((a, b) => (Date.parse(b.updatedAt) || 0) - (Date.parse(a.updatedAt) || 0))
  return rows
}

function logTailText(logsDir, id) {
  const text = readTailText(join(logsDir, `${id}.jsonl`), 16384)
  if (!text) return ''
  const lines = text.trim().split('\n')
  for (let i = lines.length - 1; i >= 0; i--) {
    try {
      const ev = JSON.parse(lines[i])
      const txt = eventText(ev)
      if (txt) return txt.slice(0, 300)
    } catch {
      // skip unparseable line
    }
  }
  return ''
}

export function readLogLines(stateDir, sessionId, tail = 60) {
  const lines = []
  const text = readTailText(join(stateDir, 'logs', `${sessionId}.jsonl`), 262144)
  if (!text) return []
  for (const raw of text.split('\n')) {
    if (!raw.trim()) continue
    try {
      const ev = JSON.parse(raw)
      if (!ev || typeof ev !== 'object') continue
      const kind = ev.kind || 'event'
      const tool = normalizeTool(ev.tool)
      const txt = eventText(ev)
      if (!txt && !tool) continue
      const out = {
        ts: ev.ts || '',
        kind,
        category: ev.category || fallbackCategory(kind, tool, txt),
        text: txt,
      }
      if (tool) out.tool = tool
      if (Number.isFinite(Number(ev.turn)) && Number(ev.turn) > 0) out.turn = Number(ev.turn)
      const usage = usageRow(ev.usage)
      if (usage) out.usage = usage
      lines.push(out)
    } catch {
      // skip unparseable line
    }
  }
  if (tail <= 0) return []
  return lines.slice(-tail)
}

function logSizes(stateDir, sessions) {
  const sizes = {}
  for (const row of sessions) {
    try {
      const st = statSync(join(stateDir, 'logs', `${row.id}.jsonl`))
      sizes[row.id] = `${st.size}:${Math.trunc(st.mtimeMs)}`
    } catch {
      // no log file yet
    }
  }
  return sizes
}

function approvalRows(approvalsObj) {
  const rows = []
  for (const [id, a] of Object.entries(approvalsObj || {})) {
    if (!a || typeof a !== 'object') continue
    const payload = a.payload || {}
    rows.push({
      approvalId: a.approval_id || id,
      sessionId: a.session_id || '',
      status: a.status || 'unknown',
      reason: a.reason || '',
      prompt: typeof payload.prompt === 'string' ? payload.prompt : '',
      provider: payload.provider || '',
      cwd: payload.cwd || '',
      createdAt: a.created_at || '',
      decidedAt: a.decided_at || '',
      note: a.note || '',
      autoDenied: Boolean(a.auto_denied),
    })
  }
  rows.sort((a, b) => (Date.parse(b.createdAt) || 0) - (Date.parse(a.createdAt) || 0))
  return rows
}

function readVersion(stateDir) {
  for (const candidate of [join(stateDir, '..', 'VERSION'), join(stateDir, 'VERSION')]) {
    try {
      const text = readFileSync(candidate, 'utf-8').trim()
      if (text) return text.split('\n')[0].trim()
    } catch {
      // try next candidate
    }
  }
  return ''
}

// Swarms: named groups of workers with a shared board and direct messages.
// The daemon owns every write; the board only reads the file.
function swarmRows(swarmsObj) {
  const rows = []
  for (const [id, s] of Object.entries(swarmsObj || {})) {
    if (!s || typeof s !== 'object') continue
    const members = []
    for (const [name, mem] of Object.entries(s.members || {})) {
      if (!mem || typeof mem !== 'object') continue
      members.push({
        name: name,
        role: mem.role || '',
        provider: mem.provider || '',
        model: mem.model || '',
        tier: mem.tier || '',
        status: mem.status || 'live',
        resumable: mem.resumable !== false,
        sessionId: mem.session_id || '',
      })
    }
    members.sort((a, b) => a.name.localeCompare(b.name))
    const board = Array.isArray(s.board) ? s.board : []
    const dms = Array.isArray(s.dms) ? s.dms : []
    rows.push({
      swarmId: s.id || id,
      name: s.name || id,
      director: s.director || '',
      createdAt: s.created_at || '',
      closed: Boolean(s.closed),
      closeReason: s.close_reason || '',
      members,
      board: board.map(p => ({
        id: p.id || '',
        author: p.author || '',
        at: p.at || '',
        kind: p.kind || 'post',
        text: p.text || '',
      })),
      dms: dms.map(d => ({
        id: d.id || '',
        from: d.from || '',
        to: d.to || '',
        at: d.at || '',
        text: d.text || '',
        read: Boolean(d.read),
        held: Boolean(d.held),
        refused: Boolean(d.refused),
      })),
      turnsUsed: Number(s.turns_used || 0),
      turnBudget: Number(s.turn_budget || 0),
    })
  }
  rows.sort((a, b) => (Date.parse(b.createdAt) || 0) - (Date.parse(a.createdAt) || 0))
  return rows
}

export async function readState(stateDir) {
  const sessions = sessionRows(
    readJson(join(stateDir, 'sessions.json'), {}),
    join(stateDir, 'logs'),
  )
  const approvals = approvalRows(readJson(join(stateDir, 'approvals.json'), {}))
  const config = readJson(join(stateDir, 'config.json'), {})
  const providersDoc = readJson(join(stateDir, 'providers.json'), {})
  const providers = Array.isArray(providersDoc && providersDoc.providers) ? providersDoc.providers : []
  const updateDoc = readJson(join(stateDir, 'update_status.json'), null)
  const swarmsDoc = readJson(join(stateDir, 'swarms.json'), {})
  const swarms = swarmRows(swarmsDoc && swarmsDoc.swarms)

  // Reconcile sessions if approvals.json was flushed slightly ahead of sessions.json.
  const approvalById = new Map(approvals.map(a => [a.approvalId, a]))
  for (const row of sessions) {
    if (row.status === 'waiting_approval' && row.pendingApprovalId) {
      const apr = approvalById.get(row.pendingApprovalId)
      if (apr && apr.status !== 'pending') {
        row.pendingApprovalId = null
        if (apr.status === 'approved') {
          row.status = 'queued'
          row.error = null
        } else {
          row.status = 'stopped'
        }
      }
    }
  }

  const counts = {}
  for (const row of sessions) {
    counts[row.status] = (counts[row.status] || 0) + 1
  }

  return {
    sessions,
    approvals,
    counts,
    providers,
    swarms,
    update: updateDoc && typeof updateDoc === 'object' ? updateDoc : null,
    version: readVersion(stateDir),
    logSizes: logSizes(stateDir, sessions),
    activeSlots: counts.running || 0,
    maxConcurrent: Number.isFinite(Number(config.max_concurrent)) && Number(config.max_concurrent) > 0
      ? Number(config.max_concurrent) : 16,
    fetchedAt: Date.now(),
    error: null,
  }
}
