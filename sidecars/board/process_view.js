// Session process timeline: turns, prompts, assistant prose, tool calls,
// approval gates, errors, and results rendered from structured log events.
// Loaded before app.js; uses its `el` / `shortTime` helpers at call time.

const PROCESS_FILTERS = [
  { key: 'all', label: 'All' },
  { key: 'conversation', label: 'Conversation' },
  { key: 'tools', label: 'Tools' },
  { key: 'gates', label: 'Gates' },
  { key: 'errors', label: 'Errors' },
]

const PROCESS_GATE_KINDS = new Set([
  'approval_paused', 'approval_granted', 'approval_denied',
  'approval_granted_no_resume', 'mode_change_paused', 'mode_changed',
  'mode_change_denied', 'model_switched', 'routing',
])

function processGateLabel(kind) {
  switch (kind) {
    case 'approval_paused': return 'Approval paused'
    case 'approval_granted': return 'Approval granted'
    case 'approval_granted_no_resume': return 'Approval granted'
    case 'approval_denied': return 'Approval denied'
    case 'mode_change_paused': return 'Mode change paused'
    case 'mode_changed': return 'Mode changed'
    case 'mode_change_denied': return 'Mode change denied'
    case 'model_switched': return 'Model switched'
    default: return 'Update'
  }
}

function processNormalizeTool(line, text) {
  const raw = line && line.tool
  if (raw && typeof raw === 'object') {
    const name = String(raw.name || '').trim() || 'tool'
    const detail = String(raw.detail || '').trim()
    const out = { name, detail }
    if (raw.status && ['ok', 'error', 'running'].includes(String(raw.status))) out.status = String(raw.status)
    return out
  }
  const t = String(text || '')
  const toolMatch = /^\[tool:([^\]]+)\]\s*([\s\S]*)$/.exec(t)
  if (toolMatch) return { name: toolMatch[1], detail: toolMatch[2].trim() }
  const cmdMatch = /^\[cmd\]\s*([\s\S]*)$/.exec(t)
  if (cmdMatch) return { name: 'command', detail: cmdMatch[1].trim() }
  return null
}

function classifyProcessEvent(line) {
  const kind = String((line && line.kind) || 'event')
  const lower = kind.toLowerCase()
  const text = String((line && line.text) || '')
  const tool = processNormalizeTool(line, text)
  let category = line && line.category
  if (!category) {
    if (tool) category = 'tool'
    else if (lower === 'prompt') category = 'prompt'
    else if (lower === 'stderr') category = 'stderr'
    else if (lower === 'error' || lower === 'failed' || lower.endsWith('.error')) category = 'error'
    else if (lower === 'result' || lower === 'final' || lower.endsWith('.result')) category = 'result'
    else if (PROCESS_GATE_KINDS.has(lower)) category = 'gate'
    else if (lower === 'assistant' || lower === 'text' || lower === 'message'
      || lower === 'agent_message' || lower === 'assistant.message') category = text ? 'assistant' : 'system'
    else if (lower === 'item.completed') category = text ? 'assistant' : 'system'
    else if (lower === 'system' || lower === 'status' || lower.endsWith('.started')
      || lower.endsWith('.completed')) category = 'system'
    else category = text ? 'assistant' : 'system'
  }
  if (category === 'tool' && !tool) {
    category = text ? 'assistant' : 'system'
  }
  let label = 'Event'
  if (category === 'prompt') label = 'You'
  else if (category === 'assistant') label = 'Agent'
  else if (category === 'tool') label = tool ? tool.name : 'Tool'
  else if (category === 'result') label = 'Result'
  else if (category === 'gate') label = processGateLabel(lower)
  else if (category === 'error') label = 'Error'
  else if (category === 'stderr') label = 'stderr'
  else if (category === 'system') label = 'System'
  let tone = category
  if (category === 'tool') tone = tool && tool.status === 'error' ? 'bad' : 'tool'
  else if (category === 'result') tone = /error|failed|exit [1-9]/i.test(text) ? 'bad' : 'good'
  else if (category === 'error' || category === 'stderr') tone = 'bad'
  const turnNum = Number(line && line.turn)
  return {
    line,
    kind,
    category,
    tone,
    label,
    text,
    tool,
    usage: line && line.usage ? line.usage : null,
    ts: String((line && line.ts) || ''),
    turn: Number.isFinite(turnNum) && turnNum > 0 ? turnNum : 0,
  }
}

