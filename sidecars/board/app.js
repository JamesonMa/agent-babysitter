// Background agents board: live state + approve / deny / stop / send / set-mode.
const REFRESH_MS = 2000

const GLYPH = {
  running: '●', queued: '○', waiting_approval: '◐', live: '◉',
  completed: '✓', failed: '✗', stopped: '■',
}
const CHIP = {
  running: 'running', queued: 'queued', waiting_approval: 'needs approval',
  live: 'idle, ready', completed: 'done', failed: 'failed', stopped: 'stopped',
}

// One vocabulary across the CLIs; per-provider flags come from the daemon's
// providers.json catalog (single source of truth in server/providers.py).
const MODES = ['default', 'plan', 'manual', 'edits', 'auto']

const FALLBACK_CATALOG = [
  {
    name: 'claude', display_name: 'Claude Code', modes: ['default', 'plan', 'manual', 'edits', 'auto'],
    default_mode: 'edits', install_hint: 'npm install -g @anthropic-ai/claude-code',
    mode_flags: {
      default: [], plan: ['--permission-mode', 'plan'], manual: ['--permission-mode', 'default'],
      edits: ['--permission-mode', 'acceptEdits'], auto: ['--permission-mode', 'auto'],
    },
    models: { backend: 'anthropic', tiers: { cheap: 'claude-haiku-5-5', standard: 'claude-sonnet-5-6', frontier: null }, known: ['claude-fable-5-2', 'claude-opus-5-6', 'claude-sonnet-5-6', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5', 'claude-opus-5', 'claude-sonnet-5'], frontier: { owner: 'director', delegate_model: 'claude-fable-5-2' } },
  },
  {
    name: 'codex', display_name: 'OpenAI Codex', modes: ['default', 'plan', 'manual', 'edits', 'auto'],
    default_mode: 'auto', install_hint: 'npm install -g @openai/codex',
    mode_flags: {
      default: [], plan: ['-s', 'read-only'],
      manual: ['-s', 'workspace-write', '-c', 'approval_policy="on-request"'],
      edits: ['-s', 'workspace-write', '-c', 'approval_policy="never"'],
      auto: ['--approve-for-me'],
    },
    models: { backend: 'openai', tiers: { cheap: 'gpt-6-luna', standard: 'gpt-6.2-sol', frontier: null }, known: ['gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-luna', 'gpt-6-astra'], frontier: { owner: 'director', delegate_model: 'gpt-6.3-astra' } },
  },
  {
    name: 'opencode', display_name: 'OpenCode', modes: ['default', 'plan', 'auto'],
    default_mode: 'auto', install_hint: 'npm install -g @opencode/cli',
    mode_flags: { default: [], plan: ['--agent', 'plan'], auto: ['--agent', 'build', '--auto'] },
    models: { backend: 'unknown', configured: true, tiers: { cheap: null, standard: null, frontier: null }, known: [] },
  },
  {
    name: 'mock', display_name: 'Mock (tests)', modes: ['default', 'plan', 'manual', 'edits', 'auto'],
    default_mode: 'default', install_hint: '', mode_flags: { default: [], plan: [], manual: [], edits: [], auto: [] },
  },
]

const state = {
  tab: 'active',
  query: '',
  providerFilter: 'all',
  selectedId: null,
  expanded: new Set(),
  inFlightApprovals: new Map(), // approvalId -> 'approve' | 'deny'
  prompting: null,              // session id whose prompt box is open
  sendingPrompt: false,
  confirmStopAll: false,
  updating: false,
  dismissedUpdate: '',
  draft: '',                    // prompt text, kept if send fails
  sessions: [],
  approvals: [],
  providers: [],
  swarms: [],
  selectedSwarm: null,
  swarmDraft: '',
  swarmDraftSwarm: null,
  swarmDmTarget: '',
  swarmFocusComposer: false,
  // The composer is created once and reused, so a poll cannot steal the
  // caret from somebody who is typing.
  swarmInput: null,
  swarmSendBtn: null,
  swarmCancelBtn: null,
  swarmLabel: null,
  version: '',
  update: null,
  counts: {},
  activeSlots: 0,
  maxConcurrent: 16,
  connected: false,
  error: null,
  actionError: null,
  logErrors: new Map(),
  logs: new Map(),              // session id -> [{ts, kind, text}]
}

let fetchSeq = 0
let stopAllTimer = null

const $ = sel => document.querySelector(sel)

function setText(node, text) {
  const str = String(text)
  if (node.textContent !== str) node.textContent = str
}

function el(tag, cls, text) {
  const node = document.createElement(tag)
  if (cls) node.className = cls
  if (text !== undefined) node.textContent = text
  return node
}

function button(label, cls, onClick) {
  const b = el('button', 'btn ' + (cls || ''), label)
  b.type = 'button'
  b.onclick = onClick
  return b
}

// --- catalog helpers -----------------------------------------------------

function catalog() {
  return Array.isArray(state.providers) && state.providers.length ? state.providers : FALLBACK_CATALOG
}

function specFor(provider) {
  return catalog().find(p => p.name === provider) || null
}

// --- theme sync ----------------------------------------------------------
// Explicit preference (if the user picked one) > system preference. The CSS
// carries complete light and dark palettes; we never sample host page colors.

const THEME_KEY = 'babysitter-theme'

function readStoredTheme() {
  try {
    const val = localStorage.getItem(THEME_KEY)
    return val === 'light' || val === 'dark' ? val : ''
  } catch {
    return ''
  }
}

function writeStoredTheme(val) {
  try {
    if (val === 'light' || val === 'dark') localStorage.setItem(THEME_KEY, val)
    else localStorage.removeItem(THEME_KEY)
  } catch {
    // storage blocked: theme just won't persist
  }
}

function systemTheme() {
  if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) return 'dark'
  return 'light'
}

function applyTheme(pref) {
  const root = document.documentElement
  const theme = pref === 'light' || pref === 'dark' ? pref : systemTheme()
  root.dataset.theme = theme
  const btn = document.getElementById('btn-theme')
  if (btn) {
    const tip = theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'
    if (btn.title !== tip) btn.title = tip
  }
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'
  writeStoredTheme(next)
  applyTheme(next)
}

// --- density preference --------------------------------------------------

const DENSITY_KEY = 'babysitter-density'

function readStoredDensity() {
  try {
    return localStorage.getItem(DENSITY_KEY) === 'compact' ? 'compact' : 'comfortable'
  } catch {
    return 'comfortable'
  }
}

function writeStoredDensity(val) {
  try {
    localStorage.setItem(DENSITY_KEY, val === 'compact' ? 'compact' : 'comfortable')
  } catch {
    // storage blocked: density just won't persist
  }
}

function applyDensity(val) {
  const mode = val === 'compact' ? 'compact' : 'comfortable'
  document.documentElement.dataset.density = mode
  const btn = document.getElementById('btn-density')
  if (btn) {
    const tip = mode === 'compact' ? 'Switch to comfortable density' : 'Switch to compact density'
    if (btn.title !== tip) btn.title = tip
    if (btn.getAttribute('aria-label') !== tip) btn.setAttribute('aria-label', tip)
  }
}

function toggleDensity() {
  const next = document.documentElement.dataset.density === 'compact' ? 'comfortable' : 'compact'
  writeStoredDensity(next)
  applyDensity(next)
}

applyTheme(readStoredTheme())
applyDensity(readStoredDensity())
window.addEventListener('DOMContentLoaded', () => {
  applyTheme(readStoredTheme())
  applyDensity(readStoredDensity())
})
window.addEventListener('message', ev => {
  if (ev.source && window.parent && ev.source !== window.parent) return
  if (!ev.data || ev.data.type !== 'theme-change') return
  if (ev.data.theme === 'light' || ev.data.theme === 'dark') {
    writeStoredTheme(ev.data.theme)
    applyTheme(ev.data.theme)
    return
  }
  const vars = (ev.data.payload && ev.data.payload.cssVariables) || ev.data.cssVariables
  if (!readStoredTheme() && vars && typeof vars['--background'] === 'string') {
    const hex = String(vars['--background']).trim().match(/^#([0-9a-f]{6})$/i)
    if (hex) {
      const n = parseInt(hex[1], 16)
      const r = (n >> 16) & 255
      const g = (n >> 8) & 255
      const b = n & 255
      const lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
      applyTheme(lum < 0.5 ? 'dark' : 'light')
    }
  }
})
if (window.matchMedia) {
  const mq = window.matchMedia('(prefers-color-scheme: dark)')
  if (mq.addEventListener) {
    mq.addEventListener('change', () => {
      if (!readStoredTheme()) applyTheme('')
    })
  }
}

// --- network -------------------------------------------------------------

function apiFetch(path, init) {
  if (window.sidecar && window.sidecar.fetch) return window.sidecar.fetch(path, init)
  return fetch(path, init)
}

async function getJson(path) {
  const sep = path.includes('?') ? '&' : '?'
  const res = await apiFetch(path + sep + '_t=' + Date.now(), { cache: 'no-store' })
  if (!res.ok) throw new Error('HTTP ' + res.status)
  return res.json()
}

async function postAction(body) {
  const res = await apiFetch('/api/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.error || 'HTTP ' + res.status)
  return data
}

// --- helpers -------------------------------------------------------------

function isActive(s) {
  // `live` is a swarm member waiting for a message: it is not finished, so it
  // belongs with the active agents rather than with Recent.
  return s.status === 'running' || s.status === 'queued' || s.status === 'waiting_approval'
    || s.status === 'live'
}

function label(s) {
  return s.name || s.id.slice(-8)
}

function modeOf(s) {
  const spec = specFor(s.provider)
  return s.mode || (spec && spec.default_mode) || null
}

function modesFor(s) {
  const spec = specFor(s.provider)
  if (!spec) return null
  const supported = Array.isArray(spec.modes) ? spec.modes : []
  const ordered = MODES.filter(mode => supported.includes(mode))
  for (const mode of supported) {
    if (!ordered.includes(mode)) ordered.push(mode)
  }
  return ordered
}

function flagFor(s) {
  const spec = specFor(s.provider)
  if (!spec) return s.provider + ' sessions ignore modes'
  const mode = modeOf(s)
  const flags = (spec.mode_flags || {})[mode]
  if (!mode || flags === undefined) {
    return s.provider + " has no '" + (mode || 'default') + "' mode"
  }
  if (!flags || flags.length === 0) return s.provider + ' default (no flags)'
  return s.provider + ' ' + flags.join(' ')
}

function ageText(iso) {
  if (!iso) return ''
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return ''
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000))
  if (seconds < 60) return seconds + 's'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return minutes + 'm'
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return hours + 'h' + String(minutes % 60).padStart(2, '0')
  return Math.floor(hours / 24) + 'd'
}

function shortTime(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toTimeString().slice(0, 8)
}

function approvalFor(s) {
  return state.approvals.find(a => a.status === 'pending' && a.sessionId === s.id)
}

function reconcileSessions(sessions, approvals) {
  const byId = new Map((approvals || []).map(a => [a.approvalId, a]))
  return (sessions || []).map(s => {
    if (s.status === 'waiting_approval' && s.pendingApprovalId) {
      const apr = byId.get(s.pendingApprovalId)
      if (apr && apr.status !== 'pending') {
        return {
          ...s,
          pendingApprovalId: null,
          status: apr.status === 'approved' ? 'queued' : 'stopped',
          error: apr.status === 'approved' ? null : s.error,
        }
      }
    }
    return s
  })
}

function inTab(s) {
  if (state.tab === 'approvals') return Boolean(approvalFor(s)) || s.status === 'waiting_approval'
  if (state.tab === 'recent') return !isActive(s)
  return isActive(s)
}

function matches(s) {
  if (state.providerFilter !== 'all' && s.provider !== state.providerFilter) return false
  if (!state.query) return true
  const hay = [s.name, s.id, s.provider, s.director, s.model, s.backend, s.tier, s.status, s.lastMessage, s.error]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
  return hay.includes(state.query.toLowerCase())
}

function toast(text, tone = '') {
  const t = el('div', 'toast' + (tone ? ' ' + tone : ''), text)
  $('#toasts').append(t)
  setTimeout(() => t.remove(), 2800)
}

async function copyText(text, successMsg) {
  try {
    await navigator.clipboard.writeText(text)
    toast(successMsg || 'Copied to clipboard', 'good')
  } catch {
    toast('Clipboard unavailable', 'bad')
  }
}

// --- actions -------------------------------------------------------------

async function act(payload, successText) {
  try {
    const res = await postAction(payload)
    if (!res || res.ok === false || res.error) {
      throw new Error((res && res.error) || 'the action failed')
    }
    const summary = res.data && res.data.summary
    toast(summary || successText, 'good')
    state.error = null
    state.actionError = null
    return res.data || {}
  } catch (err) {
    if (/already '(approved|denied)'/i.test(err.message || '')) {
      toast('Already decided — refreshing', 'good')
      state.actionError = null
      await refresh()
      return null
    }
    state.actionError = 'Action failed: ' + err.message
    toast('Failed: ' + err.message, 'bad')
    render()
    return null
  }
}

async function stopSession(s) {
  const data = await act({ action: 'stop', session_id: s.id }, 'Stopped ' + label(s))
  if (data) await refresh()
}

async function stopAllSessions() {
  if (!state.confirmStopAll) {
    state.confirmStopAll = true
    render()
    clearTimeout(stopAllTimer)
    stopAllTimer = setTimeout(() => {
      state.confirmStopAll = false
      render()
    }, 3000)
    return
  }
  clearTimeout(stopAllTimer)
  state.confirmStopAll = false
  const data = await act({ action: 'stop', all: true }, 'Stopped all active sessions')
  if (data) await refresh()
}

async function sendPrompt(s, text) {
  text = (text || '').trim()
  if (!text || state.sendingPrompt) return
  state.sendingPrompt = true
  render()
  const data = await act({ action: 'send', session_id: s.id, prompt: text }, 'Prompt sent to ' + label(s))
  state.sendingPrompt = false
  if (data) {
    state.prompting = null
    state.draft = ''
    await refresh()
    setTimeout(refresh, 450)
  } else {
    render()
  }
}

async function decide(s, approval, decision) {
  if (state.inFlightApprovals.has(approval.approvalId)) return
  state.inFlightApprovals.set(approval.approvalId, decision)
  render()

  try {
    const data = await act(
      { action: 'decide', approval_id: approval.approvalId, decision },
      (decision === 'approve' ? 'Approved ' : 'Denied ') + label(s),
    )
    if (data) {
      // Optimistically apply so the UI responds immediately without waiting for the next poll.
      const nextStatus = decision === 'approve' ? 'approved' : 'denied'
      state.approvals = state.approvals.map(a =>
        a.approvalId === approval.approvalId
          ? { ...a, status: nextStatus, decidedAt: new Date().toISOString() }
          : a,
      )
      const returnedSession = data.session
      state.sessions = state.sessions.map(item => {
        if (item.id !== s.id) return item
        if (returnedSession) {
          return {
            ...item,
            status: returnedSession.status || item.status,
            pendingApprovalId: returnedSession.pending_approval_id ?? null,
            error: returnedSession.error ?? null,
            updatedAt: returnedSession.updated_at || new Date().toISOString(),
          }
        }
        return {
          ...item,
          status: decision === 'approve' ? 'queued' : 'stopped',
          pendingApprovalId: null,
          error: decision === 'approve' ? null : item.error,
        }
      })
      render()
      await refresh()
      setTimeout(refresh, 450)
    }
  } finally {
    state.inFlightApprovals.delete(approval.approvalId)
    render()
  }
}

async function setMode(s, mode) {
  if (!mode || mode === modeOf(s)) {
    render()
    return
  }
  const data = await act({ action: 'set_mode', session_id: s.id, mode }, label(s) + ' → ' + mode)
  if (data) {
    await refresh()
  } else {
    const sel = document.querySelector('.mode[data-id="' + s.id + '"]')
    const actual = modeOf(s) || ''
    if (sel) {
      sel.value = actual
      sel.dataset.mode = actual
    }
    render()
  }
}

async function installUpdate() {
  if (state.updating) return
  state.updating = true
  render()
  const channel = (state.update && state.update.channel) || 'stable'
  const data = await act({ action: 'update_apply', channel }, 'Update installed')
  state.updating = false
  if (data) {
    state.update = null
  }
  render()
}

// --- rendering -----------------------------------------------------------

function lineEl(line) {
  let cls = 'line'
  let tag = (line.kind || 'event').toUpperCase()
  if (line.kind === 'prompt') {
    cls += ' you'
    tag = 'PROMPT'
  } else if (line.kind === 'stderr' || line.kind === 'error') {
    cls += ' bad'
    tag = line.kind === 'error' ? 'ERR' : 'STDERR'
  } else if (line.kind === 'result') {
    const isBad = /error|failed|exit [1-9]/i.test(line.text)
    cls += isBad ? ' bad' : ' good'
    tag = 'RESULT'
  } else if (line.kind === 'assistant') {
    tag = 'AGENT'
  } else if (
    line.kind === 'approval_granted' || line.kind === 'approval_paused' ||
    line.kind === 'approval_denied' || line.kind === 'mode_change_paused' ||
    line.kind === 'mode_changed' || line.kind === 'mode_change_denied'
  ) {
    tag = 'GATE'
  }

  const row = el('div', cls)
  row.append(el('span', 'line-tag', tag))
  const text = (line.ts ? '[' + shortTime(line.ts) + '] ' : '') + (line.text || '')
  row.append(el('span', 'line-text', text))
  return row
}

function patchModeSelect(select, s) {
  const modes = modesFor(s)
  const providerKey = modes ? `${s.provider}:${modes.join(',')}` : `${s.provider}:na`
  if (select.dataset.providerKey !== providerKey) {
    select.dataset.providerKey = providerKey
    if (!modes) {
      const opt = el('option', '', 'n/a')
      opt.selected = true
      select.replaceChildren(opt)
    } else {
      const opts = modes.map(mode => {
        const opt = el('option', '', mode)
        opt.value = mode
        return opt
      })
      select.replaceChildren(...opts)
    }
  }

  const labelText = 'Mode for ' + label(s)
  if (select.getAttribute('aria-label') !== labelText) {
    select.setAttribute('aria-label', labelText)
  }

  if (!modes) {
    if (!select.disabled) select.disabled = true
    const title = s.provider + ' sessions have no switchable mode'
    if (select.title !== title) select.title = title
    if (select.dataset.mode !== '') select.dataset.mode = ''
    return
  }

  if (select.disabled) select.disabled = false
  if (select.title !== '') select.title = ''
  const current = modeOf(s) || ''
  if (select.dataset.mode !== current) select.dataset.mode = current
  if (select.value !== current && (document.activeElement !== select || select.dataset.revert === '1')) {
    select.value = current
    select.dataset.revert = ''
  }
}

function renderApproval(getSession, approval) {
  const box = el('div', 'approval')
  const head = el('div', 'approval-head')
  head.textContent = '⚠ Approval required · ' + approval.approvalId
  box.append(head)
  box.append(el('div', 'approval-reason', approval.reason || 'Approval required'))
  if (approval.prompt) box.append(el('div', 'approval-prompt', approval.prompt))
  if (approval.cwd) box.append(el('div', 'approval-meta', (approval.provider || getSession().provider) + ' @ ' + approval.cwd))

  const pendingAction = state.inFlightApprovals.get(approval.approvalId)
  const actions = el('div', 'actions')

  const approveBtn = el('button', 'btn approve')
  approveBtn.type = 'button'
  approveBtn.disabled = Boolean(pendingAction)
  if (pendingAction === 'approve') {
    approveBtn.append(el('span', 'spin'))
    approveBtn.append(document.createTextNode('Approving…'))
  } else {
    approveBtn.textContent = 'Approve & Run'
  }
  approveBtn.onclick = () => decide(getSession(), approval, 'approve')

  const denyBtn = el('button', 'btn danger')
  denyBtn.type = 'button'
  denyBtn.disabled = Boolean(pendingAction)
  if (pendingAction === 'deny') {
    denyBtn.append(el('span', 'spin'))
    denyBtn.append(document.createTextNode('Denying…'))
  } else {
    denyBtn.textContent = 'Deny'
  }
  denyBtn.onclick = () => decide(getSession(), approval, 'deny')

  actions.append(approveBtn, denyBtn)
  box.append(actions)
  return box
}

function populateActions(actions, getSession) {
  const s = getSession()
  const nodes = []
  if (isActive(s)) {
    nodes.push(button('Stop', 'danger', () => stopSession(getSession())))
  }
  const canSend = !isActive(s)
  if (canSend && state.prompting !== s.id) {
    nodes.push(button('Send follow-up…', '', () => {
      state.prompting = getSession().id
      state.draft = ''
      render()
      setTimeout(() => {
        const inp = document.querySelector('.prompt-input[data-id="' + getSession().id + '"]')
        if (inp) inp.focus()
      }, 0)
    }))
  }
  if (canSend && state.prompting === s.id) {
    const box = el('div', 'prompt-box')
    const input = el('input', 'prompt-input')
    input.type = 'text'
    input.dataset.id = s.id
    input.value = state.draft || ''
    input.disabled = state.sendingPrompt
    input.placeholder = 'Continue this session…'
    input.setAttribute('aria-label', 'Prompt for ' + label(s))
    input.oninput = () => { state.draft = input.value }
    input.onkeydown = ev => {
      if (ev.key === 'Enter') { ev.preventDefault(); ev.stopPropagation(); sendPrompt(getSession(), input.value) }
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); state.prompting = null; state.draft = ''; render() }
    }
    const sendBtn = button(state.sendingPrompt ? 'Sending…' : 'Send', 'primary', () => sendPrompt(getSession(), input.value))
    sendBtn.disabled = state.sendingPrompt
    const cancelBtn = button('Cancel', 'ghost', () => {
      state.prompting = null
      state.draft = ''
      render()
    })
    cancelBtn.disabled = state.sendingPrompt
    box.append(input, sendBtn, cancelBtn)
    nodes.push(box)
  }
  actions.replaceChildren(...nodes)
}

