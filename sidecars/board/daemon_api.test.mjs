import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { once } from 'node:events'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import * as api from './daemon_api.mjs'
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

async function fakeDaemon(reply, status = 200) {
  const calls = []
  const server = createServer((req, res) => {
    let body = ''
    req.on('data', chunk => { body += chunk })
    req.on('end', () => {
      calls.push({ method: req.method, url: req.url, auth: req.headers.authorization, body })
      res.writeHead(status, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify(reply(req.url, body)))
    })
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return { server, port: server.address().port, calls }
}

test('postJson sends the bearer token and returns the response', async () => {
  const d = await fakeDaemon(() => ({ ok: true, data: { hello: 'world' } }))
  const out = await api.postJson(d.port, '/rpc', { tool: 'x' }, 'tok')
  assert.deepEqual(out, { ok: true, data: { hello: 'world' } })
  assert.equal(d.calls[0].method, 'POST')
  assert.equal(d.calls[0].auth, 'Bearer tok')
  d.server.close()
})

test('userAction posts to /user/<action> on the daemon in daemon.json', async () => {
  const d = await fakeDaemon(() => ({ ok: true, data: { summary: 'Stopped 1 session' } }))
  const dir = mkTmp('baby-api-')
  writeFileSync(join(dir, 'daemon.json'), JSON.stringify({ port: d.port, token: 'secret', pid: 1 }))

  const out = await api.userAction(dir, 'stop', { session_id: 'ses_x' })

  assert.equal(out.ok, true)
  assert.equal(d.calls[0].url, '/user/stop')
  assert.equal(d.calls[0].auth, 'Bearer secret')
  assert.deepEqual(JSON.parse(d.calls[0].body), { session_id: 'ses_x' })
  d.server.close()
})

test('userAction explains a missing daemon', async () => {
  const dir = mkTmp('baby-api-')
  await assert.rejects(() => api.userAction(dir, 'stop', { session_id: 'x' }), /daemon/i)
})

test('postJson rejects an HTTP error with the daemon error text', async t => {
  const d = await fakeDaemon(() => ({ error: 'unauthorized' }), 401)
  t.after(() => d.server.close())
  await assert.rejects(() => api.postJson(d.port, '/user/stop', {}, 'bad-token'), /unauthorized/)
})

test('postJson reports a daemon that never answers', async t => {
  const server = createServer(() => { /* never respond */ })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => {
    server.closeAllConnections?.()
    server.close()
  })
  await assert.rejects(
    () => api.postJson(server.address().port, '/user/stop', {}, 't', 50),
    /did not answer/,
  )
})