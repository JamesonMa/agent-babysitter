# Agent Babysitter v2.0

Fire-and-forget multi-agent orchestrator for real coding-agent CLIs. Spawn headless workers across **Claude Code, OpenAI Codex (ChatGPT users → Codex), OpenCode, Kimi Code, MiniMax Code (`mcode`), Pi (`pi`), Oh My Pi (`omp`), Hermes Agent, OpenClaw, GitHub Copilot CLI, Cursor CLI (`cursor-agent`), Antigravity CLI (`agy`), Gemini CLI, Qwen Code (`qwen`), Qoder CLI, CodeBuddy Code, Kilo Code, Cline, Continue (`cn`), Crush, Aider, Goose, Amp, Droid, OpenHands, Grok CLI, MiMo Code** (and any custom CLI via config), route them to cheap models automatically, and control everything from a clean live board.

## Highlights

- **Fire-and-forget**: `babysitter_spawn` returns immediately with session IDs. No blocking waits. `babysitter_inbox` shows completed / failed / approval-needed work without waiting; `babysitter_wait` is opt-in only.
- **Every agent as a worker**: declarative `ProviderSpec` registry of **27 real CLIs + mock**, with aliases (`chatgpt` → `codex`, `oh-my-pi` → `omp`, `antigravity` → `agy`, `kimi-code` → `kimi`, `cursor-cli` → `cursor`, `github-copilot` → `copilot`, ...). Each provider reports its **models** (tier choices, known model ids, detected model/backend) in `babysitter_providers` and the board legend. Flags are aligned with each CLI's real `--help`/docs; adapters whose flags are less certain are flagged `experimental`.
- **Every agent as a director**: one installer detects installed agents and writes the correct MCP + skill config for each.
- **Cost-aware model routing**: detects real backends (CC Switch, proxies, env vars, config files) and enforces the rules:
  1. DeepSeek backend → **`deepseek-flash`**.
  2. MiniMax backend → cheapest Flash tier (**`m3.1-flash`**), never Frontier Intelligence by default.
  3. Frontier intelligence → **the director does it itself**, or **`m4`** when `frontier_delegate` is enabled.
  4. Mechanical/verifiable work defaults to `cheap` tier; frontier work is rejected for workers unless explicitly delegated.
- **GitHub auto-updater**: `babysitter_update` (`check` / `apply` / `status`), `server/updater.py` CLI, and a board "Install update" banner. Atomic swap, SHA-256 verification when published, preserves `state/`, rolls back on failure, restarts the daemon.
- **Board UX overhaul**: self-contained light/dark palettes (no host CSS variable leakage), high-contrast resting states (no more "gray until hover"), per-provider colors for all providers, instant repaint invalidation, theme toggle, keyboard navigation (`j`/`k`, `a`/`d`, `/`, `r`, `1`/`2`/`3`), update banner, dynamic provider/mode legend, model/backend tooltips.
- **Non-blocking completion inbox + optional webhook** (`notify_webhook_url` in config).
- **Multiple directors (Claude Code + Codex, etc.)**: every MCP config sets `BABYSITTER_DIRECTOR`; sessions are owned by the director that spawned them. `status`, `inbox`, `approvals`, `logs`, `send`, `stop`, `wait` are scoped to the caller's sessions by default; pass `scope: "all"` to see/act across directors. Optional per-director defaults in `director_defaults` (`tier`, `cwd`, `default_mode`, `max_concurrent`). The board shows a "by claude / by codex" badge on each card.

## MCP Tools (16)

