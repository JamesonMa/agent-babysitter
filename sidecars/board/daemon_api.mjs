// Client for the babysitter daemon's user path (/user/<action>).
// The panel acts as the user, so these calls skip the risky-prompt gate.
import { existsSync, readFileSync, unlinkSync } from 'node:fs'
import { spawn } from 'node:child_process'
import { request } from 'node:http'
import { join } from 'node:path'

export function readDaemonInfo(stateDir) {
  try {
    const info = JSON.parse(readFileSync(join(stateDir, 'daemon.json'), 'utf-8'))
    if (!info || !info.port || !info.token) return null
    return info
  } catch {
    return null
  }
}

export function postJson(port, path, body, token, timeoutMs = 15000) {
  return new Promise((resolve, reject) => {
    const data = JSON.stringify(body ?? {})
    const req = request(
      {
        host: '127.0.0.1',
        port,
        path,
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Content-Length': Buffer.byteLength(data),
          Authorization: `Bearer ${token}`,
        },
      },
      res => {
        let out = ''
        res.setEncoding('utf-8')
        res.on('data', chunk => { out += chunk })
        res.on('end', () => {
          let parsed
          try {
            parsed = out ? JSON.parse(out) : {}
          } catch (err) {
            reject(new Error(`the babysitter daemon answered with invalid JSON: ${err.message}`))
            return
          }
          if (res.statusCode >= 400) {
            reject(new Error(parsed && parsed.error ? parsed.error : `HTTP ${res.statusCode}`))
            return
          }
          resolve(parsed)
        })
      },
    )
    req.setTimeout(timeoutMs, () => req.destroy(new Error('the babysitter daemon did not answer')))
    req.on('error', reject)
    req.write(data)
    req.end()
  })
}

export async function userAction(stateDir, action, args, { timeoutMs } = {}) {
  const info = readDaemonInfo(stateDir)
  if (!info) throw new Error('the babysitter daemon is not running')
  return postJson(info.port, `/user/${encodeURIComponent(action)}`, args ?? {}, info.token, timeoutMs)
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms))
}

export async function ensureDaemon(stateDir, { serverDir, python, timeoutMs = 15000 } = {}) {
  const existing = readDaemonInfo(stateDir)
  if (existing) return existing

  const py = python || process.env.BABYSITTER_PYTHON || 'python'
  const dir = serverDir || process.env.BABYSITTER_SERVER_DIR
  if (!dir) throw new Error('BABYSITTER_SERVER_DIR is not set')
  const script = join(dir, 'daemon.py')
  if (!existsSync(script)) throw new Error(`the babysitter daemon script is missing: ${script}`)

  let spawnError = null
  let exitedEarly = null
  let child
  try {
    child = spawn(py, [script, '--state-dir', stateDir], {
      detached: true,
      stdio: 'ignore',
      windowsHide: true,
    })
  } catch (err) {
    throw new Error(`Cannot start the babysitter daemon: ${py} (${err.message})`)
  }
  child.once('error', err => { spawnError = err })
  child.once('exit', code => { if (code !== 0) exitedEarly = code })
  child.unref()

  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const info = readDaemonInfo(stateDir)
    if (info) return info
    if (spawnError) {
      throw new Error(`Cannot start the babysitter daemon: ${py} (${spawnError.message})`)
    }
    if (exitedEarly !== null) {
      throw new Error(`the babysitter daemon exited immediately (code ${exitedEarly})`)
    }
    await sleep(200)
  }
  throw new Error('the babysitter daemon did not start')
}

// User actions start the daemon when it is down and recover from a stale
// daemon.json by clearing it and starting a fresh daemon once. A timeout is
// NOT treated as stale: the daemon may simply be busy, and replacing it would
// orphan the work it owns.
export async function performAction(stateDir, action, args, opts = {}) {
  try {
    return await userAction(stateDir, action, args, opts)
  } catch (err) {
    // Retry only when the request clearly never reached a daemon. A reset or
    // host error can arrive after the daemon accepted a send/DM action, and
    // replaying it would duplicate prompts or wake-ups.
    const lostConnection =
      err && ['ECONNREFUSED', 'ENOENT'].includes(err.code)
    const notRunning = err && /daemon is not running/i.test(err.message || '')
    if (!lostConnection && !notRunning) throw err

    if (readDaemonInfo(stateDir)) {
      try { unlinkSync(join(stateDir, 'daemon.json')) } catch { /* ignore */ }
    }
    const started = await ensureDaemon(stateDir, opts)
    return postJson(started.port, `/user/${encodeURIComponent(action)}`, args ?? {}, started.token, opts.timeoutMs)
  }
}
