// Swarm tab: conversations with named agents, presence, board, and team DMs.
// Loaded before app.js; uses its state and helpers at call time.

// --- swarms --------------------------------------------------------------

// Rich message body when process_view.js is loaded (browser); plain text in
// the small test harness where only this file's functions are lifted.
function swarmRichText(text, cls, openKey) {
  const value = String(text || '')
  if (typeof appendRichText !== 'function' || typeof document === 'undefined'
    || typeof document.createTextNode !== 'function') {
    return el('div', cls, value)
  }
  if (typeof processIsLong === 'function' && processIsLong(value)) {
    const details = el('details', 'long-block ' + cls)
    details.dataset.openKey = openKey || ''
    details.append(el('summary', 'long-summary', 'Show full message'))
    const body = el('div', 'long-body rich')
    appendRichText(body, value)
    details.append(body)
    return details
  }
  const node = el('div', cls, '')
  appendRichText(node, value)
  return node
}

function currentSwarm() {
  if (!state.swarms.length) return null
  return state.swarms.find(s => s.swarmId === state.selectedSwarm) || state.swarms[0]
}

// What a member is doing right now, from its session's status.
function swarmPresence(mem) {
  const session = mem.sessionId ? (state.sessions || []).find(s => s.id === mem.sessionId) : null
  if (session) {
    if (session.status === 'live') return 'available'
    if (session.status === 'waiting_approval') return 'waiting for approval'
    if (session.status === 'running' || session.status === 'queued') return 'busy'
    return 'offline'
  }
  if (!mem.sessionId && mem.status === 'live') return 'available'
  return 'offline'
}

// Visible messages between the owner (director) and one member, oldest first.
// A member's turn result is posted to the board, so those posts count as its
// replies too (unless the same text was already sent as a DM).
function swarmThreadMessages(swarm, member) {
  const dms = (swarm.dms || [])
    .filter(d => !d.held && !d.refused
      && ((d.from === 'director' && d.to === member) || (d.from === member && d.to === 'director')))
  const dmTexts = new Set(dms.filter(d => d.from === member).map(d => d.text))
  const board = (swarm.board || [])
    .filter(p => p.author === member && p.kind !== 'system' && !dmTexts.has(p.text))
    .map(p => ({ id: p.id, from: member, to: 'director', at: p.at, text: p.text, read: true }))
  return dms.concat(board).sort((a, b) => (Date.parse(a.at || '') || 0) - (Date.parse(b.at || '') || 0))
}