function lineKey(line) {
  return (line.ts || '') + '\0' + (line.kind || '') + '\0' + (line.text || '')
}

function patchLogs(out, countSpan, lines, logError) {
  if (logError && lines === undefined) {
    setText(countSpan, 'logs unavailable')
    const tag = 'error:' + logError
    if (out._placeholder !== tag) {
      out._placeholder = tag
      out._lastKeys = null
      out.replaceChildren(lineEl({ kind: 'error', text: 'Could not load logs: ' + logError }))
    }
    return
  }
  if (lines === undefined) {
    setText(countSpan, 'logs')
    if (out._placeholder !== 'loading') {
      out._placeholder = 'loading'
      out._lastKeys = null
      out.replaceChildren(lineEl({ kind: 'event', text: 'Loading output…' }))
    }
    return
  }

  setText(countSpan, lines.length + ' log event(s)')
  if (lines.length === 0) {
    if (out._placeholder !== 'empty') {
      out._placeholder = 'empty'
      out._lastKeys = null
      out.replaceChildren(lineEl({ kind: 'event', text: 'No output yet.' }))
    }
    return
  }

  const keys = lines.map(lineKey)
  const prevKeys = out._lastKeys
  if (prevKeys && prevKeys.length === keys.length && prevKeys.every((k, i) => k === keys[i])) {
    return
  }

  const isAppend = Boolean(
    prevKeys &&
    prevKeys.length > 0 &&
    keys.length > prevKeys.length &&
    prevKeys.every((k, i) => k === keys[i]),
  )

  const nearBottom = !prevKeys || prevKeys.length === 0 || (out.scrollHeight - out.scrollTop - out.clientHeight < 24)

  if (isAppend) {
    for (let i = prevKeys.length; i < lines.length; i++) {
      out.append(lineEl(lines[i]))
    }
  } else {
    out.replaceChildren(...lines.map(lineEl))
  }

  out._lastKeys = keys
  out._placeholder = null
  if (nearBottom) out.scrollTop = out.scrollHeight
}

