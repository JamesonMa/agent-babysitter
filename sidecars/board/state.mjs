// Read-only view of the babysitter's on-disk state.
// Never writes: the server owns these files.
import { readFileSync } from 'node:fs'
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

function sessionRows(sessionsObj, logsDir) {
  const rows = []
  for (const [id, s] of Object.entries(sessionsObj || {})) {
    if (!s || typeof s !== 'object') continue
    let lastMessage = typeof s.last_message === 'string' ? s.last_message : ''
    if (!lastMessage && logsDir) {
      lastMessage = logTailText(logsDir, id)
    }
    rows.push({
      id: s.id || id,
      name: s.name || '',
      provider: s.provider || '',
      status: s.status || 'unknown',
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
      error: s.error || null,
      pendingApprovalId: s.pending_approval_id || null,
    })
  }
  rows.sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)))
  return rows
}

function logTailText(logsDir, id) {
  try {
    const file = join(logsDir, `${id}.jsonl`)
    const text = readFileSync(file, 'utf-8')
    const lines = text.trim().split('\n')
    for (let i = lines.length - 1; i >= 0; i--) {
      try {
        const ev = JSON.parse(lines[i])
        if (ev && typeof ev.text === 'string' && ev.text) return ev.text.slice(0, 300)
      } catch {
        // skip unparseable line
      }
    }
  } catch {
    // no log yet
  }
  return ''
}

export function readLogLines(stateDir, sessionId, tail = 60) {
  const lines = []
  try {
    const text = readFileSync(join(stateDir, 'logs', `${sessionId}.jsonl`), 'utf-8')
    for (const raw of text.split('\n')) {
      if (!raw.trim()) continue
      try {
        const ev = JSON.parse(raw)
        if (!ev || typeof ev.text !== 'string' || !ev.text) continue
        lines.push({ ts: ev.ts || '', kind: ev.kind || 'event', text: ev.text })
      } catch {
        // skip unparseable line
      }
    }
  } catch {
    return []
  }
  if (tail <= 0) return []
  return lines.slice(-tail)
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
  rows.sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)))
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
    update: updateDoc && typeof updateDoc === 'object' ? updateDoc : null,
    version: readVersion(stateDir),
    activeSlots: counts.running || 0,
    maxConcurrent: Number(config.max_concurrent || 16),
    fetchedAt: Date.now(),
    error: null,
  }
}
