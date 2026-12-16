import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, mkdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { readState } from './state.mjs'

test('exposes provider catalog, update status, and version', async () => {
  const root = mkdtempSync(join(tmpdir(), 'baby-v2-'))
  const stateDir = join(root, 'state')
  mkdirSync(stateDir, { recursive: true })
  writeFileSync(join(root, 'VERSION'), '2.0.0\n')
  writeFileSync(join(stateDir, 'providers.json'), JSON.stringify({
    providers: [
      { name: 'kimi', display_name: 'Kimi Code', modes: ['default', 'plan', 'auto'], default_mode: 'auto', mode_flags: { default: [], plan: ['--plan'], auto: ['--auto'] } },
    ],
  }))
  writeFileSync(join(stateDir, 'update_status.json'), JSON.stringify({
    current_version: '1.0.0', latest_version: '2.0.0', available: true, channel: 'stable',
  }))
  const s = await readState(stateDir)
  assert.equal(s.providers.length, 1)
  assert.equal(s.providers[0].name, 'kimi')
  assert.equal(s.update.latest_version, '2.0.0')
  assert.equal(s.update.available, true)
  assert.equal(s.version, '2.0.0')
})

test('session rows expose director', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'baby-v2-'))
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_d: { id: 'ses_d', provider: 'mock', status: 'running', director: 'claude' },
  }))
  const s = await readState(dir)
  assert.equal(s.sessions[0].director, 'claude')
})

test('session rows expose tier, backend, finishedAt', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'baby-v2-'))
  writeFileSync(join(dir, 'sessions.json'), JSON.stringify({
    ses_1: {
      id: 'ses_1', name: 'worker', provider: 'claude', status: 'completed', model: 'deepseek-flash',
      tier: 'cheap', backend: 'deepseek', finished_at: '2026-12-15T00:00:00Z', acknowledged: false,
    },
  }))
  const s = await readState(dir)
  assert.equal(s.sessions[0].tier, 'cheap')
  assert.equal(s.sessions[0].backend, 'deepseek')
  assert.equal(s.sessions[0].finishedAt, '2026-12-15T00:00:00Z')
})

test('missing providers/update files degrade gracefully', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'baby-v2-'))
  const s = await readState(dir)
  assert.deepEqual(s.providers, [])
  assert.equal(s.update, null)
  assert.equal(s.version, '')
})
