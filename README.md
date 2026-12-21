# Agent Babysitter

[![Release](https://img.shields.io/github/v/release/JamesonMa/agent-babysitter?label=release)](https://github.com/JamesonMa/agent-babysitter/releases/latest)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.0.2-blue.svg)](VERSION)

Fire-and-forget multi-agent orchestration for coding-agent CLIs.

A **director** agent (Claude Code, Codex, Antigravity, …) spawns headless **workers** across 27 real coding-agent CLIs, routes each task to the model tier that fits it, and collects results later from a non-blocking inbox or a live **Background Agents** board. The director stays the frontier brain; workers are the cheap hands.

## Quick start

### Claude Code — native plugin (recommended)

Inside a Claude Code session, run:

```
/plugin install agent-babysitter --marketplace JamesonMa/agent-babysitter
```

Or from your shell:

```bash
claude plugin marketplace add JamesonMa/agent-babysitter
claude plugin install agent-babysitter@agent-babysitter
```

Restart the session. This loads the `babysitter` skill, the `agent-babysitter` MCP server (16 tools) and the TUI panel, and Claude Code keeps it updated from the marketplace.

### Any agent — cross-agent installer

1. **Install the director into your agents** (writes config/skill files only — never installs CLI packages):
   ```bash
   python scripts/install_agents.py --agent claude --agent codex
   # or: python scripts/install_agents.py --all   (every supported agent)
   ```
2. **Restart your agent session** (Claude Code / Codex) so it loads the `agent-babysitter` MCP server (16 tools) and the skill.
3. **Ask it to delegate, fire-and-forget:**
   > "Delegate the mechanical refactors and test runs to cheap workers in the background, report the session IDs, and don't wait."
4. **Check later** with `babysitter_inbox`, or watch the **Background Agents** board.

**Requirements:** Python 3.11+ (daemon/MCP/updater) and Node.js 20+ (Antigravity board sidecar + board tests). Windows, macOS and Linux. No third-party Python packages — everything is stdlib; agent CLIs are needed only for the providers you actually use.

## What you get

- **Fire-and-forget orchestration** — `babysitter_spawn` returns immediately with session IDs. `babysitter_inbox` reports completed / failed / approval-needed work; `babysitter_wait` exists but is opt-in only and never used by default.
- **27 real CLIs as workers + mock** — declarative `ProviderSpec` registry with aliases (`chatgpt` → `codex`, `oh-my-pi` → `omp`, `antigravity` → `agy`, `kimi-code` → `kimi`, `cursor-cli` → `cursor`, `github-copilot` → `copilot`, …), real headless flags, stream parsers and session discovery.
- **Cost-aware model routing** — detects the real backend behind each agent (env vars, config files, CC Switch) and picks a real, current model for the task tier. See [Model routing](#model-routing).
- **Every agent as a director** — one installer writes each agent's MCP + skill config, always carrying `BABYSITTER_DIRECTOR` and a shared `BABYSITTER_STATE_DIR` (`~/.agent-babysitter/state`).
- **Co-directors (Claude Code + Codex side by side)** — sessions belong to the director that spawned them; `status` / `inbox` / `approvals` / `logs` / `send` / `stop` are director-scoped, with `scope: "all"` for a cross-director view.
- **Live Background Agents board** — approve, deny, stop, send prompts, switch modes, read live logs, and see the provider/model catalog from a side pane. Self-contained light/dark palettes, keyboard navigation, ARIA tabs.
- **GitHub auto-updater** — `babysitter_update` (`check` / `apply` / `status`), a CLI entry point, and a board update banner. Requires a published SHA-256 digest, swaps atomically, preserves `state/`.
- **Non-blocking inbox + optional webhook** (`notify_webhook_url`).

## Task tiers

Give each worker a `tier` so the router knows how much brain power the job deserves:

| Tier | Use for | Routed to |
| --- | --- | --- |
| `cheap` (default) | Mechanical, deterministic work: grep, renames, formatting, test runs, scaffolding, dependency bumps, log triage, codemods, repetitive edits | Cheapest worker model |
| `standard` | Clear implementation with some judgment: small features, refactors from a spec, tests for named cases | Standard worker model |
| `frontier` | Ambiguous design, architecture, hard debugging, trade-offs, final review of risky changes | **The director** by default; the backend's own frontier model if `frontier_delegate` is enabled |

## Model routing

Providers are often redirected behind the scenes (CC Switch, proxies, custom base URLs). The router reads the **effective** configuration and resolves what backend an agent is really using:

- environment variables: `ANTHROPIC_BASE_URL`, `ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_*_MODEL`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `<PROVIDER>_BASE_URL`, `<PROVIDER>_MODEL`, …
- **Every agent's live config file** — not just Claude and Codex. Each file is parsed as JSON, JSONC (comments allowed), TOML, or YAML, and yields the effective model, backend fingerprints (provider/base URL/model), and the agent's configured model list:
  - `~/.claude/settings.json` (`env`, `modelSettings`) and `~/.codex/config.toml` (`model`, profiles, `model_providers`)
  - `~/.config/opencode/opencode.json`, `~/.openclaw/openclaw.json`, `~/.hermes/config.yaml`, `~/.grok/config.toml`, `~/.codebuddy/settings.json`, `~/.gemini/settings.json`, `~/.copilot/config.json`, `~/.continue/config.yaml`, `~/.config/mimocode/mimocode.jsonc`, plus `~/.<provider>/config.*` / `settings.*` and `~/.config/<provider>/...` for the remaining providers
- **CC Switch** — legacy `~/.cc-switch/config.json` **and** CC Switch v4's `~/.cc-switch/cc-switch.db` (SQLite) + `settings.json`. CC Switch fills in only when the live config files say nothing or point at the local proxy; its env-var names (e.g. `GOOGLE_GEMINI_BASE_URL`) are never mistaken for model ids.

Example: a machine whose `~/.claude/settings.json` points `ANTHROPIC_BASE_URL` at `https://api.deepseek.com/anthropic` with `ANTHROPIC_MODEL=deepseek-flash[1M]` is detected as **backend `deepseek`, model `deepseek-flash`** — and the same reading applies to OpenCode (`deepseek/deepseek-v4-pro` from `opencode.json`), OpenClaw (`deepseek/deepseek-flash`), Hermes (`deepseek-v4-pro` from `config.yaml`), Grok (gateway-mapped `claude-opus-5-5`), CodeBuddy (`gpt-6.1-sol`), and Gemini (via CC Switch when `settings.json` has no model).

Claude Code's extended-context suffix (`deepseek-flash[1M]`) is stripped to the real API model id. Configured models are exposed as `models.configured_models` and merged into `models.known`, together with the agent's native model ids (so Claude Code still lists all Anthropic ids even when redirected to DeepSeek, and Grok keeps xAI ids alongside its gateway model). An explicit `model` is passed through for every provider via its own model flag. When no hints exist, the provider's native backend is assumed (Claude → Anthropic, Codex → OpenAI, Kimi → Moonshot, MiniMax → MiniMax, Gemini → Google, Qwen → Qwen, MiMo → MiMo, Grok → xAI).

### Routing rules

1. **Explicit `model` always wins** — routing rules are bypassed.
2. **DeepSeek backend → `deepseek-flash`** (DeepSeek V4.1 Flash) for cheap and standard workers.
3. **MiniMax backend → `MiniMax-M3.1-Flash`** for cheap and standard workers. `MiniMax-M4` is MiniMax's **frontier** model — it is only used for frontier work and only on the MiniMax backend.
4. **Frontier work stays with the director by default.** With `model_policy.frontier_delegate: true`, a frontier worker uses its **own backend's** frontier model — never another vendor's. `frontier_model` (optional) overrides that choice for every backend.
5. **Other backends** use the catalog for their tier. If a backend has no catalog entry (OpenRouter, local, unknown), no `--model` flag is passed and the CLI's own default is used.

### Current catalog (December 2026)

Every id below is the exact string the vendor's API expects.

| Backend | `cheap` | `standard` | `frontier` (used only when `frontier_delegate: true`) |
| --- | --- | --- | --- |
| `anthropic` | `claude-haiku-5-5` | `claude-sonnet-5-5` | `claude-fable-5-2` |
| `openai` | `gpt-6-luna` | `gpt-6.2-sol` | `gpt-6.2-astra` |
| `deepseek` | `deepseek-flash` | `deepseek-flash` | `deepseek-v4-pro` |
| `minimax` | `MiniMax-M3.1-Flash` | `MiniMax-M3.1-Flash` | `MiniMax-M4` |
| `moonshot` | `kimi-k3.1-pro` | `kimi-k3.1-pro` | `kimi-k3.1-pro` |
| `zhipu` | `glm-5.3-flash` | `glm-5.3` | `glm-5.4` |
| `qwen` | `qwen3.8-flash` | `qwen3.7-plus` | `qwen4-max` |
| `google` | `gemini-4-hydrogen` | `gemini-4-neon` | `gemini-4-carbon` |
| `mimo` | `mimo-v2.6-flash` | `mimo-v2.6-pro` | `mimo-v2.6-pro-ultraspeed` |
| `xai` | `grok-4.3` | `grok-4.6` | `grok-4.7` |
| `openrouter` / `local` / `unknown` | — (CLI default) | — (CLI default) | — |

Known sibling ids (e.g. `claude-opus-5-5`, `claude-mythos-5-2`, `gpt-6.2-astra`, `gpt-6.1-terra`, `MiniMax-M4-Highspeed`, `kimi-k3`, `glm-5.3-flashx`, `qwen3.8-max`, `gemini-4-argon`, `grok-4.5`) are listed per provider by `babysitter_providers`. Note on Claude: Anthropic positions **Fable 5.2** ($8/$40) as the frontier model for the hardest reasoning and **Opus 5.5** ($4/$20) as the recommended default for most coding work; **Mythos 5.2** is the same underlying model with fewer safety layers (check eligibility in your account). To delegate frontier work to Opus 5.5 instead of Fable 5.2, set `catalog.anthropic.frontier` to `claude-opus-5-5`. Model lineups change fast — override anything with `model_policy.catalog`, `deepseek_model`, `minimax_model`, or an explicit `model` on the task.

### How Claude Code and Codex handle models

- **Claude Code** (`claude --model`): accepts the tier aliases `haiku`, `sonnet`, `opus`, `fable`, `mythos` or a full model id — every id is passed through unchanged, so both Anthropic models and redirect targets such as DeepSeek work. Aliases resolve through `ANTHROPIC_DEFAULT_<ALIAS>_MODEL` (in `~/.claude/settings.json` `env` or the shell), and `ANTHROPIC_MODEL` overrides the default for new sessions. Current ids verified from Claude Code 2.1.x: `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`, `claude-mythos-5-2` (plus older 4.x/5.0 ids). Their `models` metadata also exposes `aliases` and keeps every native Anthropic id in `known` even when detection reports backend `deepseek` (for example from `~/.claude/settings.json`). Extended-context suffixes like `deepseek-flash[1M]` are stripped to the real API id when detecting. Claude Code's reasoning effort flag is `--effort low|medium|high|xhigh|max` (supported by our adapter).
- **Codex** (`codex exec -m/--model`): model comes from `-m`, config.toml `model`/profiles, or the built-in catalog. Run `codex debug models` to see the live catalog — Codex 0.171 exposes 14 entries (visible: `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna`, `gpt-5.5`; hidden: Daybreak Blue/Red, `codex-auto-review`). Reasoning effort is passed as `-c model_reasoning_effort="<level>"` (our adapter wires `effort` to this). Calling `babysitter_providers({"probe": true})` includes the live Codex catalog under `models.discovered` and derives the tier models from it, so future model updates don't require editing the static catalog. Static defaults are updated too: cheap `gpt-6-luna`, standard `gpt-6.2-sol`, frontier `gpt-6.2-astra`.

### Policy example

```json
{
  "auto_route": true,
  "default_tier": "cheap",
  "frontier_delegate": false,
  "deepseek_model": "deepseek-flash",
  "minimax_model": "MiniMax-M3.1-Flash",
  "catalog": {"anthropic": {"cheap": "claude-haiku-5-5"}}
}
```

- `frontier_model` is unset by default: each backend uses its own frontier model from the table above. Set it only if you deliberately want one model for frontier work on every backend.
- `tier: "frontier"` without an explicit model is refused for workers unless `frontier_delegate` is true (the director should do that work itself).
- Inspect decisions with `babysitter_model` (`action: "detect" | "resolve" | "policy"`); `babysitter_providers` shows detected backends and per-provider model tiers.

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
- **Naming notes:** ChatGPT is not a separate CLI — the `chatgpt` alias resolves to OpenAI Codex (`@openai/codex`). Oh My Pi (`omp`) and Pi (`pi`) are separate projects. Antigravity's CLI is `agy`; MiniMax's CLI is `mcode`.

## Install

### One-command installer

```bash
# macOS / Linux
bash ./scripts/install.sh

# Windows (PowerShell) — or use the cross-platform Python entry if script policy blocks .ps1
python scripts\install_agents.py
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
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

## MCP tools (16)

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

## Background Agents board

`sidecars/board/` — Antigravity sidecar/aux-pane UI:

- Self-contained light/dark theme (`--ab-*` token namespace, immune to host CSS variables), AA contrast, per-provider colors, status-tinted cards.
- Director badge (`by claude` / `by codex`), model/backend/tier tooltip, active/queued counts, approval cards, update banner, theme/density toggles.
- Audit logs include approval pauses/grants/denials and mode changes (`GATE` tag); responsive row layout for narrow aux panes.
- Keyboard: `j`/`k` select, `a`/`d` approve/deny visible approval only, `/` search, `r` refresh, `1`/`2`/`3` or arrow keys tabs, `Esc` close.

A Claude Code TUI panel lives in `hooks/register.tsx`.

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

## Security notes

- **Model path (`/rpc`) is restricted:** `babysitter_config` refuses allow/deny policy lists, `custom_providers`, `update_repo/channel`, webhook, default models/modes, and `director_defaults`; `babysitter_update apply` and repository overrides require the user path (Background Agents panel `/user/*` or CLI).
- **Approvals are a workflow/user gate:** the director is instructed to ask the user before `babysitter_decide`, but a prompt-injected model is not a hard security boundary against itself. Cross-director decisions are always blocked (even with `scope: "all"`). Review risky work in the panel.
- **Updater fails closed:** release assets must carry a published `sha256:` digest; the repo is pinned to the configured repository; archives are link/traversal/size-checked.
- **Windows shims are never run through `cmd.exe`:** `.cmd`/`.bat` npm shims resolve directly to their node script or executable; child processes are killed as a process tree.
- **Logs boundary:** external log paths must resolve inside known agent session stores and are read as bounded tails.

## Repository layout

```text
VERSION                         single version source (2.0.2)
plugin.json / .claude-plugin/   agent manifests (Antigravity plugin.json; Claude Code plugin.json + marketplace.json)
SKILL.md / skills/babysitter/   director playbooks (non-blocking, routing, model rules)
CLAUDE.md                       contributor/agent engineering guide
TODO.md                         status / roadmap checklist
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

148 tests (Python 3.13 / Node 24):

```bash
python tests/test_babysitter.py     # 37 tests: policy, modes, daemon, MCP e2e
python tests/test_v2.py             # 98 tests: providers/models, updater security, director scoping, inbox, installer, board assets
node --test sidecars/board/state.test.mjs sidecars/board/daemon_api.test.mjs sidecars/board/board_v2.test.mjs   # 19 tests
```

## License

MIT — see [LICENSE](LICENSE).