function patchApproval(row, s, approval) {
  const refs = row._refs
  const pendingAction = approval ? (state.inFlightApprovals.get(approval.approvalId) || '') : ''
  const sig = approval
    ? [approval.approvalId, approval.reason || '', approval.prompt || '', approval.cwd || '', approval.provider || s.provider, pendingAction].join('\0')
    : ''

  if (!approval) {
    if (refs.approvalBox) {
      refs.approvalBox.remove()
      refs.approvalBox = null
      refs.approvalSig = ''
    }
    return
  }

  if (refs.approvalSig === sig && refs.approvalBox) return

  const nextBox = renderApproval(() => row._session, approval)
  if (refs.approvalBox) {
    refs.approvalBox.replaceWith(nextBox)
  } else {
    row.insertBefore(nextBox, refs.drawer ? refs.drawer.root : null)
  }
  refs.approvalBox = nextBox
  refs.approvalSig = sig
}

function patchDrawer(row, s) {
  const refs = row._refs
  const expanded = state.expanded.has(s.id)
  if (!expanded) {
    if (refs.drawer) {
      refs.drawer.root.remove()
      refs.drawer = null
    }
    return
  }

  if (!refs.drawer) {
    const root = el('div', 'drawer')

    const metaBar = el('div', 'drawer-meta')
    const copyIdBtn = el('button', 'copy-id', s.id + ' ⧉')
    copyIdBtn.type = 'button'
    copyIdBtn.title = 'Copy session ID'
    copyIdBtn.onclick = () => copyText(row._session.id, 'Copied ' + row._session.id)
    metaBar.append(copyIdBtn)

    const cwdSpan = el('span', 'cwd-pill')
    metaBar.append(cwdSpan)

    const turnsSpan = el('span')
    metaBar.append(turnsSpan)
    root.append(metaBar)

    const outWrap = el('div', 'output-wrap')
    const outBar = el('div', 'output-bar')
    const countSpan = el('span')
    outBar.append(countSpan)

    const copyLogsBtn = el('button', 'copy-logs-btn', 'Copy logs')
    copyLogsBtn.type = 'button'
    copyLogsBtn.onclick = () => {
      const cur = row._session
      const lines = state.logs.get(cur.id) || []
      const txt = lines.map(l => `[${l.kind}] ${l.text}`).join('\n')
      copyText(txt || '(no logs)', 'Copied logs for ' + label(cur))
    }
    outBar.append(copyLogsBtn)
    outWrap.append(outBar)

    const out = el('div', 'output')
    out.dataset.out = s.id
    out.tabIndex = 0
    outWrap.append(out)
    root.append(outWrap)

    const modeNote = el('div', 'mode-note')
    root.append(modeNote)

    const actionsWrap = el('div', 'actions')
    root.append(actionsWrap)

    row.append(root)
    refs.drawer = {
      root, copyIdBtn, cwdSpan, turnsSpan, countSpan, out, modeNote, actionsWrap, actionsSig: '',
    }
  }

  const d = refs.drawer
  setText(d.copyIdBtn, s.id + ' ⧉')
  if (s.cwd) {
    d.cwdSpan.classList.remove('hidden')
    setText(d.cwdSpan, s.cwd)
    if (d.cwdSpan.title !== s.cwd) d.cwdSpan.title = s.cwd
  } else {
    d.cwdSpan.classList.add('hidden')
  }
  setText(d.turnsSpan, 'turns: ' + s.turns + (s.exitCode !== null ? ' · exit ' + s.exitCode : ''))
  setText(d.modeNote, 'next turn: ' + flagFor(s))

  patchLogs(d.out, d.countSpan, state.logs.get(s.id), state.logErrors.get(s.id))

  const actionsSig = `${isActive(s)}|${state.prompting === s.id}|${state.sendingPrompt}`
  if (d.actionsSig !== actionsSig) {
    d.actionsSig = actionsSig
    populateActions(d.actionsWrap, () => row._session)
  }
}

