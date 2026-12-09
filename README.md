# Agent Babysitter

Headless multi-session orchestrator plugin for **Claude Code** (`claude`), **Codex** (`codex`), and **OpenCode** (`opencode`), complete with a shared background daemon, risky-action approval gating, a live Antigravity **Background Agents** sidecar control board, and a Claude Code TUI panel.

## What It Provides

- **MCP Server (`agent-babysitter`)** with **12 tools** (`babysitter_*`) backed by a shared local HTTP daemon (`server/daemon.py`) so the MCP server and UI panel stay in sync.
- **Bounded Worker Pool** (`max_concurrent`, default `16`) that queues large batches cleanly without exhausting CPU, RAM, or rate limits.
- **Unified Permission Modes** across CLIs (`default`, `plan`, `manual`, `edits`, `auto`), refusing modes a provider lacks instead of silently downgrading.
- **Risky-Action Approval Gate** (`server/policy.py`) that pauses destructive commands and waits for explicit user approval.
- **Antigravity Sidecar Board (`sidecars/board/`)** — live web UI ("Background agents") with slot telemetry, Active/Approvals/Recent tabs, search & provider filters, incremental log streaming, and one-click approve/deny/stop/follow-up/mode controls.
- **Claude Code Hooks Panel (`hooks/register.tsx`)** — TUI status band + `/babysitter-panel` view.

## MCP Tools (12)

1. `babysitter_spawn` — Spawn one session or a batch (`tasks[]`) across `claude`, `codex`, `opencode`, or `mock`.
2. `babysitter_send` — Send a follow-up prompt / answer to a managed or discovered external session, optionally overriding `mode`, `model`, or `effort`.
3. `babysitter_switch_model` — Switch `model` / `effort` on a session and optionally run a continuation turn.
4. `babysitter_set_mode` — Put a session in a permission mode (`default`, `plan`, `manual`, `edits`, `auto`) for its next turn.
5. `babysitter_status` — List/filter managed sessions and queue counts (`queued`, `running`, `waiting_approval`, `completed`, `failed`, `stopped`).
6. `babysitter_wait` — Block until watched sessions finish, need an approval decision, or time out (`all_done`, `any_done`, `any_approval`). Replaces polling loops.
7. `babysitter_logs` — Read the last `N` parsed events from a managed session log or an external JSONL log file.
8. `babysitter_discover` — Discover recent Claude Code (`~/.claude/projects`), Codex (`~/.codex/sessions`), and OpenCode (`opencode session list`) sessions on disk.
9. `babysitter_stop` — Stop one session or `all=true`.
10. `babysitter_approvals` — List pending or decided risky approval requests.
11. `babysitter_decide` — Approve or deny a pending approval (approved sessions resume automatically).
12. `babysitter_config` — Get/update `max_concurrent`, `default_models`, `default_modes`, or extra allow/deny regex rules.

## Unified Permission Modes

| Mode | Claude Code | Codex | OpenCode |
| --- | --- | --- | --- |
| `default` | no flag (settings decide) | no flag (`~/.codex/config.toml`) | build agent, no flag |
| `plan` | `--permission-mode plan` | `-s read-only` | `--agent plan` |
| `manual` | `--permission-mode default` | `-s workspace-write -c approval_policy="on-request"` | *not available* |
| `edits` | `--permission-mode acceptEdits` | `-s workspace-write -c approval_policy="never"` | *not available* |
| `auto` | `--permission-mode auto` | `--approve-for-me` | `--agent build --auto` |

## Approval Policy

- **Safe workspace actions** (reading, editing, building, testing, normal git status/diff/commit) run with each CLI's workspace-safe headless flags.
- **Risky actions** (recursive deletes, `git push --force`, `git reset --hard`, `git clean -fd`, system/privilege commands, or destructive paths outside `cwd`) pause the session in `waiting_approval`, write a request to `state/approvals.json`, and wait for `babysitter_decide` or a click in the Background Agents panel.
- Stopping a session that is waiting for approval auto-denies its pending request so a late approval can never revive a stopped session.

## Live Control Boards

- **Antigravity Sidecar Board (`sidecars/board/`):** Open via `[Background agents](sidecar://agent-babysitter/board/)` or the auxiliary pane menu. Uses keyed in-place DOM patching and incremental log appends to monitor active runs smoothly without UI jitter, and routes user approve/deny/stop/send/set-mode actions directly to the daemon's `/user/<action>` endpoints.
- **Claude Code TUI Panel (`hooks/register.tsx`):** Shows an active status band above the prompt (`b` to open) or opens directly via `/babysitter-panel`.

## Quick Install

### Windows (PowerShell)

```powershell
# Install Antigravity plugin (~/.gemini/config/plugins/agent-babysitter)
.\scripts\install.ps1

# Also install into Claude Code (~/.claude/skills/agent-babysitter)
.\scripts\install.ps1 -Claude
```

### macOS / Linux (Bash)

```bash
# Install Antigravity plugin (~/.gemini/config/plugins/agent-babysitter)
bash ./scripts/install.sh

# Also install into Claude Code (~/.claude/skills/agent-babysitter)
bash ./scripts/install.sh --claude
```

Both installers resolve your local `python` / `python3` executable and write the installed `mcp_config.json` with the exact absolute path to `server/babysitter_mcp.py`.

## Repository Layout

```text
plugin.json                  Antigravity plugin manifest
mcp_config.json              Antigravity MCP server config
.claude-plugin/plugin.json   Claude Code plugin manifest
.mcp.json                    Claude Code MCP server config
SKILL.md                     Babysitter orchestration skill (Claude Code)
skills/babysitter/SKILL.md   Babysitter orchestration skill (Antigravity)
server/
  babysitter_mcp.py          JSON-RPC 2.0 stdio MCP server + 12 tool schemas
  daemon.py                  Shared local HTTP daemon + /user/* action endpoints
  manager.py                 Async session pool, state persistence, wait, approvals
  policy.py                  Risky-action regex & workspace boundary rules
  providers.py               CLI adapters, stream parsing, session discovery
sidecars/board/
  sidecar.json               Antigravity auxiliary-pane sidecar manifest
  main.mjs                   Sidecar web server & API bridge
  state.mjs                  Read-only state & log reader (with retry on lock)
  daemon_api.mjs             Daemon /user/* client & auto-start
  index.html                 Control board shell
  app.js                     Keyed in-place board renderer
  styles.css                 Light/dark themed styles
  state.test.mjs             Node unit tests for state.mjs
  daemon_api.test.mjs        Node unit tests for daemon_api.mjs
hooks/
  hooks.json                 Claude Code hook registration
  register.tsx               Claude Code TUI panel
types/index.d.ts             PluginState TypeScript contract
scripts/
  install.ps1                Windows installer
  install.sh                 macOS / Linux installer
tests/test_babysitter.py     Python unit + daemon + MCP end-to-end tests
LICENSE                      MIT License
```

## Running Tests

Requires Python 3.11+ and Node.js 20+:

```bash
python tests/test_babysitter.py
node --test sidecars/board/state.test.mjs sidecars/board/daemon_api.test.mjs
```
