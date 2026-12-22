// Behavioural tests for the board's Swarm tab.
//
// app.js is a browser script, so the two swarm render functions are lifted out
// and run against a tiny DOM shim. That keeps the test honest about the two
// behaviours that are easy to break: a poll must not steal the caret from
// somebody typing, and a draft must never be sent to a different swarm.

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const APP = readFileSync(join(here, 'app.js'), 'utf-8')

// --- a DOM shim just big enough for the swarm panel ----------------------

class ClassList {
  constructor(node) { this.node = node; this.set = new Set() }
  add(...names) { for (const n of names) this.set.add(n) }
  remove(...names) { for (const n of names) this.set.delete(n) }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : !!force
    if (on) this.set.add(name); else this.set.delete(name)
    return on
  }
  contains(name) { return this.set.has(name) }
}

class Node {
  constructor(tag) {
    this.tagName = tag
    this.children = []
    this.className = ''
    this.dataset = {}
    this._text = ''
    this.classList = new ClassList(this)
    this.focused = false
    this.onclick = null
    this.oninput = null
    this.onkeydown = null
    this.attributes = {}
    this.value = ''
    this.placeholder = ''
    this.type = ''
    this.autocomplete = ''
    this.id = ''
  }
  appendChild(child) { this.children.push(child); return child }
  append(...kids) { for (const k of kids) this.appendChild(k) }
  set textContent(v) { this._text = v; this.children = [] }
  get textContent() {
    if (this.children.length) return this.children.map(c => c.textContent).join('')
    return this._text
  }
  querySelector(sel) {
    // Supports class selectors, including compound ones like `.btn.primary`.
    const wants = sel.replace(/^\./, '').split('.').filter(Boolean)
    const walk = node => {
      for (const child of node.children) {
        const classes = child.className ? child.className.split(/\s+/) : []
        if (wants.length && wants.every(w => classes.includes(w))) return child
        const hit = walk(child)
        if (hit) return hit
      }
      return null
    }
    return walk(this)
  }
  focus() { doc.activeElement = this; this.focused = true }
}

const doc = {
  activeElement: null,
  byId: {},
}

function makeDoc() {
  doc.activeElement = null
  doc.byId = {}
  const root = new Node('body')
  for (const id of ['swarm-body', 'swarm-composer', 'swarm-panel', 'list', 'filters', 'n-swarm', 'empty']) {
    const node = new Node('div')
    node.id = id
    doc.byId[id] = node
    root.appendChild(node)
  }
  doc.root = root
  return root
}

// --- lift the swarm functions out of app.js -------------------------------

function extract(name) {
  // Keep an `async` prefix: `async function foo(` contains `function foo(`.
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(APP)
  if (!match) throw new Error(`could not find ${name} in app.js`)
  const start = match.index
  let depth = 0
  let i = APP.indexOf('{', start + match[0].length - 1)
  for (; i < APP.length; i++) {
    if (APP[i] === '{') depth++
    else if (APP[i] === '}') {
      depth--
      if (depth === 0) return APP.slice(start, i + 1)
    }
  }
  throw new Error(`unbalanced braces in ${name}`)
}