function createRow(s) {
  const row = el('section', 'row')
  row.dataset.id = s.id
  row._session = s

  const head = el('div', 'row-head')
  const toggle = el('button', 'row-toggle')
  toggle.type = 'button'
  toggle.onclick = () => {
    const cur = row._session
    const willExpand = !state.expanded.has(cur.id)
    if (willExpand) state.expanded.add(cur.id)
    else state.expanded.delete(cur.id)
    render()
    if (willExpand) loadLogs(cur.id).then(render)
  }

  const top = el('div', 'row-top')
  const glyph = el('span', 'glyph')
  const name = el('span', 'name')
  const chip = el('span', 'chip')
  const dir = el('span', 'director-badge hidden')
  const prov = el('span', 'provider-badge')
  const meta = el('span', 'row-meta')
  const caret = el('span', 'caret')
  top.append(glyph, name, chip, dir, prov, meta, caret)
  toggle.append(top)

  const preview = el('div', 'row-preview hidden')
  toggle.append(preview)

  const modeSelect = el('select', 'mode')
  modeSelect.dataset.id = s.id
  modeSelect.onchange = () => setMode(row._session, modeSelect.value)

  head.append(toggle, modeSelect)
  row.append(head)

  row._refs = {
    head, toggle, glyph, name, chip, dir, prov, meta, caret, preview, modeSelect,
    approvalBox: null, approvalSig: '', drawer: null,
  }
  patchRow(row, s)
  return row
}

