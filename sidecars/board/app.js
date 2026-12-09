// Background agents board: live state + approve / deny / stop / send / set-mode.
const REFRESH_MS = 2000

const GLYPH = {
  running: '●', queued: '○', waiting_approval: '◐',
  completed: '✓', failed: '✗', stopped: '■',
}
const CHIP = {
  running: 'running', queued: 'queued', waiting_approval: 'needs approval',
  completed: 'done', failed: 'failed', stopped: 'stopped',
}

// One vocabulary across the three CLIs; these are the flags the next turn runs.
const MODES = ['default', 'plan', 'manual', 'edits', 'auto']
const FLAGS = {
  claude: {
    default: 'no flag (your settings decide)',
    plan: '--permission-mode plan',
    manual: '--permission-mode default',
    edits: '--permission-mode acceptEdits',
    auto: '--permission-mode auto',
  },
  codex: {
    default: 'no flag (uses ~/.codex/config.toml)',
    plan: '-s read-only',
    manual: '-s workspace-write -c approval_policy="on-request"',
    edits: '-s workspace-write -c approval_policy="never"',
    auto: '--approve-for-me',
  },
  opencode: {
    default: 'build agent, no flag',
    plan: '--agent plan',
    auto: '--agent build --auto',
  },
}
const UNAVAILABLE = { opencode: ['manual', 'edits'] }
const DEFAULT_MODE = { claude: 'edits', codex: 'auto', opencode: 'auto', mock: 'default' }
const PROVIDERS = ['all', 'claude', 'codex', 'opencode', 'mock']

const state = {
  tab: 'active',
  query: '',
  providerFilter: 'all',
  expanded: new Set(),
  inFlightApprovals: new Map(), // approvalId -> 'approve' | 'deny'
  prompting: null,              // session id whose prompt box is open
  sendingPrompt: false,
  confirmStopAll: false,
  draft: '',                    // prompt text, kept if send fails
  sessions: [],
  approvals: [],
  counts: {},
  activeSlots: 0,
  maxConcurrent: 16,
  connected: true,
  error: null,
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

// --- theme sync ----------------------------------------------------------

function syncTheme() {
  let theme = null
  try {
    const bg = getComputedStyle(document.body).backgroundColor
    const m = bg && bg.match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([\d.]+))?/)
    if (m && (m[4] === undefined || Number(m[4]) > 0.05)) {
      const lum = (0.2126 * Number(m[1]) + 0.7152 * Number(m[2]) + 0.0722 * Number(m[3])) / 255
      theme = lum < 0.5 ? 'dark' : 'light'
    }
  } catch {
    // ignore
  }
  if (!theme && window.matchMedia) {
    theme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  }
  if (theme) document.documentElement.dataset.theme = theme
}

syncTheme()
window.addEventListener('DOMContentLoaded', syncTheme)
window.addEventListener('message', ev => {
  if (ev.data && ev.data.type === 'theme-change') setTimeout(syncTheme, 0)
})
if (window.matchMedia) {
  const mq = window.matchMedia('(prefers-color-scheme: dark)')
  if (mq.addEventListener) mq.addEventListener('change', syncTheme)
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
  return s.status === 'running' || s.status === 'queued' || s.status === 'waiting_approval'
}

function label(s) {
  return s.name || s.id.slice(-8)
}

function modeOf(s) {
  return s.mode || DEFAULT_MODE[s.provider] || null
}

function modesFor(s) {
  if (!FLAGS[s.provider]) return null
  const off = UNAVAILABLE[s.provider] || []
  return MODES.filter(mode => !off.includes(mode))
}

