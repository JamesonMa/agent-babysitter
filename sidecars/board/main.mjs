// Background Agents sidecar: live board over the babysitter's state, with
// approve / deny / stop / send / set-mode actions forwarded to the daemon's
// user path (the user has already decided, so the risky-prompt gate is skipped).
import { SidecarApp, Response } from 'sidecar_sdk'
import { existsSync, readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { readState, readLogLines } from './state.mjs'
import { performAction } from './daemon_api.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const pluginRoot = join(here, '..', '..')

const STATE_DIR = process.env.BABYSITTER_STATE_DIR || (existsSync(join(pluginRoot, '.git')) ? join(pluginRoot, 'state') : join(homedir(), '.agent-babysitter', 'state'))
const SERVER_DIR = process.env.BABYSITTER_SERVER_DIR || join(pluginRoot, 'server')

function resolvePython() {
  if (process.env.BABYSITTER_PYTHON) return process.env.BABYSITTER_PYTHON
  try {
    const data = JSON.parse(readFileSync(join(STATE_DIR, 'python.json'), 'utf-8'))
    if (data && typeof data.python === 'string' && data.python) return data.python
  } catch {
    // fall through to PATH default
  }
  return process.platform === 'win32' ? 'python' : 'python3'
}

const PYTHON = resolvePython()

const ACTIONS = new Set([
  'stop', 'send', 'set_mode', 'decide', 'update_apply', 'update_check',
  'swarm_list', 'swarm_status', 'swarm_board', 'swarm_inbox',
  'swarm_board_post', 'swarm_dm', 'swarm_stop',
])

const NO_STORE = { 'Cache-Control': 'no-store' }

function jsonResponse(payload) {
  return new Response(JSON.stringify(payload), {
    contentType: 'application/json',
    headers: NO_STORE,
  })
}

function filePage(name, contentType) {
  return () => {
    try {
      const body = readFileSync(join(here, name), 'utf-8')
      // The SDK serves .js as JavaScript but everything else as text/html;
      // a stylesheet must carry text/css or the browser refuses to apply it.
      return new Response(body, { contentType, headers: NO_STORE })
    } catch (err) {
      return `<pre>sidecar file missing: ${name}\n${err.message}</pre>`
    }
  }
}

const app = new SidecarApp()
app.page('/', filePage('index.html', 'text/html; charset=utf-8'))
app.page('/app.js', filePage('app.js', 'application/javascript; charset=utf-8'))
app.page('/swarm_panel.js', filePage('swarm_panel.js', 'application/javascript; charset=utf-8'))
app.page('/process_view.js', filePage('process_view.js', 'application/javascript; charset=utf-8'))
app.page('/styles.css', filePage('styles.css', 'text/css; charset=utf-8'))

app.api('/api/state', async () => jsonResponse(await readState(STATE_DIR)), 'GET')

app.api('/api/logs', data => {
  const id = String(data.session || '').replace(/[^A-Za-z0-9_-]/g, '')
  if (!id) return jsonResponse({ lines: [] })
  const tail = Math.min(500, Math.max(1, Number.parseInt(data.tail, 10) || 60))
  return jsonResponse({ lines: readLogLines(STATE_DIR, id, tail) })
}, 'GET')

app.api('/api/action', async data => {
  const { action, ...args } = data || {}
  if (!ACTIONS.has(action)) {
    return { ok: false, error: `unknown action: ${action || '(none)'}` }
  }
  try {
    if (action === 'update_apply' || action === 'update_check') {
      const sub = action === 'update_apply' ? 'apply' : 'check'
      // Allowlist update args from the browser; never forward arbitrary fields.
      const safeArgs = { action: sub }
      if (typeof args.channel === 'string' && ['stable', 'beta'].includes(args.channel)) {
        safeArgs.channel = args.channel
      }
      return await performAction(
        STATE_DIR,
        'update',
        safeArgs,
        { serverDir: SERVER_DIR, python: PYTHON, timeoutMs: 120000 },
      )
    }
    return await performAction(STATE_DIR, action, args, { serverDir: SERVER_DIR, python: PYTHON })
  } catch (err) {
    return { ok: false, error: err.message }
  }
}, 'POST')

await app.run()