function patchRow(row, s) {
  row._session = s
  const r = row._refs
  const expanded = state.expanded.has(s.id)

  if (row.dataset.status !== s.status) row.dataset.status = s.status
  row.classList.toggle('selected', state.selectedId === s.id)
  if (r.toggle.getAttribute('aria-expanded') !== String(expanded)) {
    r.toggle.setAttribute('aria-expanded', String(expanded))
  }

  setText(r.glyph, GLYPH[s.status] || '·')
  setText(r.name, label(s))
  setText(r.chip, CHIP[s.status] || s.status)
  if (s.director) {
    r.dir.classList.remove('hidden')
    setText(r.dir, 'by ' + s.director)
  } else {
    r.dir.classList.add('hidden')
    setText(r.dir, '')
  }
  setText(r.prov, s.provider + (s.model ? '/' + s.model : ''))
  if (r.prov.dataset.provider !== s.provider) r.prov.dataset.provider = s.provider
  const provTitle = [s.provider, s.model ? 'model=' + s.model : '', s.backend ? 'backend=' + s.backend : '',
    s.tier ? 'tier=' + s.tier : ''].filter(Boolean).join(' · ')
  if (r.prov.title !== provTitle) r.prov.title = provTitle
  setText(r.meta, ageText(s.updatedAt))
  setText(r.caret, expanded ? '▾' : '▸')

  const previewText = s.status === 'failed' && s.error ? s.error : s.lastMessage
  if (previewText) {
    r.preview.classList.remove('hidden')
    setText(r.preview, previewText)
  } else {
    r.preview.classList.add('hidden')
    setText(r.preview, '')
  }

  patchModeSelect(r.modeSelect, s)
  patchApproval(row, s, approvalFor(s))
  patchDrawer(row, s)
}

function syncList(rows) {
  const list = $('#list')
  const existing = new Map()
  for (const child of [...list.children]) {
    const id = child.dataset && child.dataset.id
    if (id) existing.set(id, child)
    else child.remove()
  }

  const wanted = new Set(rows.map(s => s.id))
  for (const [id, node] of existing) {
    if (!wanted.has(id)) {
      node.remove()
      existing.delete(id)
    }
  }

  for (let i = 0; i < rows.length; i++) {
    const s = rows[i]
    let node = existing.get(s.id)
    if (node) {
      patchRow(node, s)
    } else {
      node = createRow(s)
    }
    const atIndex = list.children[i] || null
    if (atIndex !== node) {
      list.insertBefore(node, atIndex)
    }
  }
}

function renderTelemetry(c, pending) {
  const max = Math.max(1, state.maxConcurrent || 16)
  const pct = Math.min(100, Math.round((state.activeSlots / max) * 100))
  setText($('#slot-text'), state.activeSlots + ' / ' + max + ' active')
  const slotFill = $('#slot-fill')
  const widthStr = pct + '%'
  if (slotFill.style.width !== widthStr) slotFill.style.width = widthStr
  const slotTrack = $('#slot-track')
  if (slotTrack.getAttribute('aria-valuemax') !== String(max)) {
    slotTrack.setAttribute('aria-valuemax', String(max))
  }
  if (slotTrack.getAttribute('aria-valuenow') !== String(state.activeSlots)) {
    slotTrack.setAttribute('aria-valuenow', String(state.activeSlots))
  }

  const kpis = $('#kpis')
  const items = [
    { key: 'running', count: c.running, label: 'running', tab: 'active', cls: 'running' },
    { key: 'queued', count: c.queued, label: 'queued', tab: 'active', cls: '' },
    { key: 'live', count: c.live, label: 'live', tab: 'active', cls: 'live' },
    { key: 'approval', count: pending, label: 'approvals', tab: 'approvals', cls: pending ? 'approval' : '' },
    { key: 'done', count: c.completed, label: 'done', tab: 'recent', cls: 'done' },
    { key: 'failed', count: c.failed, label: 'failed', tab: 'recent', cls: c.failed ? 'failed' : '' },
  ]

  if (!kpis._items) {
    kpis._items = new Map()
    const nodes = items.map(it => {
      const b = el('button', 'kpi ' + it.cls)
      b.type = 'button'
      b.append(el('span', 'kpi-dot'))
      const strong = el('strong', '', String(it.count))
      b.append(strong)
      b.append(document.createTextNode(' ' + it.label))
      b.onclick = () => {
        state.tab = it.tab
        render()
      }
      kpis._items.set(it.key, { btn: b, strong })
      return b
    })
    kpis.replaceChildren(...nodes)
    return
  }

  for (const it of items) {
    const ref = kpis._items.get(it.key)
    const nextCls = 'kpi ' + it.cls
    if (ref.btn.className !== nextCls) ref.btn.className = nextCls
    setText(ref.strong, String(it.count))
  }
}

function renderProviderFilters() {
  const container = $('#provider-filters')
  const present = new Set(state.sessions.map(s => s.provider).filter(Boolean))
  const list = ['all', ...[...present].sort()]
  if (state.providerFilter !== 'all' && !list.includes(state.providerFilter)) list.push(state.providerFilter)
  const key = list.join(',')

  if (container._providerKey !== key) {
    container._providerKey = key
    container._buttons = new Map()
    const nodes = list.map(p => {
      const b = el('button', 'pill-filter', p === 'all' ? 'All' : p)
      b.type = 'button'
      b.onclick = () => {
        state.providerFilter = p
        render()
      }
      container._buttons.set(p, b)
      return b
    })
    container.replaceChildren(...nodes)
  }

  for (const [p, b] of container._buttons) {
    const pressed = String(state.providerFilter === p)
    if (b.getAttribute('aria-pressed') !== pressed) {
      b.setAttribute('aria-pressed', pressed)
    }
  }
}

function renderDecisionsHistory() {
  const wrap = $('#decisions-wrap')
  const decided = state.approvals.filter(a => a.status !== 'pending').slice(0, 15)
  const sig = state.tab === 'approvals' && decided.length > 0
    ? decided.map(a => `${a.approvalId}:${a.status}:${a.decidedAt || a.createdAt || ''}`).join('|')
    : ''

  if (!sig) {
    wrap.classList.add('hidden')
    if (wrap._lastSig) {
      wrap._lastSig = ''
      wrap._ageNodes = null
      wrap.replaceChildren()
    }
    return
  }

  wrap.classList.remove('hidden')
  if (wrap._lastSig === sig && wrap._ageNodes) {
    for (const entry of wrap._ageNodes) {
      setText(entry.el, ageText(entry.ts))
    }
    return
  }

  const prevDetails = wrap.querySelector('details')
  const wasOpen = Boolean(prevDetails && prevDetails.open)
  const details = el('details', 'decisions-details')
  details.open = wasOpen
  const summary = el('summary', '', 'Recent decisions (' + decided.length + ')')
  details.append(summary)

  const list = el('div', 'decisions-list')
  const ageNodes = []
  for (const a of decided) {
    const item = el('div', 'decision-item')
    const top = el('div', 'decision-top')
    const badge = el('span', 'decision-badge ' + a.status, a.status)
    top.append(badge)
    const prov = el('span', 'provider-badge', a.provider || 'agent')
    if (a.provider) prov.dataset.provider = a.provider
    top.append(prov)
    const ts = a.decidedAt || a.createdAt
    const ageEl = el('span', 'row-meta', ageText(ts))
    ageNodes.push({ el: ageEl, ts })
    top.append(ageEl)
    item.append(top)
    if (a.reason) item.append(el('div', 'decision-reason', a.reason))
    if (a.prompt) item.append(el('div', 'decision-prompt', a.prompt))
    list.append(item)
  }
  details.append(list)
  wrap._lastSig = sig
  wrap._ageNodes = ageNodes
  wrap.replaceChildren(details)
}