function processEventMatches(ev, filter) {
  if (!filter || filter === 'all') return true
  if (filter === 'conversation') return ['prompt', 'assistant', 'result'].includes(ev.category)
  if (filter === 'tools') return ev.category === 'tool'
  if (filter === 'gates') return ev.category === 'gate'
  if (filter === 'errors') return ev.category === 'error' || ev.category === 'stderr'
  return true
}

function processEventSearch(ev, query) {
  if (!query) return true
  const hay = [
    ev.label, ev.kind, ev.category, ev.text,
    ev.tool && ev.tool.name, ev.tool && ev.tool.detail, ev.tool && ev.tool.status,
  ].filter(Boolean).join(' ').toLowerCase()
  return hay.includes(query.toLowerCase())
}

function filterProcessEvents(lines, filter, query) {
  const events = []
  for (const line of lines || []) {
    if (!line || typeof line !== 'object') continue
    const ev = classifyProcessEvent(line)
    if (ev.category === 'system' && !ev.text) continue
    if (!processEventMatches(ev, filter)) continue
    if (!processEventSearch(ev, query || '')) continue
    events.push(ev)
  }
  return events
}

function buildProcessTurns(lines, opts = {}) {
  const events = filterProcessEvents(lines, opts.filter || 'all', opts.query || '')
  const counts = new Map()
  for (const ev of events) {
    const base = [ev.ts, ev.kind, ev.category, ev.text, ev.tool ? JSON.stringify(ev.tool) : ''].join('\0')
    const n = counts.get(base) || 0
    counts.set(base, n + 1)
    ev.key = base + '#' + n
  }
  const turns = []
  let current = null
  let inferred = 0
  for (const ev of events) {
    if (ev.category === 'prompt') {
      if (ev.turn > 0) inferred = Math.max(inferred + 1, ev.turn)
      else {
        inferred += 1
        ev.turn = inferred
      }
      current = { number: ev.turn, events: [] }
      turns.push(current)
    } else {
      const num = ev.turn > 0 ? ev.turn : (inferred || 1)
      if (!current || current.number !== num) {
        current = turns.find(t => t.number === num)
        if (!current) {
          current = { number: num, events: [] }
          turns.push(current)
        }
      }
    }
    current.events.push(ev)
  }
  turns.sort((a, b) => a.number - b.number)
  return turns
}

function splitCodeFences(text) {
  const str = String(text || '')
  const out = []
  const re = /```([A-Za-z0-9_+-]*)[ \t]*\r?\n?([\s\S]*?)```/g
  let last = 0
  let match
  while ((match = re.exec(str))) {
    if (match.index > last) out.push({ type: 'text', text: str.slice(last, match.index) })
    out.push({ type: 'code', lang: match[1] || '', text: match[2].replace(/\r?\n$/, '') })
    last = re.lastIndex
  }
  if (last < str.length) out.push({ type: 'text', text: str.slice(last) })
  return out.length ? out : [{ type: 'text', text: str }]
}

