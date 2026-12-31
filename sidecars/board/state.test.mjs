import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, mkdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { readState } from './state.mjs'
import * as stateModule from './state.mjs'
const _tmpDirs = []
function mkTmp(prefix) {
  const dir = mkdtempSync(join(tmpdir(), prefix))
  _tmpDirs.push(dir)
  return dir
}
process.on('exit', () => {
  for (const dir of _tmpDirs) {
    try { rmSync(dir, { recursive: true, force: true }) } catch {}
  }
})

test('reads sessions and approvals', async () => {
  const dir = mkTmp('baby-')
  mkdirSync(join(dir, 'logs'))
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_a: { id: 'ses_a', name: 'alpha', provider: 'claude', status: 'running',
      model: 'sonnet', cwd: 'C:/x', updated_at: '2026-12-06T00:00:00Z', turns: 2,
      exit_code: null, last_message: 'hi', error: null, pending_approval_id: null },
  }))
  writeFileSync(join(dir, 'approvals.json'), JSON.stringify({
    apr_1: { approval_id: 'apr_1', session_id: 'ses_a', status: 'pending',
      reason: 'Force push', payload: { prompt: 'git push --force', provider: 'claude', cwd: 'C:/x' },
      created_at: '2026-12-06T00:00:00Z' },
  }))
  const s = await readState(dir)
  assert.equal(s.sessions[0].name, 'alpha')
  assert.equal(s.approvals[0].reason, 'Force push')
  assert.equal(s.approvals[0].prompt, 'git push --force')
  assert.equal(s.approvals[0].approvalId, 'apr_1')
  assert.equal(s.counts.running, 1)
})

test('unicode names survive', async () => {
  const dir = mkTmp('baby-')
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_u: { id: 'ses_u', name: '分析器 🚀', provider: 'mock', status: 'completed' },
  }))
  assert.equal((await readState(dir)).sessions[0].name, '分析器 🚀')
})

test('missing and corrupt files give an empty board', async () => {
  const dir = mkTmp('baby-')
  assert.deepEqual((await readState(dir)).sessions, [])
  writeFileSync(join(dir, 'sessions.json'), '{not json')
  assert.deepEqual((await readState(dir)).sessions, [])
})

test('last message falls back to the log tail', async () => {
  const dir = mkTmp('baby-')
  mkdirSync(join(dir, 'logs'))
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_b: { id: 'ses_b', name: 'beta', provider: 'mock', status: 'completed', last_message: '' },
  }))
  writeFileSync(join(dir, 'logs', 'ses_b.jsonl'),
    JSON.stringify({ kind: 'assistant', text: 'fallback text' }) + '\n')
  assert.equal((await readState(dir)).sessions[0].lastMessage, 'fallback text')
})

test('session mode is exposed to the board', async () => {
  const dir = mkTmp('baby-')
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_m: { id: 'ses_m', provider: 'claude', status: 'running', mode: 'plan' },
  }))
  assert.equal((await readState(dir)).sessions[0].mode, 'plan')
})

test('log tail returns the last text events', async () => {
  const dir = mkTmp('baby-')
  mkdirSync(join(dir, 'logs'))
  const lines = [
    { ts: '1', kind: 'prompt', text: 'hello' },
    { ts: '2', kind: 'system', text: '' },
    { ts: '3', kind: 'assistant', text: 'working' },
    { ts: '4', kind: 'stderr', text: 'warn' },
  ]
  writeFileSync(join(dir, 'logs', 'ses_l.jsonl'),
    lines.map(line => JSON.stringify(line)).join('\n') + '\n')
  assert.equal(typeof stateModule.readLogLines, 'function', 'readLogLines is exported')
  const tail = stateModule.readLogLines(dir, 'ses_l', 3)
  assert.deepEqual(tail.map(line => line.kind), ['prompt', 'assistant', 'stderr'])
  assert.deepEqual(tail.map(line => line.text), ['hello', 'working', 'warn'])
})

test('a zero log tail returns nothing', async () => {
  const dir = mkTmp('baby-')
  mkdirSync(join(dir, 'logs'))
  writeFileSync(join(dir, 'logs', 'ses_z.jsonl'),
    JSON.stringify({ ts: '1', kind: 'assistant', text: 'only line' }) + '\n')
  assert.deepEqual(stateModule.readLogLines(dir, 'ses_z', 0), [])
})

test('exposes decidedAt and note on approvals', async () => {
  const dir = mkTmp('baby-')
  writeFileSync(join(dir, 'approvals.json'), JSON.stringify({
    apr_d: {
      approval_id: 'apr_d', session_id: 'ses_d', status: 'approved',
      reason: 'Risky reset', payload: { prompt: 'git reset --hard', provider: 'mock', cwd: 'C:/x' },
      created_at: '2026-12-06T00:00:00Z', decided_at: '2026-12-06T00:01:00Z',
      note: 'User approved',
    },
  }))
  const s = await readState(dir)
  assert.equal(s.approvals[0].decidedAt, '2026-12-06T00:01:00Z')
  assert.equal(s.approvals[0].note, 'User approved')
})