function renderLegend() {
  const container = $('#legend-body')
  if (!container) return
  const cat = catalog()
  const key = JSON.stringify(cat)
  if (container._key === key) return
  container._key = key
  const nodes = cat.filter(p => p.name !== 'mock').map(spec => {
    const details = el('details', 'legend-provider')
    details.append(el('summary', '', (spec.display_name || spec.name) + ' (' + spec.name + ')' +
      (spec.experimental ? ' · experimental flags' : '')))
    const table = el('table')
    const thead = document.createElement('thead')
    const headRow = document.createElement('tr')
    headRow.append(el('th', '', 'Mode'), el('th', '', 'Flags'))
    thead.append(headRow)
    table.append(thead)
    const tbody = document.createElement('tbody')
    const flagsFor = spec.mode_flags || {}
    const legendModes = Array.isArray(spec.modes) && spec.modes.length
      ? spec.modes
      : Object.keys(flagsFor).length ? Object.keys(flagsFor) : MODES
    for (const mode of legendModes) {
      if (flagsFor[mode] === undefined) continue
      const tr = document.createElement('tr')
      tr.append(el('td', '', mode))
      const td = document.createElement('td')
      const flags = flagsFor[mode]
      if (!flags || flags.length === 0) td.append(el('code', 'dim', 'no flag'))
      else td.append(el('code', '', flags.join(' ')))
      tr.append(td)
      tbody.append(tr)
    }
    table.append(tbody)
    details.append(table)
    if (spec.models) {
      const models = spec.models
      const tiers = models.tiers || {}
      const parts = []
      for (const tier of ['cheap', 'standard', 'frontier']) {
        let value = tiers[tier]
        if (tier === 'frontier' && !value) {
          const f = models.frontier || {}
          value = 'director' + (f.delegate_model ? ' (' + f.delegate_model + ' if delegated)' : '')
        }
        parts.push(tier + ': ' + (value || '—'))
      }
      const modelsText = 'Models [' + (models.backend || 'auto') + '] — ' + parts.join(' · ') +
        ((models.detected_model) ? ' · detected: ' + models.detected_model : '') +
        ((models.known && models.known.length) ? ' · known: ' + models.known.join(', ') : '')
      details.append(el('p', 'legend-models', modelsText))
    }
    if (spec.install_hint) {
      const p = el('p', 'legend-install', 'Install: ' + spec.install_hint)
      details.append(p)
    }
    return details
  })
  container.replaceChildren(...nodes)
}

function invalidatePaint() {
  // Some WebViews hold a stale paint after in-place DOM patches until a hover
  // event forces a redraw. Toggling a root custom property across frames
  // invalidates style/paint without touching layout or visible styles.
  const root = document.documentElement
  const tick = String((Number(root.dataset.paintTick) || 0) + 1)
  root.dataset.paintTick = tick
  root.style.setProperty('--ab-paint-tick', tick)
  requestAnimationFrame(() => {
    if (root.style.getPropertyValue('--ab-paint-tick')) root.style.removeProperty('--ab-paint-tick')
  })
}

// --- swarms --------------------------------------------------------------

function currentSwarm() {
  if (!state.swarms.length) return null
  return state.swarms.find(s => s.swarmId === state.selectedSwarm) || state.swarms[0]
}

// The composer lives outside the rebuilt panel: the board polls every two
// seconds, and recreating the input on every poll would steal the caret
// while somebody is typing.
function renderSwarmComposer(swarm) {
  const host = $('#swarm-composer')
  if (!host) return
  if (!state.swarmInput) {
    host.textContent = ''
    const composer = el('div', 'swarm-composer')
    composer.append(el('span', 'swarm-composer-label', ''))
    const input = el('input', 'swarm-input')
    input.id = 'swarm-dm-text'
    input.type = 'text'
    input.autocomplete = 'off'
    input.oninput = e => {
      state.swarmDraft = e.target.value
      const swarm = currentSwarm()
      if (swarm) state.swarmDraftSwarm = swarm.swarmId
    }
    input.onkeydown = e => {
      if (e.key === 'Enter') submitSwarmMessage(currentSwarm())
    }
    composer.append(input)
    composer.append(button('Post', 'primary small', () => submitSwarmMessage(currentSwarm())))
    composer.append(button('Cancel', 'ghost small hidden', () => {
      state.swarmDmTarget = ''
      state.swarmDraft = ''
      render()
    }))
    host.append(composer)
    state.swarmInput = input
    state.swarmSendBtn = composer.querySelector('.btn.primary')
    state.swarmCancelBtn = composer.querySelector('.btn.ghost')
    state.swarmLabel = composer.querySelector('.swarm-composer-label')
  }
  const target = swarm ? state.swarmDmTarget : ''
  const closed = Boolean(swarm && swarm.closed)
  const disabled = !swarm || closed
  // A draft belongs to the swarm it was written for: never carry it to a
  // different swarm, where it could be sent to the wrong peer.
  if (swarm && state.swarmDraftSwarm && state.swarmDraftSwarm !== swarm.swarmId) {
    state.swarmDraft = ''
    state.swarmDmTarget = ''
    if (state.swarmInput) state.swarmInput.value = ''
  }
  if (swarm && !state.swarmDraftSwarm) state.swarmDraftSwarm = swarm.swarmId
  if (state.swarmLabel) {
    setText(
      state.swarmLabel,
      !swarm
        ? 'No swarm yet — nothing to post to.'
        : closed
          ? 'This swarm is closed.'
          : target
            ? 'Direct message to ' + target + ' — it will wake them.'
            : 'Post a note to the board — it does not wake anyone.',
    )
  }
  if (state.swarmInput) {
    state.swarmInput.disabled = disabled
    state.swarmInput.placeholder = disabled
      ? (closed ? 'Swarm is closed' : 'Create a swarm first…')
      : target
        ? 'Message ' + target + '…'
        : 'Write a board note…'
    if (state.swarmInput.value !== state.swarmDraft) {
      state.swarmInput.value = state.swarmDraft
    }
  }
  if (state.swarmSendBtn) {
    state.swarmSendBtn.disabled = disabled
    setText(state.swarmSendBtn, target ? 'Send DM' : 'Post')
  }
  if (state.swarmCancelBtn) state.swarmCancelBtn.classList.toggle('hidden', !target)
  if (state.swarmFocusComposer && state.swarmInput) {
    state.swarmFocusComposer = false
    state.swarmInput.focus()
  }
}

