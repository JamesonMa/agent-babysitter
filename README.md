# Agent Babysitter

[![Release](https://img.shields.io/github/v/release/JamesonMa/agent-babysitter?label=release)](https://github.com/JamesonMa/agent-babysitter/releases/latest)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.0.0-blue.svg)](VERSION)

Fire-and-forget multi-agent orchestrator for **real coding-agent CLIs**. A director agent (Claude Code, Codex, Antigravity, …) spawns headless workers across **27 real CLIs**, routes each worker to the cheapest suitable model, keeps a non-blocking completion inbox, and drives everything from a live control board.

> **ChatGPT is not a separate CLI.** The `chatgpt` alias resolves to the official OpenAI **Codex** CLI (`@openai/codex`). **Oh My Pi (`omp`)** and **Pi (`pi`)** are separate projects; **Antigravity's CLI is `agy`**; **MiniMax's CLI is `mcode`**.

## Quick start

1. **Install the director into your agents** (writes configs/skills only — never installs CLI packages):
   ```bash
   python scripts/install_agents.py --agent claude --agent codex
   # optional: install for everything detected / all supported agents
   python scripts/install_agents.py --all
   ```
2. **Restart your agent session** (Claude Code / Codex) so it loads the new MCP server (`agent-babysitter`, 16 tools) and skill.
3. **Ask it to delegate, fire-and-forget:**
   > "Delegate the mechanical refactors and test runs to cheap workers in the background, report the session IDs, and don't wait."

Workers run without blocking the director. Check on them later with `babysitter_inbox` or the **Background Agents** board.

**Requirements:** Python 3.11+ (daemon/MCP/updater) and Node.js 20+ (Antigravity board sidecar + board tests). Windows, macOS, and Linux.

## Highlights

- **Fire-and-forget orchestration** — `babysitter_spawn` returns immediately with session IDs. `babysitter_inbox` reports completed / failed / approval-needed work; `babysitter_wait` is opt-in only and never used by default.
- **27 real CLIs as workers + mock** — declarative `ProviderSpec` registry with aliases (`chatgpt` → `codex`, `oh-my-pi` → `omp`, `antigravity` → `agy`, `kimi-code` → `kimi`, `cursor-cli` → `cursor`, `github-copilot` → `copilot`, …), real headless flags, stream parsers, and session discovery. Every provider reports its **models**: tier choices (`cheap`/`standard`/`frontier`), known model ids, detected backend/model.
- **Every agent as a director** — one installer detects installed agents and writes each one's MCP + skill config, always carrying `BABYSITTER_DIRECTOR` and a **shared** `BABYSITTER_STATE_DIR` (`~/.agent-babysitter/state`).
- **Co-directors (Claude Code + Codex side by side)** — sessions are owned by the director that spawned them; `status`/`inbox`/`approvals`/`logs`/`send`/`stop`/`wait` are scoped to the caller, with `scope: "all"` for a cross-director view. Per-director defaults: `tier`, `cwd`, `default_mode`, `max_concurrent`.
- **Cost-aware model routing** — detects the real backend behind each agent (CC Switch, proxies, env vars, config files) and enforces:
  1. **DeepSeek → `deepseek-flash`**
  2. **MiniMax → `M3.1-flash`** (cheapest Flash tier; never Frontier by default)
  3. **Frontier intelligence → the director does it itself**, or **`M4`** when delegated via `frontier_delegate`
  4. Mechanical/verifiable work defaults to `cheap`; frontier tasks are refused for workers unless explicitly delegated or given an explicit model.
- **GitHub auto-updater** — `babysitter_update` (`check` / `apply` / `status`), `server/updater.py` CLI, and the board's Install-update banner. **Requires a published SHA-256 digest**; atomic swap preserving `state/`, `.git/`, `node_modules/`, `.claude/`, `.env*`; rollback on failure; restarts the daemon on next use.
- **Live Background Agents board** — self-contained light/dark palettes (`--ab-*` tokens, immune to host CSS-variable collisions), AA contrast, provider colors, director badges, audit logs (approvals/mode changes), theme/density toggles, update banner, keyboard navigation, ARIA tablist.
- **Non-blocking inbox + optional webhook** (`notify_webhook_url`).

## Requirements

- **Python 3.11+** (3.13 tested) — MCP server, daemon, session manager, updater, installer.
- **Node.js 20+** (24 tested) — board sidecar and Node test suite.
- **No mandatory external Python packages** — everything is stdlib; agent CLIs are only needed for the providers you actually use.

## MCP Tools (16)

| Tool | Purpose |
| --- | --- |
| `babysitter_spawn` | Fire-and-forget spawn of one or a batch of sessions (`provider`, `prompt`, `cwd`, `tier`, `model`, `mode`, …). |
| `babysitter_send` | Follow-up prompt to a managed or external session (accepts `tier`, `mode`). |
| `babysitter_switch_model` | Switch model/effort and optionally continue. |
| `babysitter_set_mode` | Change permission mode for the next turn (`auto` is gated unless the user applies it). |
| `babysitter_status` | Instant snapshot of sessions, slots, counts, model/backend/tier/director. |
| `babysitter_inbox` | **Non-blocking** list of completed/failed/approval-needed sessions; `ack: true` clears the returned page. |
| `babysitter_wait` | Opt-in blocking wait only (never used by default). |
| `babysitter_logs` | Last N parsed events from a session or an external JSONL log inside a known session store. |
| `babysitter_discover` | Discover existing sessions across agent session stores. |
| `babysitter_stop` | Stop one session or all active sessions (scoped to director). |
| `babysitter_approvals` | List pending or decided risky approvals. |
| `babysitter_decide` | Approve/deny a pending approval (own director only; cross-director always refused). |
| `babysitter_config` | Update concurrency, default models/modes, `model_policy`, webhook, custom providers, policy regexes. Security-sensitive fields require the user path. |
| `babysitter_providers` | Installed agents, CLI paths, versions, capabilities, modes, **models** (tiers/known/detected), install hints. |
| `babysitter_model` | Explain detection (`detect`), routing (`resolve`), or policy (`policy`). |
| `babysitter_update` | GitHub updates: `check` / `status` (read-only), `apply` (user-confirmed, SHA-256 verified). |

## Security notes

- **Model path (`/rpc`) is restricted:** `babysitter_config` refuses allow/deny policy lists, `custom_providers`, `update_repo/channel`, webhook, default models/modes, and `director_defaults`; `babysitter_update apply` and repository overrides require the user path (Background Agents panel `/user/*` or CLI).
- **Approvals are a workflow/user gate:** the director is instructed to ask the user before `babysitter_decide`, but a prompt-injected model is not a hard security boundary against itself. Cross-director decisions are always blocked (even with `scope: "all"`). Review risky work in the panel.
- **Updater fails closed:** release assets must carry a published `sha256:` digest; the repo is pinned to the configured repository; archives are link/traversal/size-checked.
- **Windows shims are never run through `cmd.exe`:** `.cmd`/`.bat` npm shims resolve directly to their node script or executable; child processes are killed as a process tree.
- **Logs boundary:** external log paths must resolve inside known agent session stores and are read as bounded tails.

## Supported providers (27 real CLIs + mock)

Every provider in `server/providers.py` is matched against a real npm/PyPI package or documented installer and its headless entry point. Each carries a `models` block: `{backend, tiers: {cheap, standard, frontier}, known: [...], detected_model, frontier: {owner, delegate_model}}`.

| Provider | CLI binary | Package / install | Headless entry |
| --- | --- | --- | --- |
| `claude` | `claude` | `@anthropic-ai/claude-code` | `claude -p … --output-format stream-json` |
| `codex` (alias `chatgpt`) | `codex` | `@openai/codex` | `codex exec … --json` |
| `opencode` | `opencode` | `opencode-ai` | `opencode run --format json` |
| `kimi` | `kimi` | `@moonshot-ai/kimi-code` | `kimi -p … --output-format stream-json` |
| `minimax` | `mcode` | `@minimax-ai/code` | `mcode exec … --output-format json` |
| `pi` | `pi` | `@mariozechner/pi-coding-agent` | `pi -p … --mode json` |
| `omp` (Oh My Pi) | `omp` | `@oh-my-pi/pi-coding-agent` | `omp -p …` |
| `hermes` | `hermes` | `hermes-agent` (npm) | `hermes -z …` |
| `openclaw` | `openclaw` | `openclaw` | `openclaw agent --local --message … --json` |
| `copilot` | `copilot` | `@github/copilot` | `copilot -p … --allow-all-tools --output-format json` |
| `cursor` | `cursor-agent` | Cursor CLI installer | `cursor-agent -p … --output-format json` |
| `agy` (alias `antigravity`) | `agy` | Google Antigravity | `agy -p …` (experimental) |
| `gemini` | `gemini` | `@google/gemini-cli` | `gemini -p … --approval-mode … --output-format json` |
| `qwen` | `qwen` | `@qwen-code/qwen-code` | `qwen -p … --approval-mode … --output-format json` |
| `qoder` | `qodercli` / `qoder` | `@qoder-ai/qodercli` | `qodercli -p …` |
| `codebuddy` | `codebuddy` / `cbc` | `@tencent-ai/codebuddy-code` | `codebuddy -p … --output-format json` |
| `kilo` | `kilo` | `@kilocode/cli` | `kilo run …` |
| `cline` | `cline` | `cline` | `cline --json …` |
| `continue` | `cn` | `@continuedev/cli` | `cn -p … --format json` |
| `crush` | `crush` | `@charmland/crush` | `crush run …` |
| `aider` | `aider` | `aider-chat` (pip) | `aider --message …` |
| `goose` | `goose` | Goose CLI | `goose run --text …` |
| `amp` | `amp` | `@ampcode/cli` | `amp -x … --stream-json` |
| `droid` | `droid` | `droid` | `droid exec … --output-format json` |
| `openhands` | `openhands` | `openhands` (pip/uv) | `openhands --headless -t … --json` |
| `grok` | `grok` | `@xai-official/grok` | `grok -p … --output-format streaming-json` |
| `mimo` | `mimo` | `@mimo-ai/cli` / installer | `mimo run …` |

- **Experimental adapters** (flags less certain across releases): `cursor`, `agy`, `qoder`, `codebuddy`, `kilo`, `goose`, `amp`, `droid`, `grok`, `mimo`. Override anything with `custom_providers` or `BABYSITTER_CLI_<PROVIDER>`.
- **Not workers:** GUI-only agents with no real headless coding CLI (Windsurf, Zed) are omitted from the worker registry; they may still host the MCP server as directors.
- **Aliases:** `claude-code`, `openai-codex`, `chatgpt`, `chat-gpt`, `open-code`, `kimi-code`, `kimi-cli`, `minimax-code`, `mcode`, `oh-my-pi`, `ohmy-pi`, `pi-code`, `hermes-agent`, `open-claw`, `github-copilot`, `cursor-cli`, `cursor-agent`, `antigravity`, `anti-gravity`, `gemini-cli`, `qwen-code`, `qoder-cli`, `codebuddy-code`, `tencent-codebuddy`, `kilocode`, `kilo-code`, `factory`, `continue-cli`, `mimo-code`, …

## Running Claude Code and Codex as co-directors

```bash
python scripts/install_agents.py --agent claude --agent codex
```

Each generated MCP config carries its own `BABYSITTER_DIRECTOR` **and the same shared `BABYSITTER_STATE_DIR`** (`~/.agent-babysitter/state`), so every installed tree and the board use one daemon and one session store:

- Claude Code `~/.claude/skills/agent-babysitter/.mcp.json` → `BABYSITTER_DIRECTOR=claude`
- Codex `~/.codex/config.toml` → `BABYSITTER_DIRECTOR = "codex"`
- Installed plugin trees (no `.git`) default to the same shared state dir even without env; a development checkout keeps `<repo>/state`.

Both talk to the same daemon, but their workers are isolated:

- `babysitter_spawn` tags each session with the caller's director (`"claude"`, `"codex"`, …).
- `babysitter_status` / `babysitter_inbox` / `babysitter_approvals` show only that director's sessions by default; pass `scope: "all"` for the global view.
- Cross-director `logs` / `send` / `set_mode` / `switch_model` / `stop` are refused unless `scope: "all"`; cross-director `decide` is **always** refused.
- `babysitter_stop all=true` stops only that director's active sessions.
- Per-director defaults via the user path (`/user/config` or `state/config.json`):

```json
{
  "director_defaults": {
    "claude": {"tier": "cheap", "cwd": "C:/work/repo", "max_concurrent": 4},
    "codex":  {"tier": "standard", "max_concurrent": 2}
  }
}
```

`cwd`/`default_cwd` and `tier`/`default_tier` apply when a spawn task omits them; `max_concurrent` is an independent per-director slot cap on top of the global pool; `default_mode` can also be set.

## Model routing policy

The daemon resolves each provider's real backend from env vars (`ANTHROPIC_BASE_URL`, `ANTHROPIC_MODEL`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `<PROVIDER>_BASE_URL`/`_MODEL`), `~/.claude/settings.json`, `~/.codex/config.toml`, `~/.cc-switch/config.json`, and `~/.<provider>/config.*`.

| Backend | cheap / standard worker | frontier |
| --- | --- | --- |
| deepseek | `deepseek-flash` | director itself (or `m4` if delegated) |
| minimax | `M3.1-flash` | director itself (or `m4` if delegated) |
| anthropic | `haiku` / `sonnet` | director itself (or `m4` if delegated; explicit `opus` works) |
| openai | `gpt-5-mini` / `gpt-5` | director itself (or `m4` if delegated; explicit `o3` works) |
| moonshot | `kimi-flash` / `kimi-k2` | director itself (or `m4` if delegated; explicit `kimi-k2-thinking` works) |
| others | catalog defaults | director / `m4` |

Override via `babysitter_config` → `model_policy`:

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
- `tier: "frontier"` without an explicit model is refused for workers (handle it in the director, or set `frontier_delegate: true` / pass `model: "m4"`).
- `babysitter_model` explains every decision; `babysitter_providers` shows detected backends and per-provider model tiers.

## Install

### One-command installer

```bash
# Windows (PowerShell) — use the cross-platform Python entry if script policy blocks .ps1
python scripts\install_agents.py
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1

# macOS / Linux
bash ./scripts/install.sh
```

With no flags the installer auto-detects installed agents (falls back to Antigravity if none). Explicit choices:

```bash
python scripts/install_agents.py --agent claude --agent codex
python scripts/install_agents.py --all
python scripts/install_agents.py --claude        # legacy: Antigravity + Claude Code
python scripts/install_agents.py --list
python scripts/install_agents.py --doctor --all  # verify configs + MCP handshake
python scripts/install_agents.py --dry-run --all
```

The installer:
- copies the plugin to `~/.agent-babysitter` (plus legacy trees for Antigravity and Claude Code), using in-place overlay so running hosts/locked files are not broken;
- preserves existing `state/` and migrates legacy per-tree state into the shared `~/.agent-babysitter/state` (never copying daemon runtime files);
- seeds shared `providers.json` and `python.json`;
- writes/merges each agent's MCP config (BOM/JSONC-safe, refuses to overwrite malformed configs, validates merged Codex TOML);
- writes `BABYSITTER_DIRECTOR` + `BABYSITTER_STATE_DIR` into every generated config.

### Per-agent install targets

| Agent | Install argument | MCP config written | Skill |
| --- | --- | --- | --- |
| Antigravity | `antigravity` | `~/.gemini/config/plugins/agent-babysitter/mcp_config.json` | bundled plugin |
| Claude Code | `claude` | `~/.claude/skills/agent-babysitter/.mcp.json` | bundled `SKILL.md` |
| OpenAI Codex | `codex` (alias `chatgpt`) | `~/.codex/config.toml` (`[mcp_servers.agent-babysitter]`) | `~/.codex/skills/agent-babysitter/SKILL.md` |
| OpenCode | `opencode` | `~/.config/opencode/opencode.json` (`mcp`) | — |
| Kimi Code | `kimi` | `~/.kimi/mcp.json` | `~/.kimi/skills/agent-babysitter/SKILL.md` |
| MiniMax Code | `minimax` | `~/.minimax/mcp.json` | `~/.minimax/skills/...` |
| Pi | `pi` | `~/.pi/mcp.json` | `~/.pi/skills/...` |
| Oh My Pi | `omp` | `~/.omp/mcp.json` | `~/.omp/agent/skills/...` |
| Hermes | `hermes` | `~/.hermes/mcp.json` | `~/.hermes/skills/...` |
| OpenClaw | `openclaw` | `~/.openclaw/mcp.json` | `~/.openclaw/skills/...` |
| GitHub Copilot CLI | `copilot` | `~/.copilot/mcp-config.json` | `~/.copilot/skills/...` |
| Cursor CLI | `cursor` | `~/.cursor/mcp.json` | `~/.cursor/skills/...` |
| Gemini CLI | `gemini` | `~/.gemini/settings.json` | — |
| Qwen Code | `qwen` | `~/.qwen/settings.json` | `~/.qwen/skills/...` |
| Qoder CLI | `qoder` | `~/.qoder/mcp.json` | `~/.qoder/skills/...` |
| CodeBuddy Code | `codebuddy` | `~/.codebuddy/mcp.json` | `~/.codebuddy/skills/...` |
| Kilo Code CLI | `kilo` | `~/.kilo/mcp.json` | `~/.kilo/skills/...` |
| Grok CLI | `grok` | `~/.grok/mcp.json` | `~/.grok/skills/...` |
| MiMo Code | `mimo` | `~/.config/mimocode/mcp.json` | `~/.config/mimocode/skills/...` |
| Crush / Amp / Droid / Cline / Continue / OpenHands | same names | JSON `mcpServers` under agent config dir | where supported |
| Aider / Goose | `aider` / `goose` | manual MCP (skill + hint) | `~/.aider/skills/...`, `~/.config/goose/skills/...` |
| Zed | `zed` | `~/.config/zed/settings.json` (`context_servers`, env included) | — |

### Manual MCP config (any MCP-capable agent)

```json
{
  "mcpServers": {
    "agent-babysitter": {
      "command": "/absolute/path/to/python",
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

From MCP: `babysitter_update` (`action: "check" | "apply" | "status"`, optional `channel: "stable" | "beta"`, `force`, `version`). `check`/`status` are read-only; `apply` requires the user path (panel or CLI).

- Checks GitHub Releases on `JamesonMa/agent-babysitter` (override only via user config `update_repo`; the model path cannot change the repo) and falls back to git tags when the API is unreachable or has no releases.
- Downloads the release asset zip, **requires a published `sha256:` digest** (fails closed when missing or unsupported), validates `server/daemon.py` + `VERSION` matching the release/target, then swaps atomically while preserving `state/`, `.git/`, `node_modules/`, `.claude/`, `.env*`; restores the old tree on any failure.
- Never downgrades silently; `--force` allows reinstall; `version` pins a target (exact release + archive VERSION check).
- On success the daemon stops cleanly and the next tool call starts the updated code. Check results are cached in `state/update_status.json` and shown as a banner in the board.
- Release assets/tags: <https://github.com/JamesonMa/agent-babysitter/releases>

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

Custom provider names/aliases cannot collide with built-in providers. Per-provider launch override: `BABYSITTER_CLI_<PROVIDER>` (e.g. `BABYSITTER_CLI_KIMI=/path/to/kimi`; quoted Windows paths are supported). Custom adapters are configured on the user path (panel or `config.json`).

## Background Agents board

`sidecars/board/` — Antigravity sidecar/aux-pane UI:

- Self-contained light/dark theme (`--ab-*` token namespace, immune to host CSS variables), AA contrast, per-provider colors, status-tinted cards.
- Director badge (`by claude` / `by codex`), model/backend/tier tooltip, active/queued counts, approval cards, update banner, theme/density toggles.
- Audit logs include approval pauses/grants/denials and mode changes (`GATE` tag); responsive row layout for narrow aux panes.
- Keyboard: `j`/`k` select, `a`/`d` approve/deny visible approval only, `/` search, `r` refresh, `1`/`2`/`3` or arrow keys tabs, `Esc` close.

## Repository layout

```text
VERSION                         single version source (2.0.0)
plugin.json / .claude-plugin/   agent manifests
SKILL.md / skills/babysitter/   director playbooks (non-blocking, routing, model rules)
CLAUDE.md                       contributor/agent engineering guide
server/
  babysitter_mcp.py             16-tool MCP stdio proxy
  daemon.py                     loopback daemon + /user/* actions
  manager.py                    async pool, inbox, approvals, director scoping, webhook
  models.py                     backend detection + cost-aware model policy
  providers.py                  declarative registry for 27 real CLIs + mock
  updater.py                    GitHub auto-updater (check/apply/status)
  policy.py                     risky-action approval rules
  paths.py                      shared state-dir resolution
sidecars/board/                 Background Agents sidecar UI
hooks/register.tsx              Claude Code TUI panel
scripts/
  install_agents.py             cross-agent installer + doctor
  install.ps1 / install.sh      thin wrappers
tests/                          Python + Node test suites
```

## Running tests

146 tests (Python 3.13 / Node 24):

```bash
python tests/test_babysitter.py     # 37 tests: policy, modes, daemon, MCP e2e
python tests/test_v2.py             # 90 tests: providers/models, updater security, director scoping, inbox, installer, board assets
node --test sidecars/board/state.test.mjs sidecars/board/daemon_api.test.mjs sidecars/board/board_v2.test.mjs   # 19 tests
```

## License

MIT — see [LICENSE](LICENSE).