| Tool | Purpose |
| --- | --- |
| `babysitter_spawn` | Fire-and-forget spawn of one or a batch of sessions (`provider`, `prompt`, `cwd`, `tier`, `model`, `mode`, ...). |
| `babysitter_send` | Follow-up prompt to a managed or external session (also accepts `tier`). |
| `babysitter_switch_model` | Switch model/effort and optionally continue. |
| `babysitter_set_mode` | Change permission mode for the next turn. |
| `babysitter_status` | Instant snapshot of sessions, slots, counts, model/backend/tier. |
| `babysitter_inbox` | **Non-blocking** list of completed/failed/approval-needed sessions; `ack: true` clears. |
| `babysitter_wait` | Opt-in blocking wait only (not used by default). |
| `babysitter_logs` | Last N parsed events from a session or external JSONL log. |
| `babysitter_discover` | Discover existing sessions across all agent stores. |
| `babysitter_stop` | Stop one session or all active sessions. |
| `babysitter_approvals` | List pending or decided risky approvals. |
| `babysitter_decide` | Approve/deny a pending approval. |
| `babysitter_config` | Update concurrency, default models/modes, `model_policy`, webhook, custom providers, policy regexes. |
| `babysitter_providers` | Installed agents, CLI paths, versions, capabilities, modes, models (tiers/known), install hints, detected backend/model. |
| `babysitter_model` | Explain detection (`detect`), routing (`resolve`), or policy (`policy`). |
| `babysitter_update` | GitHub updates: `check`, `apply`, `status`. |

## Security notes