function renderSwarmPanel() {
  const host = $('#swarm-body')
  if (!host) return
  host.textContent = ''
  const swarm = currentSwarm()
  if (!swarm) {
    host.append(el('div', 'swarm-empty', 'No swarms yet. Create one with babysitter_swarm.'))
    renderSwarmComposer(null)
    return
  }

  const head = el('div', 'swarm-head')
  const title = el('div', 'swarm-title')
  title.append(el('strong', '', swarm.name))
  if (swarm.closed) title.append(el('span', 'swarm-closed', 'closed'))
  head.append(title)
  const meta = [
    swarm.members.length + ' member' + (swarm.members.length === 1 ? '' : 's'),
    swarm.turnsUsed + '/' + swarm.turnBudget + ' wake-ups',
  ]
  if (swarm.director) meta.push('by ' + swarm.director)
  head.append(el('span', 'swarm-meta', meta.join(' · ')))
  host.append(head)

  if (state.swarms.length > 1) {
    const picker = el('select', 'swarm-picker')
    for (const s of state.swarms) {
      const opt = el('option', '', s.name + (s.closed ? ' (closed)' : ''))
      opt.value = s.swarmId
      if (s.swarmId === swarm.swarmId) opt.selected = true
      picker.append(opt)
    }
    picker.onchange = () => {
      state.selectedSwarm = picker.value
      // A draft (and its DM target) belongs to the swarm it was written for.
      // Switching swarms must not carry it over to a different swarm.
      if (state.swarmDraftSwarm !== picker.value) {
        state.swarmDraft = ''
        state.swarmDmTarget = ''
        state.swarmDraftSwarm = picker.value
      }
      render()
    }
    host.append(picker)
  }

  // Members
  const members = el('div', 'swarm-members')
  for (const mem of swarm.members) {
    const card = el('div', 'swarm-member')
    card.append(el('span', 'swarm-member-name', mem.name))
    if (mem.role) card.append(el('span', 'swarm-member-role', mem.role))
    const badge = el('span', 'provider-badge')
    badge.dataset.provider = mem.provider
    badge.textContent = mem.provider || '?'
    card.append(badge)
    if (!mem.resumable) {
      card.append(el('span', 'swarm-flag', 'no resume — fresh context each turn'))
    }
    const actions = el('span', 'swarm-member-actions')
    const dmBtn = button('DM', 'ghost small', () => {
      state.swarmDmTarget = mem.name
      state.swarmFocusComposer = true
      render()
    })
    dmBtn.title = 'Send a direct message to ' + mem.name + ' (this wakes them)'
    actions.append(dmBtn)
    card.append(actions)
    members.append(card)
  }
  host.append(members)

  renderSwarmComposer(swarm)

  // Board
  const board = el('div', 'swarm-board')
  board.append(el('h3', 'swarm-h', 'Board'))
  if (!swarm.board.length) {
    board.append(el('div', 'swarm-empty', 'Nothing on the board yet.'))
  }
  for (const post of swarm.board.slice().reverse()) {
    const line = el('div', 'swarm-post' + (post.kind === 'system' ? ' system' : ''))
    const head = el('div', 'swarm-post-head')
    head.append(el('span', 'swarm-post-author', post.author))
    head.append(el('span', 'swarm-post-time', shortTime(post.at)))
    line.append(head)
    line.append(el('div', 'swarm-post-text', post.text))
    board.append(line)
  }
  host.append(board)

  // DMs addressed to the director. Held (awaiting approval) and refused
  // messages must not show up as delivered.
  const inbox = swarm.dms.filter(d => d.to === 'director' && !d.held && !d.refused)
  const dms = el('div', 'swarm-dms')
  dms.append(el('h3', 'swarm-h', 'Messages for you'))
  if (!inbox.length) {
    dms.append(el('div', 'swarm-empty', 'No messages addressed to you.'))
  }
  for (const msg of inbox.slice().reverse()) {
    const line = el('div', 'swarm-post')
    const head = el('div', 'swarm-post-head')
    head.append(el('span', 'swarm-post-author', msg.from))
    head.append(el('span', 'swarm-post-time', shortTime(msg.at)))
    line.append(head)
    line.append(el('div', 'swarm-post-text', msg.text))
    dms.append(line)
  }
  host.append(dms)
}

async function submitSwarmMessage(swarm) {
  const text = String(state.swarmDraft || '').trim()
  if (!text || !swarm || swarm.closed) return
  const target = state.swarmDmTarget
  const payload = target
    ? { action: 'swarm_dm', swarm_id: swarm.swarmId, to: target, text }
    : { action: 'swarm_board_post', swarm_id: swarm.swarmId, text }
  try {
    const res = await postAction(payload)
    if (!res || res.ok === false || res.error) {
      throw new Error((res && res.error) || 'the action failed')
    }
    // Clear the draft only after it was accepted, so a failed send keeps it.
    state.swarmDraft = ''
    state.swarmDmTarget = ''
    state.swarmDraftSwarm = swarm.swarmId
    if (state.swarmInput) state.swarmInput.value = ''
    const summary = res.data && res.data.summary
    if (summary) toast(summary, 'good')
  } catch (err) {
    toast((err && err.message) || 'the action failed', 'bad')
  }
  render()
}

function render() {
  const c = { running: 0, queued: 0, waiting_approval: 0, live: 0, completed: 0, failed: 0, stopped: 0 }
  for (const s of state.sessions) c[s.status] = (c[s.status] || 0) + 1
  const active = c.running + c.queued + c.waiting_approval + c.live
  const pending = state.approvals.filter(a => a.status === 'pending').length

  renderTelemetry(c, pending)
  renderProviderFilters()

  const stopAllBtn = $('#btn-stop-all')
  stopAllBtn.classList.toggle('hidden', active === 0)
  setText(stopAllBtn, state.confirmStopAll ? 'Confirm stop all?' : 'Stop all')

  renderLegend()

  const upd = state.update
  const updVersion = upd && (upd.latest_version || (upd.release && upd.release.version))
  const showUpdate = Boolean(upd && upd.available && updVersion && updVersion !== state.dismissedUpdate)
  const updateBanner = $('#update-banner')
  if (updateBanner) {
    updateBanner.classList.toggle('hidden', !showUpdate)
    if (showUpdate) {
      setText(
        $('#update-banner-msg'),
        'Update ' + updVersion + ' available — current ' + (upd.current_version || '?'),
      )
      const btn = $('#btn-install-update')
      if (btn) {
        btn.disabled = Boolean(state.updating)
        setText(btn, state.updating ? 'Installing…' : 'Install update')
      }
    }
  }
  const versionTag = $('#version-tag')
  if (versionTag) {
    const ver = state.version || (upd && upd.current_version) || ''
    setText(versionTag, ver ? 'v' + ver : '')
    versionTag.classList.toggle('hidden', !ver)
  }

  const banner = $('#approval-banner')
  const showBanner = pending > 0 && state.tab !== 'approvals'
  banner.classList.toggle('hidden', !showBanner)
  if (showBanner) {
    setText(
      $('#approval-banner-msg'),
      pending === 1 ? '1 agent waiting for approval' : pending + ' agents waiting for approval',
    )
  }

  setText($('#n-active'), active || '')
  const nApp = $('#n-approvals')
  setText(nApp, pending || '')
  nApp.classList.toggle('has-pending', pending > 0)
  setText($('#n-recent'), (state.sessions.length - active) || '')

  for (const tab of document.querySelectorAll('.tab')) {
    const selected = String(tab.dataset.tab === state.tab)
    if (tab.getAttribute('aria-selected') !== selected) {
      tab.setAttribute('aria-selected', selected)
    }
    tab.tabIndex = tab.dataset.tab === state.tab ? 0 : -1
  }

  $('#search-clear').classList.toggle('hidden', !state.query)

  const rows = state.sessions.filter(s => inTab(s) && matches(s))
  syncList(rows)
  renderDecisionsHistory()

  const swarmTab = state.tab === 'swarm'
  const swarmPanel = $('#swarm-panel')
  if (swarmPanel) swarmPanel.classList.toggle('hidden', !swarmTab)
  const list = $('#list')
  if (list) list.classList.toggle('hidden', swarmTab)
  const filters = $('.filters')
  if (filters) filters.classList.toggle('hidden', swarmTab)
  if (swarmTab) renderSwarmPanel()
  const nSwarm = $('#n-swarm')
  if (nSwarm) setText(nSwarm, state.swarms.length || '')

  const error = $('#error')
  const shownError = state.actionError || state.error
  if (shownError) {
    setText($('#error-text'), shownError)
    error.classList.remove('hidden')
  } else {
    error.classList.add('hidden')
  }
  const live = $('#live')
  if (live.dataset.connected !== String(state.connected)) {
    live.dataset.connected = String(state.connected)
  }
  setText($('#live-label'), state.connected ? 'Live' : 'Offline')

  const empty = $('#empty')
  const msg = state.tab === 'approvals' ? 'No approvals waiting.'
    : state.tab === 'recent' ? 'Nothing recent yet.'
    : state.tab === 'swarm' ? 'No swarms yet.'
    : 'No active agents right now.'
  setText(
    empty,
    state.query || state.providerFilter !== 'all'
      ? 'No sessions match the current filter.'
      : msg,
  )
  empty.classList.toggle('hidden', rows.length > 0 || state.tab === 'swarm')
  if (state.selectedId && !rows.some(s => s.id === state.selectedId)) {
    state.selectedId = null
  }
  invalidatePaint()
}