function flagFor(s) {
  const flags = FLAGS[s.provider]
  const mode = modeOf(s)
  if (!flags || !mode || !flags[mode]) return s.provider + ' sessions ignore modes'
  return s.provider + ' ' + flags[mode]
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
  const hay = [s.name, s.id, s.provider, s.model, s.status, s.lastMessage, s.error]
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
    return res.data || {}
  } catch (err) {
    if (/already '(approved|denied)'/i.test(err.message || '')) {
      toast('Already decided — refreshing', 'good')
      state.error = null
      await refresh()
      return null
    }
    state.error = 'Action failed: ' + err.message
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
  if (data) await refresh()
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
  } else if (line.kind === 'approval_granted' || line.kind === 'approval_paused') {
    tag = 'GATE'
  }

  const row = el('div', cls)
  row.append(el('span', 'line-tag', tag))
  const text = (line.ts ? '[' + shortTime(line.ts) + '] ' : '') + line.text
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
  if (document.activeElement !== select && select.value !== current) {
    select.value = current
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
      if (ev.key === 'Enter') sendPrompt(getSession(), input.value)
      if (ev.key === 'Escape') { state.prompting = null; state.draft = ''; render() }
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

function patchLogs(out, countSpan, lines) {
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

  patchLogs(d.out, d.countSpan, state.logs.get(s.id))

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
  const prov = el('span', 'provider-badge')
  const meta = el('span', 'row-meta')
  const caret = el('span', 'caret')
  top.append(glyph, name, chip, prov, meta, caret)
  toggle.append(top)

  const preview = el('div', 'row-preview hidden')
  toggle.append(preview)

  const modeSelect = el('select', 'mode')
  modeSelect.onchange = () => setMode(row._session, modeSelect.value)

  head.append(toggle, modeSelect)
  row.append(head)

  row._refs = {
    head, toggle, glyph, name, chip, prov, meta, caret, preview, modeSelect,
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
  if (r.toggle.getAttribute('aria-expanded') !== String(expanded)) {
    r.toggle.setAttribute('aria-expanded', String(expanded))
  }

  setText(r.glyph, GLYPH[s.status] || '·')
  setText(r.name, label(s))
  setText(r.chip, CHIP[s.status] || s.status)
  setText(r.prov, s.provider + (s.model ? '/' + s.model : ''))
  if (r.prov.dataset.provider !== s.provider) r.prov.dataset.provider = s.provider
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
    { key: 'running', count: c.running + c.queued, label: 'running', tab: 'active', cls: 'running' },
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
  const list = PROVIDERS.filter(p => p === 'all' || present.has(p) || state.providerFilter === p)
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
    top.append(el('span', 'provider-badge', a.provider || 'agent'))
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

function render() {
  const c = { running: 0, queued: 0, waiting_approval: 0, completed: 0, failed: 0, stopped: 0 }
  for (const s of state.sessions) c[s.status] = (c[s.status] || 0) + 1
  const active = c.running + c.queued + c.waiting_approval
  const pending = state.approvals.filter(a => a.status === 'pending').length

  renderTelemetry(c, pending)
  renderProviderFilters()

  const stopAllBtn = $('#btn-stop-all')
  stopAllBtn.classList.toggle('hidden', active === 0)
  setText(stopAllBtn, state.confirmStopAll ? 'Confirm stop all?' : 'Stop all')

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
  }

  $('#search-clear').classList.toggle('hidden', !state.query)

  const rows = state.sessions.filter(s => inTab(s) && matches(s))
  syncList(rows)
  renderDecisionsHistory()

  const error = $('#error')
  if (state.error) {
    setText($('#error-text'), state.error)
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
    : state.tab === 'recent' ? 'Nothing recent yet.' : 'No active agents right now.'
  setText(
    empty,
    state.query || state.providerFilter !== 'all'
      ? 'No sessions match the current filter.'
      : msg,
  )
  empty.classList.toggle('hidden', rows.length > 0)
}

// --- data ----------------------------------------------------------------

let pollTimer = null

async function loadLogs(id) {
  try {
    const data = await getJson('/api/logs?session=' + encodeURIComponent(id) + '&tail=60')
    state.logs.set(id, data.lines || [])
  } catch {
    // keep the previous output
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

for (const mode of MODES) {
  const tr = document.createElement('tr')
  tr.append(el('td', '', mode))
  for (const provider of ['claude', 'codex', 'opencode']) {
    const td = document.createElement('td')
    if ((UNAVAILABLE[provider] || []).includes(mode)) {
      td.append(el('code', 'dim', 'not available'))
    } else {
      td.append(el('code', '', FLAGS[provider][mode]))
    }
    tr.append(td)
  }
  $('#legend-body').append(tr)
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
$('#error-close').onclick = () => { state.error = null; render() }
$('#btn-stop-all').onclick = stopAllSessions
$('#btn-refresh').title = 'Refresh now (Shift+click to reload panel)'
$('#btn-refresh').onclick = async ev => {
  if (ev && ev.shiftKey) {
    window.location.reload()
    return
  }
  const btn = $('#btn-refresh')
  btn.classList.add('spinning')
  await pollOnce()
  setTimeout(() => btn.classList.remove('spinning'), 300)
}

window.addEventListener('keydown', ev => {
  const tag = (document.activeElement && document.activeElement.tagName || '').toUpperCase()
  const typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
  if (ev.key === 'Escape') {
    if (state.prompting) { state.prompting = null; state.draft = ''; render(); return }
    if (state.query) { state.query = ''; $('#search').value = ''; render(); return }
  }
  if (typing || ev.ctrlKey || ev.metaKey || ev.altKey) return
  if (ev.key === '/') { ev.preventDefault(); $('#search').focus() }
  else if (ev.key === '1') { state.tab = 'active'; render() }
  else if (ev.key === '2') { state.tab = 'approvals'; render() }
  else if (ev.key === '3') { state.tab = 'recent'; render() }
})

pollOnce().then(schedulePoll)