// Visible messages between two workers, oldest first.
function swarmAgentDms(swarm) {
  return (swarm.dms || [])
    .filter(d => !d.held && !d.refused && d.from !== 'director' && d.to !== 'director')
    .sort((a, b) => (Date.parse(a.at || '') || 0) - (Date.parse(b.at || '') || 0))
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
  const closed = Boolean(swarm && swarm.closed)
  const disabled = !swarm || closed
  // A draft belongs to the swarm it was written for: never carry it to a
  // different swarm, where it could be sent to the wrong peer.
  if (swarm && state.swarmDraftSwarm && state.swarmDraftSwarm !== swarm.swarmId) {
    state.swarmDraft = ''
    state.swarmDmTarget = ''
    if (state.swarmInput) state.swarmInput.value = ''
  }
  if (swarm && state.swarmDraftSwarm !== swarm.swarmId) state.swarmDraftSwarm = swarm.swarmId
  const target = swarm ? state.swarmDmTarget : ''
  if (state.swarmLabel) {
    setText(
      state.swarmLabel,
      !swarm
        ? 'No swarm yet — nothing to post to.'
        : closed
          ? 'This swarm is closed.'
          : target
            ? 'Message ' + target + ' — it will wake them for a reply.'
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
    setText(state.swarmSendBtn, target ? 'Send' : 'Post')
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
  // The active swarm can change under us when a newer swarm appears and no
  // explicit pick is set. Re-bind the draft state before rendering members so
  // a click on the new swarm's member is not discarded as a stale-swarm draft.
  if (state.swarmDraftSwarm && state.swarmDraftSwarm !== swarm.swarmId) {
    state.swarmDraft = ''
    state.swarmDmTarget = ''
    if (state.swarmInput) state.swarmInput.value = ''
  }
  if (state.swarmDraftSwarm !== swarm.swarmId) state.swarmDraftSwarm = swarm.swarmId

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

  // Members: click a name to open the conversation with that agent.
  const members = el('div', 'swarm-members')
  for (const mem of swarm.members) {
    const presence = swarmPresence(mem)
    const card = el('div', 'swarm-member' + (state.swarmDmTarget === mem.name ? ' selected' : ''))
    card.dataset.presence = presence
    const openBtn = button(mem.name, 'swarm-member-name', () => {
      state.swarmDmTarget = mem.name
      state.swarmFocusComposer = true
      render()
    })
    openBtn.title = 'Open the conversation with ' + mem.name
    card.append(openBtn)
    if (mem.role) card.append(el('span', 'swarm-member-role', mem.role))
    const badge = el('span', 'provider-badge')
    badge.dataset.provider = mem.provider
    badge.textContent = mem.provider || '?'
    card.append(badge)
    card.append(el('span', 'swarm-presence', presence))
    if (!mem.resumable) {
      card.append(el('span', 'swarm-flag', 'no resume — fresh context each turn'))
    }
    members.append(card)
  }
  host.append(members)

  renderSwarmComposer(swarm)

  // The selected agent's conversation with the owner: both sides, oldest first.
  const selected = swarm.members.find(m => m.name === state.swarmDmTarget)
  if (selected) {
    const thread = el('div', 'swarm-thread')
    thread.append(el('h3', 'swarm-h', 'Conversation with ' + selected.name))
    const messages = swarmThreadMessages(swarm, selected.name)
    if (!messages.length) {
      thread.append(el('div', 'swarm-empty', 'No messages yet. Say something below.'))
    }
    for (const msg of messages) {
      const outgoing = msg.from === 'director'
      const line = el('div', 'swarm-msg ' + (outgoing ? 'out' : 'in'))
      const head = el('div', 'swarm-post-head')
      head.append(el('span', 'swarm-msg-author', outgoing ? 'You' : msg.from))
      head.append(el('span', 'swarm-post-time', shortTime(msg.at)))
      if (outgoing && !msg.read) head.append(el('span', 'swarm-pending', 'queued'))
      line.append(head)
      line.append(swarmRichText(msg.text, 'swarm-post-text', 'dm:' + (msg.id || msg.at)))
      thread.append(line)
    }
    const last = messages[messages.length - 1]
    const presence = swarmPresence(selected)
    if (presence === 'waiting for approval') {
      thread.append(el('div', 'swarm-working', selected.name + ' is waiting for your approval.'))
    } else if (presence === 'busy' || (last && last.from === 'director' && !last.read && presence !== 'offline')) {
      thread.append(el('div', 'swarm-working', selected.name + ' is working on it…'))
    } else if (last && last.from === 'director' && !last.read) {
      thread.append(el('div', 'swarm-working', selected.name + ' is offline — this message was not delivered.'))
    }
    host.append(thread)
  }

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
    line.append(swarmRichText(post.text, 'swarm-post-text', 'post:' + (post.id || post.at)))
    board.append(line)
  }
  host.append(board)

  // Agent-to-agent DMs, so the owner can watch the workers talk to each other.
  const agentDms = swarmAgentDms(swarm)
  if (agentDms.length) {
    const team = el('div', 'swarm-dms')
    team.append(el('h3', 'swarm-h', 'Agent-to-agent'))
    for (const msg of agentDms) {
      const line = el('div', 'swarm-post')
      const head = el('div', 'swarm-post-head')
      head.append(el('span', 'swarm-post-author', msg.from + ' → ' + msg.to))
      head.append(el('span', 'swarm-post-time', shortTime(msg.at)))
      line.append(head)
      line.append(swarmRichText(msg.text, 'swarm-post-text', 'dm:' + (msg.id || msg.at)))
      team.append(line)
    }
    host.append(team)
  }

  // Inbox overview when no conversation is open. Held (awaiting approval) and
  // refused messages must not show up as delivered.
  if (!selected) {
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
      line.append(swarmRichText(msg.text, 'swarm-post-text', 'dm:' + (msg.id || msg.at)))
      dms.append(line)
    }
    host.append(dms)
  }
}

async function submitSwarmMessage(swarm) {
  const text = String(state.swarmDraft || '').trim()
  if (!text || !swarm || swarm.closed || state.swarmSending) return
  state.swarmSending = true
  const target = state.swarmDmTarget
  const swarmId = swarm.swarmId
  const payload = target
    ? { action: 'swarm_dm', swarm_id: swarmId, to: target, text }
    : { action: 'swarm_board_post', swarm_id: swarmId, text }
  try {
    const res = await postAction(payload)
    if (!res || res.ok === false || res.error) {
      throw new Error((res && res.error) || 'the action failed')
    }
    // Show the sent message or board note right away; the next poll replaces
    // it with the daemon's copy.
    const liveSwarm = state.swarms.find(s => s.swarmId === swarmId) || swarm
    const sent = res.data && res.data.message
    if (sent && sent.id) {
      liveSwarm.dms = liveSwarm.dms || []
      if (!liveSwarm.dms.some(m => m.id === sent.id)) liveSwarm.dms.push(sent)
    }
    const posted = res.data && res.data.post
    if (posted && posted.id) {
      liveSwarm.board = liveSwarm.board || []
      if (!liveSwarm.board.some(p => p.id === posted.id)) liveSwarm.board.push(posted)
    }
    // Clear the draft only after it was accepted and only if it still is the
    // text that was sent: a newer draft typed during the request survives.
    if (
      state.swarmDraft === text
      && (state.swarmDraftSwarm === swarmId || !state.swarmDraftSwarm)
    ) {
      state.swarmDraft = ''
      if (state.swarmInput) state.swarmInput.value = ''
    }
    const summary = res.data && res.data.summary
    if (summary) toast(summary, 'good')
  } catch (err) {
    toast((err && err.message) || 'the action failed', 'bad')
  } finally {
    state.swarmSending = false
  }
  render()
}