// --- data ----------------------------------------------------------------

let pollTimer = null

async function loadLogs(id) {
  try {
    const data = await getJson('/api/logs?session=' + encodeURIComponent(id) + '&tail=60')
    state.logs.set(id, data.lines || [])
    state.logErrors.delete(id)
  } catch (err) {
    state.logErrors.set(id, (err && err.message) || 'request failed')
  }
}

async function pollOnce() {
  const seq = ++fetchSeq
  try {
    const data = await getJson('/api/state')
    if (seq !== fetchSeq) return
    const approvals = data.approvals || []
    state.approvals = approvals
    state.sessions = reconcileSessions(data.sessions || [], approvals)
    state.counts = data.counts || {}
    state.activeSlots = data.activeSlots ?? 0
    state.maxConcurrent = data.maxConcurrent ?? 16
    state.providers = Array.isArray(data.providers) ? data.providers : state.providers
    state.swarms = Array.isArray(data.swarms) ? data.swarms : state.swarms
    state.update = data.update || null
    state.version = data.version || state.version
    state.connected = true
    state.error = null
  } catch (err) {
    if (seq !== fetchSeq) return
    state.connected = false
    state.error = 'Cannot reach the babysitter state: ' + err.message
  }

  if (state.connected && state.expanded.size > 0) {
    const ids = [...state.expanded].filter(id => state.sessions.some(s => s.id === id))
    if (ids.length) await Promise.all(ids.map(loadLogs))
    if (seq !== fetchSeq) return
  }

  render()
}

function refresh() {
  return pollOnce()
}

function schedulePoll() {
  clearTimeout(pollTimer)
  pollTimer = setTimeout(async () => {
    await pollOnce()
    schedulePoll()
  }, REFRESH_MS)
}

// --- wiring --------------------------------------------------------------

function visibleRows() {
  return state.sessions.filter(s => inTab(s) && matches(s))
}

function moveSelection(delta) {
  const rows = visibleRows()
  if (rows.length === 0) return
  const idx = rows.findIndex(s => s.id === state.selectedId)
  let next = idx === -1 ? (delta > 0 ? 0 : rows.length - 1) : idx + delta
  next = Math.max(0, Math.min(rows.length - 1, next))
  state.selectedId = rows[next].id
  render()
  const node = document.querySelector('.row[data-id="' + state.selectedId + '"]')
  if (node && node.scrollIntoView) node.scrollIntoView({ block: 'nearest' })
}

function approvalForSelection() {
  const rows = visibleRows()
  const selected = rows.find(s => s.id === state.selectedId)
  if (selected) {
    const apr = approvalFor(selected)
    if (apr) return { session: selected, approval: apr }
  }
  for (const s of rows) {
    const apr = approvalFor(s)
    if (apr) return { session: s, approval: apr }
  }
  return null
}

async function refreshNow() {
  const btn = $('#btn-refresh')
  if (btn) btn.classList.add('spinning')
  await pollOnce()
  setTimeout(() => { if (btn) btn.classList.remove('spinning') }, 300)
}

for (const tab of document.querySelectorAll('.tab')) {
  tab.onclick = () => { state.tab = tab.dataset.tab; render() }
}
$('#search').oninput = ev => { state.query = ev.target.value.trim(); render() }
$('#search-clear').onclick = () => {
  state.query = ''
  $('#search').value = ''
  render()
  $('#search').focus()
}
$('#btn-review-approvals').onclick = () => { state.tab = 'approvals'; render() }
$('#error-close').onclick = () => { state.error = null; state.actionError = null; render() }
$('#btn-stop-all').onclick = stopAllSessions
$('#btn-refresh').title = 'Refresh now (Shift+click to reload panel)'
$('#btn-refresh').onclick = async ev => {
  if (ev && ev.shiftKey) {
    window.location.reload()
    return
  }
  await refreshNow()
}
const themeBtn = $('#btn-theme')
if (themeBtn) themeBtn.onclick = toggleTheme
const densityBtn = $('#btn-density')
if (densityBtn) densityBtn.onclick = toggleDensity
const installBtn = $('#btn-install-update')
if (installBtn) installBtn.onclick = installUpdate
const dismissBtn = $('#btn-dismiss-update')
if (dismissBtn) {
  dismissBtn.onclick = () => {
    state.dismissedUpdate = (state.update && (state.update.latest_version || (state.update.release && state.update.release.version))) || ''
    render()
  }
}

window.addEventListener('keydown', ev => {
  const tag = (document.activeElement && document.activeElement.tagName || '').toUpperCase()
  const typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
  if (ev.key === 'Escape') {
    if (state.prompting) { state.prompting = null; state.draft = ''; render(); return }
    if (state.query) { state.query = ''; $('#search').value = ''; render(); return }
    if (state.selectedId) { state.selectedId = null; render(); return }
  }
  if (typing || ev.ctrlKey || ev.metaKey || ev.altKey) return
  if (ev.key === '/') { ev.preventDefault(); $('#search').focus() }
  else if (ev.key === '1') { state.tab = 'active'; render() }
  else if (ev.key === '2') { state.tab = 'approvals'; render() }
  else if (ev.key === '3') { state.tab = 'recent'; render() }
  else if (ev.key === '4') { state.tab = 'swarm'; render() }
  else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight' || ev.key === 'Home' || ev.key === 'End') {
    const tabs = ['active', 'approvals', 'recent', 'swarm']
    const idx = tabs.indexOf(state.tab)
    let next = idx
    if (ev.key === 'Home') next = 0
    else if (ev.key === 'End') next = tabs.length - 1
    else if (ev.key === 'ArrowRight') next = (idx + 1) % tabs.length
    else next = (idx - 1 + tabs.length) % tabs.length
    ev.preventDefault()
    state.tab = tabs[next]
    render()
    const tabNode = document.querySelector('.tab[data-tab="' + state.tab + '"]')
    if (tabNode && tabNode.focus) tabNode.focus()
  }
  else if (ev.key === 'j' || ev.key === 'ArrowDown') { ev.preventDefault(); moveSelection(1) }
  else if (ev.key === 'k' || ev.key === 'ArrowUp') { ev.preventDefault(); moveSelection(-1) }
  else if (ev.key === 'r') { ev.preventDefault(); refreshNow() }
  else if (ev.key === 'a' || ev.key === 'd') {
    const target = approvalForSelection()
    if (target) {
      ev.preventDefault()
      decide(target.session, target.approval, ev.key === 'a' ? 'approve' : 'deny')
    }
  }
})

pollOnce().then(schedulePoll)