function appendInlineCode(parent, text) {
  const parts = String(text).split(/(`[^`\n]+`)/g)
  for (const part of parts) {
    if (!part) continue
    if (part.length >= 2 && part[0] === '`' && part[part.length - 1] === '`') {
      parent.append(el('code', 'inline-code', part.slice(1, -1)))
    } else {
      parent.append(document.createTextNode(part))
    }
  }
}

function appendRichText(parent, text) {
  for (const seg of splitCodeFences(text)) {
    if (seg.type === 'code') {
      const pre = el('pre', 'code-block')
      if (seg.lang) pre.dataset.lang = seg.lang
      const code = el('code', '', seg.text)
      pre.append(code)
      parent.append(pre)
    } else {
      appendInlineCode(parent, seg.text)
    }
  }
  return parent
}

function processIsLong(text) {
  const str = String(text || '')
  return str.length > 900 || str.split('\n').length > 12
}

function processTimeSpan(ev) {
  const t = typeof shortTime === 'function' ? shortTime(ev.ts) : ''
  return t ? el('span', 'ev-time', t) : null
}

function processRichBody(ev, extraClass) {
  if (processIsLong(ev.text)) {
    const details = el('details', 'long-block ' + (extraClass || ''))
    details.open = true
    details.dataset.openKey = ev.key + ':long'
    details.append(el('summary', 'long-summary', ev.category === 'prompt' ? 'Show prompt' : 'Show full message'))
    const body = el('div', 'long-body rich')
    appendRichText(body, ev.text)
    details.append(body)
    return details
  }
  const body = el('div', 'ev-text rich ' + (extraClass || ''))
  appendRichText(body, ev.text)
  return body
}

function processItemNode(ev) {
  if (ev.category === 'prompt') {
    const box = el('div', 'ev ev-prompt')
    const head = el('div', 'ev-head')
    head.append(el('span', 'ev-badge', 'You'))
    const ts = processTimeSpan(ev)
    if (ts) head.append(ts)
    box.append(head)
    box.append(processRichBody(ev, 'ev-prompt-text'))
    return box
  }
  if (ev.category === 'assistant') {
    const box = el('div', 'ev ev-assistant')
    const head = el('div', 'ev-head')
    head.append(el('span', 'ev-avatar', '●'))
    head.append(el('span', 'ev-label', 'Agent'))
    const ts = processTimeSpan(ev)
    if (ts) head.append(ts)
    box.append(head)
    box.append(processRichBody(ev))
    return box
  }
  if (ev.category === 'tool') {
    const tool = ev.tool || { name: 'Tool', detail: '' }
    const status = tool.status || ''
    const detail = String(tool.detail || '')
    const extra = ev.text && ev.text !== detail ? ev.text : ''
    const bodyText = extra || (detail.includes('\n') ? detail : '')
    const stateGlyph = status === 'error' ? '✗' : status === 'ok' ? '✓' : status === 'running' ? '●' : '•'
    const line = el('span', 'ev-tool-line')
    line.append(el('span', 'ev-tool-state', stateGlyph))
    line.append(el('span', 'ev-tool-name', tool.name || 'Tool'))
    if (detail) line.append(el('span', 'ev-tool-detail', detail.split('\n')[0]))
    const ts = processTimeSpan(ev)
    if (ts) line.append(ts)
    if (!bodyText) {
      const card = el('div', 'ev ev-tool' + (status ? ' state-' + status : ''))
      card.append(line)
      return card
    }
    const node = el('details', 'ev ev-tool' + (status ? ' state-' + status : ''))
    node.dataset.openKey = ev.key + ':tool'
    if (status === 'running') node.open = true
    const sum = el('summary', 'ev-tool-summary')
    sum.append(line)
    node.append(sum)
    const pre = el('pre', 'tool-output')
    pre.textContent = bodyText
    node.append(pre)
    return node
  }
  if (ev.category === 'gate') {
    const box = el('div', 'ev ev-gate')
    const head = el('div', 'ev-head')
    head.append(el('span', 'ev-badge gate-badge', ev.label))
    const ts = processTimeSpan(ev)
    if (ts) head.append(ts)
    box.append(head)
    if (ev.text) {
      const body = el('div', 'ev-text')
      body.textContent = ev.text
      box.append(body)
    }
    return box
  }
  if (ev.category === 'result') {
    const box = el('div', 'ev ev-result tone-' + ev.tone)
    const head = el('div', 'ev-head')
    head.append(el('span', 'ev-badge', 'Result'))
    const usage = ev.usage || {}
    const total = Number(usage.totalTokens || usage.total_tokens || 0)
    const cost = Number(usage.costUsd || usage.cost_usd || 0)
    if (total || cost) {
      const bits = []
      if (total) bits.push(total >= 1000 ? (total / 1000).toFixed(1) + 'k tok' : total + ' tok')
      if (cost) bits.push('$' + cost.toFixed(4))
      head.append(el('span', 'ev-usage', bits.join(' · ')))
    }
    const ts = processTimeSpan(ev)
    if (ts) head.append(ts)
    box.append(head)
    if (ev.text) box.append(processRichBody(ev))
    return box
  }
  if (ev.category === 'error' || ev.category === 'stderr') {
    const full = String(ev.text || '')
    const lines = full.split('\n')
    const short = lines.length === 1 && full.length <= 160
    const row = el('span', 'ev-error-line')
    row.append(el('span', 'ev-badge', ev.category === 'error' ? 'Error' : 'stderr'))
    const firstLine = lines[0].slice(0, 160)
    if (firstLine) row.append(el('span', 'ev-error-preview', firstLine))
    const ts = processTimeSpan(ev)
    if (ts) row.append(ts)
    if (short) {
      const card = el('div', 'ev ev-error')
      card.append(row)
      return card
    }
    const node = el('details', 'ev ev-error')
    node.dataset.openKey = ev.key + ':error'
    if (ev.category === 'error') node.open = true
    const sum = el('summary', 'ev-error-summary')
    sum.append(row)
    node.append(sum)
    const pre = el('pre', 'tool-output')
    pre.textContent = full
    node.append(pre)
    return node
  }
  if (ev.category === 'system') {
    if (!ev.text) return null
    const row = el('div', 'ev ev-system')
    const ts = processTimeSpan(ev)
    if (ts) row.append(ts)
    row.append(el('span', '', ev.text))
    return row
  }
  const box = el('div', 'ev ev-event')
  const head = el('div', 'ev-head')
  head.append(el('span', 'ev-badge', ev.label))
  const ts = processTimeSpan(ev)
  if (ts) head.append(ts)
  box.append(head)
  if (ev.text) {
    const body = el('div', 'ev-text')
    body.textContent = ev.text
    box.append(body)
  }
  return box
}

function createProcessTurnNode(turn) {
  const section = el('section', 'process-turn')
  const head = el('div', 'turn-head')
  if (turn.number > 0) head.append(el('span', 'turn-number', 'Turn ' + turn.number))
  section.append(head)
  let any = false
  for (const ev of turn.events) {
    const node = processItemNode(ev)
    if (node) {
      section.append(node)
      any = true
    }
  }
  return any ? section : null
}

function renderProcessTimeline(lines, opts = {}) {
  const wrap = el('div', 'process-timeline')
  const turns = buildProcessTurns(lines, opts)
  let count = 0
  for (const turn of turns) {
    const node = createProcessTurnNode(turn)
    if (node) {
      wrap.append(node)
      count += 1
    }
  }
  if (!count) {
    const hasAny = (lines || []).length > 0
    wrap.append(el('div', 'process-empty', hasAny ? 'No events match the current filter.' : 'No output yet.'))
  }
  return wrap
}

function patchProcessView(container, lines, opts = {}) {
  if (!container) return false
  const turns = buildProcessTurns(lines, opts)
  const sig = JSON.stringify([
    opts.filter || 'all',
    opts.query || '',
    turns.map(t => [t.number, t.events.map(ev => ev.key)]),
  ])
  if (container._processSig === sig) return false
  const prevSig = container._processSig
  const nearBottom = prevSig === undefined
    ? true
    : (container.scrollHeight - container.scrollTop - container.clientHeight < 24)
  const prevTop = container.scrollTop || 0
  const openKeys = new Set()
  for (const node of container.querySelectorAll ? container.querySelectorAll('details[data-open-key]') : []) {
    if (node.open) openKeys.add(node.dataset.openKey)
  }
  const frag = renderProcessTimeline(lines, opts)
  if (container.querySelectorAll) {
    for (const node of frag.querySelectorAll ? frag.querySelectorAll('details[data-open-key]') : []) {
      const key = node.dataset.openKey
      if (key && openKeys.has(key)) node.open = true
      else if (key && key.endsWith(':tool') && opts.collapseTools === true) node.open = false
    }
  }
  container.replaceChildren(frag)
  container._processSig = sig
  if (nearBottom) container.scrollTop = container.scrollHeight
  else container.scrollTop = prevTop
  return true
}