async function buildPanel(state) {
  const el = (tag, cls, text) => {
    const node = new Node(tag)
    if (cls) node.className = cls
    if (text !== undefined) node.textContent = text
    return node
  }
  const button = (label, cls, onClick) => {
    const node = new Node('button')
    node.className = 'btn ' + (cls || '')
    node.textContent = label
    node.onclick = onClick
    return node
  }
  const $ = sel => doc.byId[sel.replace(/^#/, '')] || null
  const setText = (node, text) => { if (node) node.textContent = String(text) }
  const shortTime = () => '00:00:00'
  const toast = () => {}
  const postAction = async () => ({ ok: true, data: { summary: 'sent' } })

  const src = [
    extract('currentSwarm'),
    extract('renderSwarmComposer'),
    extract('renderSwarmPanel'),
    extract('submitSwarmMessage'),
  ].join('\n')

  // submitSwarmMessage is async, so the lifted code needs an async wrapper.
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
  const fn = new AsyncFunction(
    'state', 'el', 'button', '$', 'setText', 'shortTime', 'toast', 'postAction', 'doc',
    src + '\nreturn { currentSwarm, renderSwarmComposer, renderSwarmPanel, submitSwarmMessage }',
  )
  return await fn(state, el, button, $, setText, shortTime, toast, postAction, doc)
}

function makeState() {
  return {
    swarms: [
      {
        swarmId: 'swm_1', name: 'alpha', director: 'claude', closed: false,
        members: [
          { name: 'scout', role: 'researcher', provider: 'claude', status: 'live', resumable: true },
          { name: 'fixer', role: 'implementer', provider: 'codex', status: 'live', resumable: true },
        ],
        board: [{ id: 'p1', author: 'scout', at: '2026-12-22T10:00:00Z', kind: 'post', text: 'hello' }],
        dms: [], turnsUsed: 1, turnBudget: 40,
      },
      {
        swarmId: 'swm_2', name: 'beta', director: 'claude', closed: false,
        members: [
          { name: 'reviewer', role: 'reviewer', provider: 'claude', status: 'live', resumable: true },
        ],
        board: [], dms: [], turnsUsed: 0, turnBudget: 40,
      },
    ],
    selectedSwarm: 'swm_1',
    swarmDraft: '',
    swarmDraftSwarm: null,
    swarmDmTarget: '',
    swarmFocusComposer: false,
    swarmInput: null,
    swarmSendBtn: null,
    swarmCancelBtn: null,
    swarmLabel: null,
  }
}

test('the composer survives a poll without losing the caret', async () => {
  makeDoc()
  const state = makeState()
  const panel = await buildPanel(state)

  panel.renderSwarmPanel()
  const input = state.swarmInput
  assert.ok(input, 'the composer input was created')
  input.focus()
  assert.equal(doc.activeElement, input)

  // The user types.
  input.oninput({ target: { value: 'half-written note' } })
  assert.equal(state.swarmDraft, 'half-written note')

  // A poll rebuilds the panel.
  panel.renderSwarmPanel()
  assert.equal(state.swarmInput, input, 'the input element is reused, not recreated')
  assert.equal(state.swarmInput.value, 'half-written note', 'the draft survives')
  assert.equal(doc.activeElement, input, 'focus is not stolen by the poll')
})

test('a draft is bound to its swarm and cleared when the swarm changes', async () => {
  makeDoc()
  const state = makeState()
  const panel = await buildPanel(state)

  panel.renderSwarmPanel()
  state.swarmInput.oninput({ target: { value: 'note for alpha' } })
  state.swarmDmTarget = 'fixer'
  state.swarmFocusComposer = true
  panel.renderSwarmPanel()
  assert.equal(state.swarmDraftSwarm, 'swm_1')

  // The user picks the other swarm.
  state.selectedSwarm = 'swm_2'
  panel.renderSwarmPanel()
  assert.equal(state.swarmDraft, '', 'the draft does not follow to another swarm')
  assert.equal(state.swarmDmTarget, '', 'the DM target does not follow either')
})

test('entering DM mode focuses the composer', async () => {
  makeDoc()
  const state = makeState()
  const panel = await buildPanel(state)

  panel.renderSwarmPanel()
  state.swarmDmTarget = 'fixer'
  state.swarmFocusComposer = true
  panel.renderSwarmPanel()
  assert.equal(doc.activeElement, state.swarmInput)
  assert.equal(state.swarmFocusComposer, false, 'the focus request is one-shot')
})

test('the panel renders the members and the board', async () => {
  makeDoc()
  const state = makeState()
  const panel = await buildPanel(state)

  panel.renderSwarmPanel()
  const body = doc.byId['swarm-body']
  const text = body.textContent
  assert.match(text, /scout/)
  assert.match(text, /fixer/)
  assert.match(text, /hello/)
})

test('held and refused DMs are never shown as delivered', async () => {
  makeDoc()
  const state = makeState()
  state.swarms[0].dms = [
    { from: 'scout', to: 'director', at: '2026-12-22T10:00:00Z', text: 'visible note', held: false, refused: false },
    { from: 'scout', to: 'director', at: '2026-12-22T10:01:00Z', text: 'held risky message', held: true, refused: false },
    { from: 'scout', to: 'director', at: '2026-12-22T10:02:00Z', text: 'refused risky message', held: true, refused: true },
  ]
  const panel = await buildPanel(state)

  panel.renderSwarmPanel()
  const text = doc.byId['swarm-body'].textContent
  assert.match(text, /visible note/)
  assert.doesNotMatch(text, /held risky message/)
  assert.doesNotMatch(text, /refused risky message/)
})

test('the composer is disabled and safe to submit with no swarm', async () => {
  makeDoc()
  const state = makeState()
  state.swarms = []
  const panel = await buildPanel(state)

  panel.renderSwarmPanel()
  assert.equal(state.swarmInput.disabled, true)
  assert.equal(doc.byId['swarm-composer'].querySelector('.primary').disabled, true)
  state.swarmDraft = 'hello'
  await assert.doesNotReject(() => panel.submitSwarmMessage(null))
})

test('the composer is disabled for a closed swarm', async () => {
  makeDoc()
  const state = makeState()
  state.swarms[0].closed = true
  const panel = await buildPanel(state)

  panel.renderSwarmPanel()
  assert.equal(state.swarmInput.disabled, true)
  assert.equal(doc.byId['swarm-composer'].querySelector('.primary').disabled, true)
  state.swarmDraft = 'too late'
  await assert.doesNotReject(() => panel.submitSwarmMessage(state.swarms[0]))
})