- Model-path (`/rpc`) `babysitter_config` refuses policy/allow-list/custom-provider/update-repo mutations; those require the user path (panel `/user/config`) or editing `state/config.json`.
- Model-path `babysitter_logs external_log_path` is restricted to known agent session stores and bounded tails.
- Risky-action approvals are a workflow/user gate: the director is instructed to ask the user and call `babysitter_decide`, but a prompt-injected model is not a hard security boundary. Cross-director decisions are blocked (`scope: "all"` cannot decide another director's approval); for untrusted workloads review in the panel.
- Windows `.cmd`/`.bat` npm shims are resolved directly to their node script/executable — never executed through `cmd.exe`.

## Supported providers (27 real CLIs + mock)

Every provider in `server/providers.py` was matched against a real npm/PyPI package or documented installer, plus its actual headless command/flags. Each provider entry carries a `models` block: `{backend, tiers: {cheap, standard, frontier}, known: [...], detected_model, frontier: {owner, delegate_model}}`.

| Provider | CLI binary | Package / install | Headless entry |
| --- | --- | --- | --- |
| `claude` | `claude` | `@anthropic-ai/claude-code` | `claude -p ... --output-format stream-json` |
| `codex` (alias `chatgpt`) | `codex` | `@openai/codex` | `codex exec ... --json` |
| `opencode` | `opencode` | `opencode-ai` | `opencode run --format json` |
| `kimi` | `kimi` | `@moonshot-ai/kimi-code` | `kimi -p ... --output-format stream-json` |
| `minimax` | `mcode` | `@minimax-ai/code` | `mcode exec ... --output-format json` |
| `pi` | `pi` | `@mariozechner/pi-coding-agent` | `pi -p ... --mode json` |
| `omp` (Oh My Pi) | `omp` | `@oh-my-pi/pi-coding-agent` | `omp -p ...` |
| `hermes` | `hermes` | `hermes-agent` (npm) | `hermes -z ...` |
| `openclaw` | `openclaw` | `openclaw` | `openclaw agent --local --message ... --json` |
| `copilot` | `copilot` | `@github/copilot` | `copilot -p ... --allow-all-tools --output-format json` |
| `cursor` | `cursor-agent` | Cursor CLI installer | `cursor-agent -p ... --output-format json` |
| `agy` (alias `antigravity`) | `agy` | Google Antigravity | `agy -p ...` (experimental) |
| `gemini` | `gemini` | `@google/gemini-cli` | `gemini -p ... --approval-mode ... --output-format json` |
| `qwen` | `qwen` | `@qwen-code/qwen-code` | `qwen -p ... --approval-mode ... --output-format json` |
| `qoder` | `qodercli` / `qoder` | `@qoder-ai/qodercli` | `qodercli -p ...` |
| `codebuddy` | `codebuddy` / `cbc` | `@tencent-ai/codebuddy-code` | `codebuddy -p ... --output-format json` |
| `kilo` | `kilo` | `@kilocode/cli` | `kilo run ...` |
| `cline` | `cline` | `cline` | `cline --json ...` |
| `continue` | `cn` | `@continuedev/cli` | `cn -p ... --format json` |
| `crush` | `crush` | `@charmland/crush` | `crush run ...` |
| `aider` | `aider` | `aider-chat` (pip) | `aider --message ...` |
| `goose` | `goose` | Goose CLI | `goose run --text ...` |
| `amp` | `amp` | `@ampcode/cli` | `amp -x ... --stream-json` |
| `droid` | `droid` | `droid` | `droid exec ... --output-format json` |
| `openhands` | `openhands` | `openhands` (pip/uv) | `openhands --headless -t ... --json` |
| `grok` | `grok` | `@xai-official/grok` | `grok -p ... --output-format streaming-json` |
| `mimo` | `mimo` | `@mimo-ai/cli` / installer | `mimo run ...` |

Notable fixes: **ChatGPT is not a separate CLI** — the `chatgpt` alias resolves to the official OpenAI **Codex** CLI. **Oh My Pi (`omp`)** and **Pi (`pi`)** are separate projects/binaries. **Antigravity's CLI is `agy`**. GUI-only agents with no headless coding CLI (Windsurf, Zed, etc.) are not listed as workers (they can still host the MCP server as directors).

Aliases: `claude-code`, `openai-codex`, `chatgpt`, `chat-gpt`, `open-code`, `kimi-code`, `kimi-cli`, `minimax-code`, `mcode`, `oh-my-pi`, `ohmy-pi`, `pi-code`, `hermes-agent`, `open-claw`, `github-copilot`, `cursor-cli`, `cursor-agent`, `antigravity`, `anti-gravity`, `gemini-cli`, `qwen-code`, `qoder-cli`, `codebuddy-code`, `tencent-codebuddy`, `kilocode`, `kilo-code`, `factory`, `continue-cli`, `mimo-code`, etc.

## Running Claude Code and Codex as co-directors

Install the director side into both agents (only writes configs/skills, no CLI package installs):

```bash
python scripts/install_agents.py --agent claude --agent codex
```

Each generated MCP config carries its own `BABYSITTER_DIRECTOR` **and the same shared `BABYSITTER_STATE_DIR`** (`~/.agent-babysitter/state`), so every installed tree and the board use one daemon/session store even when the master copy isn't installed:

- Claude Code `~/.claude/skills/agent-babysitter/.mcp.json` → `BABYSITTER_DIRECTOR=claude`, `BABYSITTER_STATE_DIR=~/.agent-babysitter/state`
- Codex `~/.codex/config.toml` → `BABYSITTER_DIRECTOR = "codex"`, `BABYSITTER_STATE_DIR = "~/.agent-babysitter/state"`
- Installed plugin trees with no `.git` default to the same shared state dir even when launched without env (board sidecar included); a development checkout keeps `<repo>/state`.

Both talk to the same local daemon, but their workers are isolated:

- `babysitter_spawn` tags each session with the caller's director (e.g. `"claude"` or `"codex"`).
- `babysitter_status` / `babysitter_inbox` / `babysitter_approvals` show only that director's sessions by default; pass `scope: "all"` for the global view.
- Cross-director `logs` / `send` / `set_mode` / `switch_model` / `stop` / `decide` are refused unless `scope: "all"`.
- `babysitter_stop all=true` stops only that director's active sessions.
- Per-director defaults via `babysitter_config`:

```json
{
  "director_defaults": {
    "claude": {"tier": "cheap", "cwd": "C:/work/repo", "max_concurrent": 4},
    "codex":  {"tier": "standard", "max_concurrent": 2}
  }
}
```

`cwd` / `default_cwd` and `tier` / `default_tier` apply when a spawn task omits them; `max_concurrent` is an independent per-director slot cap on top of the global pool. `default_mode` can also be set per director.

## Model routing policy

The daemon resolves each provider's real backend by reading env vars (`ANTHROPIC_BASE_URL`, `ANTHROPIC_MODEL`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `<PROVIDER>_BASE_URL`/`_MODEL`), `~/.claude/settings.json`, `~/.codex/config.toml`, `~/.cc-switch/config.json`, and `~/.<provider>/config.*`.

| Backend | cheap / standard worker | frontier |
| --- | --- | --- |
| deepseek | `deepseek-flash` | director itself (or `m4` if delegated) |
| minimax | `m3.1-flash` | director itself (or `m4` if delegated) |
| anthropic | `haiku` / `sonnet` | director itself (or `m4` if delegated; explicit `opus` works) |
| openai | `gpt-5-mini` / `gpt-5` | director itself (or `m4` if delegated; explicit `o3` works) |
| moonshot | `kimi-flash` / `kimi-k2` | director itself (or `m4` if delegated; explicit `kimi-k2-thinking` works) |
| others | catalog defaults | director / `m4` |

Override with `babysitter_config` → `model_policy`:

```json
{
  "auto_route": true,
  "default_tier": "cheap",
  "frontier_delegate": false,
  "frontier_model": "m4",
  "deepseek_model": "deepseek-flash",
  "minimax_model": "m3.1-flash",
  "catalog": {"anthropic": {"cheap": "haiku"}}
}
```

- Explicit `model` on a task always wins.
- `tier: "frontier"` without an explicit model is refused for workers (do it in the director, or set `frontier_delegate: true` / pass `model: "m4"`).
- `babysitter_model` explains every decision; `babysitter_providers` shows detected backends.

## Install

### One-command installer (all agents)

```bash
# Windows
.\scripts\install.ps1
# If Windows blocks unsigned local scripts:
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
# Or invoke the cross-platform entry directly:
python scripts\install_agents.py

# macOS / Linux
bash ./scripts/install.sh
```

With no agent flags the installer auto-detects installed agents (falls back to Antigravity if none found).
Explicit choices:

```bash
python scripts/install_agents.py --agent claude --agent codex
python scripts/install_agents.py --all
python scripts/install_agents.py --claude        # legacy: Antigravity + Claude Code
python scripts/install_agents.py --list
python scripts/install_agents.py --doctor --all  # verify configs + MCP handshake
python scripts/install_agents.py --dry-run --all
```

It copies the plugin to `~/.agent-babysitter` (plus the legacy per-agent trees for Antigravity and Claude Code), copies the skill where the agent reads skills, and writes each agent's MCP config while preserving unrelated entries.

### Per-agent install targets

| Agent | Command | MCP config written | Skill |
| --- | --- | --- | --- |
| Antigravity | `--agent antigravity` | `~/.gemini/config/plugins/agent-babysitter/mcp_config.json` | bundled plugin |
| Claude Code | `--agent claude` | `~/.claude/skills/agent-babysitter/.mcp.json` | bundled `SKILL.md` |
| OpenAI Codex | `--agent codex` | `~/.codex/config.toml` (`[mcp_servers.agent-babysitter]`) | `~/.codex/skills/agent-babysitter/SKILL.md` |
| OpenCode | `--agent opencode` | `~/.config/opencode/opencode.json` (`mcp`) | — |
| Kimi Code | `--agent kimi` | `~/.kimi/mcp.json` | `~/.kimi/skills/agent-babysitter/SKILL.md` |
| ChatGPT | `--agent chatgpt` | `~/.chatgpt/mcp.json` | `~/.chatgpt/skills/...` |
| MiniMax Code | `--agent minimax` | `~/.minimax/mcp.json` | `~/.minimax/skills/...` |
| Pi | `--agent pi` | `~/.pi/mcp.json` | `~/.pi/skills/...` |
| Oh My Pi | `--agent omp` | `~/.omp/mcp.json` | `~/.omp/agent/skills/...` |
| Hermes | `--agent hermes` | `~/.hermes/mcp.json` | `~/.hermes/skills/...` |
| OpenClaw | `--agent openclaw` | `~/.openclaw/mcp.json` | `~/.openclaw/skills/...` |
| GitHub Copilot CLI | `--agent copilot` | `~/.copilot/mcp-config.json` | `~/.copilot/skills/...` |
| Cursor CLI | `--agent cursor` | `~/.cursor/mcp.json` | `~/.cursor/skills/...` |
| Gemini CLI | `--agent gemini` | `~/.gemini/settings.json` | — |
| Qwen Code | `--agent qwen` | `~/.qwen/settings.json` | `~/.qwen/skills/...` |
| Aider / Goose | `--agent aider` / `--agent goose` | manual MCP (skill + hint) | `~/.aider/skills/...`, `~/.config/goose/skills/...` |
| Others | `--agent <name>` | JSON `mcpServers` under agent config dir | where supported |

### Manual MCP config (any MCP-capable agent)

```json
{
  "mcpServers": {
    "agent-babysitter": {
      "command": "python",
      "args": ["/absolute/path/to/agent-babysitter/server/babysitter_mcp.py"],
      "env": {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
        "BABYSITTER_DIRECTOR": "claude",
        "BABYSITTER_STATE_DIR": "C:/Users/you/.agent-babysitter/state"
      }
    }
  }
}
```

## Auto-updater

```bash
python server/updater.py check --channel stable
python server/updater.py apply --force
python server/updater.py status
```

From MCP: `babysitter_update` (`action: "check" | "apply" | "status"`, optional `channel: "stable" | "beta"`, `force`, `version`).

- Checks GitHub Releases (`JamesonMa/agent-babysitter` by default; override via `repo` arg or config `update_repo`/`BABYSITTER_UPDATE_REPO`); falls back to git tags when the API is unreachable.
- Downloads the release zip, **requires a published `sha256:` digest** (fails closed when missing/unsupported), validates `server/daemon.py` + `VERSION` matching the release, swaps atomically while preserving `state/`, `.git/`, `node_modules/`, `.claude/`, `.env*`, and restores the old tree on any failure. `apply` is a user action (Background Agents panel or CLI), never accepted unconfirmed from the model path; `repo` is pinned to the configured repo.
- Never downgrades silently; `--force` allows reinstall; `version` pins a target.
- On success the daemon stops cleanly after the response and the next tool call starts the updated code. Update check results are cached in `state/update_status.json` and shown as a banner in the board.

## Custom providers (wire any CLI)

```json
{
  "custom_providers": [
    {
      "name": "myagent",
      "binaries": ["myagent"],
      "modes": {"default": [], "plan": ["--plan"], "auto": ["--auto"]},
      "prompt_flag": ["-p"],
      "model_flag": ["--model"],
      "resume_flag": ["--resume"],
      "output_args": ["--output-format", "json"],
      "install_hint": "npm i -g myagent"
    }
  ]
}
```

Or launch-command override per provider: set `BABYSITTER_CLI_<PROVIDER>` (e.g. `BABYSITTER_CLI_KIMI=/path/to/kimi`).

## Background Agents board

`sidecars/board/` — light/dark self-contained theme system, provider color map (all providers), status-tinted cards, resting-state contrast, update banner, theme toggle, dynamic mode/install legend, keyboard shortcuts, live logs, approve/deny/stop/send/set-mode.

```bash
node --test sidecars/board/state.test.mjs sidecars/board/daemon_api.test.mjs sidecars/board/board_v2.test.mjs
```

## Repository layout

```text
VERSION                         single version source (2.0.0)
plugin.json / .claude-plugin/   agent manifests
SKILL.md / skills/babysitter/   director playbooks (non-blocking, routing, model rules)
server/
  babysitter_mcp.py             16-tool MCP stdio proxy
  daemon.py                     loopback daemon + /user/* actions
  manager.py                    async pool, non-blocking inbox, routing, webhook
  models.py                     backend detection + cost-aware model policy
  providers.py                  declarative registry for 27 real CLIs + mock
  updater.py                    GitHub auto-updater (check/apply/status)
  policy.py                     risky-action approval rules
sidecars/board/                 Background Agents sidecar UI
hooks/register.tsx              Claude Code TUI panel
scripts/
  install_agents.py             cross-agent installer + doctor
  install.ps1 / install.sh      thin wrappers
tests/                          Python + Node test suites
```

## Running tests

```bash
python tests/test_babysitter.py
python tests/test_v2.py
node --test sidecars/board/state.test.mjs sidecars/board/daemon_api.test.mjs sidecars/board/board_v2.test.mjs
```
