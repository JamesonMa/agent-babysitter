// Behaviour tests for the session process timeline renderer.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'

const here = dirname(fileURLToPath(import.meta.url))
const SRC = readFileSync(join(here, 'process_view.js'), 'utf-8')

class Node {
  constructor(tag, text) {
    this.tagName = tag
    this.children = []
    this.className = ''
    this.dataset = {}
    this._text = text || ''
    this.open = false
    this.scrollHeight = 100
    this.scrollTop = 0
    this.clientHeight = 100
  }
  append(...kids) { for (const k of kids) this.children.push(k) }
  set textContent(v) { this._text = String(v); this.children = [] }
  get textContent() {
    if (this.children.length) return this.children.map(c => c.textContent).join('')
    return this._text
  }
  replaceChildren(...kids) {
    this.children = []
    for (const k of kids) {
      if (k && k._fragment) this.children.push(...k.children)
      else if (k) this.children.push(k)
    }
  }
  querySelectorAll(sel) {
    const out = []
    const walk = n => {
      for (const c of n.children || []) {
        if (sel.includes('data-open-key') && c.dataset && c.dataset.openKey) out.push(c)
        walk(c)
      }
    }
    walk(this)
    return out
  }
}

function buildContext() {
  const sandbox = {
    console,
    el: (tag, cls, text) => {
      const n = new Node(tag, text)
      if (cls) n.className = cls
      return n
    },
    document: { createTextNode: text => new Node('#text', text) },
    shortTime: iso => (iso ? '12:00:00' : ''),
  }
  sandbox.globalThis = sandbox
  vm.runInNewContext(SRC + '\nthis.__api = { classifyProcessEvent, buildProcessTurns, filterProcessEvents, splitCodeFences, renderProcessTimeline, patchProcessView, PROCESS_FILTERS }', sandbox)
  return sandbox.__api
}

test('classifies raw provider events and legacy tool text', () => {
  const api = buildContext()
  assert.equal(api.classifyProcessEvent({ kind: 'item.completed', text: 'hello' }).category, 'assistant')
  const tool = api.classifyProcessEvent({
    kind: 'assistant', text: '', tool: { name: 'Bash', detail: 'ls -la', status: 'ok' },
  })
  assert.equal(tool.category, 'tool')
  assert.equal(tool.label, 'Bash')
  assert.equal(tool.tone, 'tool')
  const legacy = api.classifyProcessEvent({ kind: 'text', text: '[cmd] npm test' })
  assert.equal(legacy.category, 'tool')
  assert.equal(legacy.tool.name, 'command')
  const gate = api.classifyProcessEvent({ kind: 'approval_paused', text: 'approval apr_1 paused: risk' })
  assert.equal(gate.category, 'gate')
  assert.equal(gate.label, 'Approval paused')
})

test('groups events into turns and filters/searches them', () => {
  const api = buildContext()
  const lines = [
    { ts: '1', kind: 'prompt', category: 'prompt', turn: 1, text: 'fix the tests' },
    { ts: '2', kind: 'assistant', category: 'tool', turn: 1, text: '', tool: { name: 'Bash', detail: 'npm test', status: 'ok' } },
    { ts: '3', kind: 'assistant', category: 'assistant', turn: 1, text: 'All green' },
    { ts: '4', kind: 'prompt', category: 'prompt', turn: 2, text: 'commit it' },
  ]
  const turns = api.buildProcessTurns(lines)
  assert.equal(turns.length, 2)
  assert.equal(turns[0].events.length, 3)
  assert.equal(turns[0].events[1].category, 'tool')
  const tools = api.buildProcessTurns(lines, { filter: 'tools' })
  assert.equal(tools.length, 1)
  assert.equal(tools[0].events.length, 1)
  assert.equal(tools[0].events[0].label, 'Bash')
  const found = api.buildProcessTurns(lines, { query: 'npm test' })
  assert.equal(found[0].events.length, 1)
  assert.equal(api.buildProcessTurns(lines, { filter: 'errors' }).length, 0)
})

test('splits fenced code blocks from prose', () => {
  const api = buildContext()
  const segs = api.splitCodeFences('Look:\n```js\nconsole.log(1)\n```\nDone')
  assert.equal(JSON.stringify(segs.map(s => s.type)), JSON.stringify(['text', 'code', 'text']))
  assert.equal(segs[1].lang, 'js')
  assert.equal(segs[1].text, 'console.log(1)')
})

test('renders and patches the timeline preserving unchanged polls', () => {
  const api = buildContext()
  const container = new Node('div')
  const lines = [
    { ts: '1', kind: 'prompt', category: 'prompt', turn: 1, text: 'fix' },
    { ts: '2', kind: 'assistant', category: 'tool', turn: 1, text: '', tool: { name: 'Read', detail: 'a.py', status: 'ok' } },
    { ts: '3', kind: 'assistant', category: 'assistant', turn: 1, text: 'code:\n```py\nx=1\n```' },
    { ts: '35', kind: 'result', category: 'result', turn: 1, text: 'done', usage: { totalTokens: 1500, costUsd: 0.012 } },
    { ts: '4', kind: 'approval_paused', category: 'gate', text: 'approval paused' },
    { ts: '5', kind: 'error', category: 'error', text: 'boom' },
  ]
  assert.equal(api.patchProcessView(container, lines, { filter: 'all', query: '' }), true)
  const text = container.textContent
  assert.match(text, /Turn 1/)
  assert.match(text, /You/)
  assert.match(text, /Agent/)
  assert.match(text, /Read/)
  assert.match(text, /Approval paused/)
  assert.match(text, /boom/)
  assert.match(text, /1\.5k tok · \$0\.0120/)
  assert.equal(api.patchProcessView(container, lines, { filter: 'all', query: '' }), false)
  const filtered = new Node('div')
  api.patchProcessView(filtered, lines, { filter: 'tools', query: '' })
  assert.match(filtered.textContent, /Read/)
  assert.doesNotMatch(filtered.textContent, /boom/)
})