test('reconciles waiting_approval sessions whose approval is already decided', async () => {
  const dir = mkTmp('baby-')
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_1: {
      id: 'ses_1', provider: 'mock', status: 'waiting_approval',
      pending_approval_id: 'apr_1', error: 'Needs approval',
    },
    ses_2: {
      id: 'ses_2', provider: 'mock', status: 'waiting_approval',
      pending_approval_id: 'apr_2', error: 'Needs approval',
    },
  }))
  writeFileSync(join(dir, 'approvals.json'), JSON.stringify({
    apr_1: {
      approval_id: 'apr_1', session_id: 'ses_1', status: 'approved',
      reason: 'Risky', payload: { prompt: 'x' }, created_at: '2026-12-06T00:00:00Z',
    },
    apr_2: {
      approval_id: 'apr_2', session_id: 'ses_2', status: 'denied',
      reason: 'Risky', payload: { prompt: 'y' }, created_at: '2026-12-06T00:00:00Z',
    },
  }))
  const s = await readState(dir)
  const byId = new Map(s.sessions.map(r => [r.id, r]))
  assert.equal(byId.get('ses_1').status, 'queued')
  assert.equal(byId.get('ses_1').pendingApprovalId, null)
  assert.equal(byId.get('ses_1').error, null)
  assert.equal(byId.get('ses_2').status, 'stopped')
  assert.equal(byId.get('ses_2').pendingApprovalId, null)
  assert.equal(s.counts.waiting_approval ?? 0, 0)
  assert.equal(s.counts.queued, 1)
  assert.equal(s.counts.stopped, 1)
})
test('reads swarms with members, board posts and messages', async () => {
  const dir = mkTmp('baby-')
  writeFileSync(join(dir, 'swarms.json'), JSON.stringify({
    swarms: {
      swm_1: {
        id: 'swm_1', name: 'auth-refactor', director: 'claude',
        created_at: '2026-12-22T10:00:00Z', closed: false,
        turn_budget: 40, turns_used: 3,
        members: {
          fixer: { name: 'fixer', session_id: 'ses_1', role: 'implementer',
            provider: 'codex', model: 'gpt-6-luna', tier: 'cheap', status: 'live', resumable: true },
          scout: { name: 'scout', session_id: 'ses_2', role: 'researcher',
            provider: 'claude', model: 'deepseek-flash', tier: 'cheap', status: 'live', resumable: false },
        },
        board: [
          { id: 'post_1', author: 'scout', at: '2026-12-22T10:01:00Z', kind: 'post', text: 'found it' },
          { id: 'post_2', author: 'system', at: '2026-12-22T10:02:00Z', kind: 'system', text: 'fixer joined' },
        ],
        dms: [
          { id: 'dm_1', from: 'scout', to: 'director', at: '2026-12-22T10:03:00Z', text: 'need a human', read: false },
        ],
      },
    },
  }))
  const s = await readState(dir)
  assert.equal(s.swarms.length, 1)
  const swarm = s.swarms[0]
  assert.equal(swarm.name, 'auth-refactor')
  assert.equal(swarm.director, 'claude')
  assert.equal(swarm.members.length, 2)
  // Members are sorted by name so the board renders them in a stable order.
  assert.deepEqual(swarm.members.map(m => m.name), ['fixer', 'scout'])
  assert.equal(swarm.members[0].role, 'implementer')
  assert.equal(swarm.members[1].resumable, false)
  assert.equal(swarm.board.length, 2)
  assert.equal(swarm.board[0].text, 'found it')
  assert.equal(swarm.dms.length, 1)
  assert.equal(swarm.dms[0].to, 'director')
  assert.equal(swarm.dms[0].held, false)
  assert.equal(swarm.dms[0].refused, false)
  assert.equal(swarm.turnsUsed, 3)
  assert.equal(swarm.turnBudget, 40)
})

test('missing swarms.json degrades to an empty swarm list', async () => {
  const dir = mkTmp('baby-')
  const s = await readState(dir)
  assert.deepEqual(s.swarms, [])
})

test('mixed-precision timestamps sort chronologically', async () => {
  const dir = mkTmp('baby-')
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    older: { id: 'older', status: 'completed', updated_at: '2026-12-28T10:00:00+00:00' },
    newer: { id: 'newer', status: 'completed', updated_at: '2026-12-28T10:00:00.500000+00:00' },
  }))
  const s = await readState(dir)
  assert.deepEqual(s.sessions.map(r => r.id), ['newer', 'older'])
})

test('structured log events keep category, tool, turn, and log stamps', async () => {
  const dir = mkTmp('baby-')
  mkdirSync(join(dir, 'logs'))
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_p: { id: 'ses_p', provider: 'codex', status: 'running', updated_at: '2026-12-30T00:00:00Z' },
  }))
  const lines = [
    { ts: '1', kind: 'prompt', category: 'prompt', turn: 1, text: 'fix it' },
    { ts: '2', kind: 'item.completed', category: 'tool', turn: 1, text: '', tool: { name: 'command', detail: 'npm test', status: 'ok' } },
    { ts: '3', kind: 'assistant', category: 'assistant', turn: 1, text: 'done' },
  ]
  writeFileSync(join(dir, 'logs', 'ses_p.jsonl'), lines.map(l => JSON.stringify(l)).join('\n') + '\n')
  const log = stateModule.readLogLines(dir, 'ses_p', 10)
  assert.equal(log[1].category, 'tool')
  assert.equal(log[1].tool.name, 'command')
  assert.equal(log[1].tool.detail, 'npm test')
  assert.equal(log[1].turn, 1)
  assert.equal(log[2].category, 'assistant')
  const s = await readState(dir)
  assert.ok(s.logSizes.ses_p, 'state carries a log change stamp')
  assert.equal(s.sessions[0].phase, 'Responding')
})

test('exposes session usage to the board', async () => {
  const dir = mkTmp('baby-')
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_u: {
      id: 'ses_u', provider: 'claude', status: 'completed',
      usage: { input_tokens: 100, output_tokens: 20, cache_read_tokens: 5, cost_usd: 0.004 },
    },
  }))
  const s = await readState(dir)
  assert.deepEqual(s.sessions[0].usage, {
    inputTokens: 100, outputTokens: 20, cacheReadTokens: 5, cacheWriteTokens: 0,
    totalTokens: 125, costUsd: 0.004,
  })
})
