# Agent Babysitter

[![Release](https://img.shields.io/github/v/release/JamesonMa/agent-babysitter?label=release)](https://github.com/JamesonMa/agent-babysitter/releases/latest)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.2.1-blue.svg)](VERSION)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![Node](https://img.shields.io/badge/node-20%2B-339933.svg)](https://nodejs.org/)

**Your main coding agent plans the work. Cheap background agents do the grunt work.**

Agent Babysitter is a **fire-and-forget multi-agent orchestrator** for coding-agent CLIs. A **director** — Claude Code, Codex, Antigravity, or any MCP-capable agent — spawns headless **workers** across 27 real coding-agent CLIs, sends each task to a cheap model tier, and keeps working. Results arrive later through a non-blocking inbox or the live **Background Agents** board.

The director stays the frontier brain. Workers are the cheap hands.

[Quick start](#quick-start) · [How it works](#how-it-works) · [Supported agents](#supported-agents) · [Model routing](#model-routing) · [Releases](https://github.com/JamesonMa/agent-babysitter/releases) · [Report an issue](https://github.com/JamesonMa/agent-babysitter/issues)

---

## Why Agent Babysitter?

- **Stop waiting on background agents.** `babysitter_spawn` returns immediately with a session ID. The director never blocks; `babysitter_inbox` tells it what finished, failed, or needs approval.
- **Use the CLIs you already have.** Claude Code, Codex, OpenCode, Kimi, MiniMax, Gemini, Qwen, Copilot, Cursor, Antigravity, Aider, Goose, and more — each with its real headless flags and stream parser.
- **Spend frontier tokens only where they matter.** Mechanical work goes to cheap models (DeepSeek → `deepseek-flash`, MiniMax → `MiniMax-M3.1-Flash`); hard reasoning stays with the director.
- **Works with your existing provider redirects.** If your Claude Code, OpenCode, OpenClaw, Hermes, Grok, or other agent is already pointed at DeepSeek, MiniMax, a gateway, or CC Switch, Agent Babysitter reads that agent's own config, detects the real backend/model, and routes accordingly.
- **Zero package dependencies.** Server, MCP proxy, daemon, installer, and updater are pure Python stdlib. No `pip install`, no `npm install`; the installer only writes config and skill files.
- **Co-directors, isolated.** Run Claude Code and Codex side by side against one daemon; each director only sees and controls its own workers unless it asks for `scope: "all"`.
- **One-click updates from GitHub Releases** with SHA-256 verification, atomic swap, and `state/` preservation.

### Good fits

- Parallel mechanical refactors, renames, codemods, and formatting across many files
- Fanning out test failures or review comments to cheap workers
- Long test/build/log-triage jobs you don't want to babysit
- Multiple coding agents sharing one task board and approval queue

---

## How it works

```mermaid
flowchart LR
    D["Director<br/>Claude Code · Codex · Antigravity · ..."] -->|"MCP tools (babysitter_*)<br/>spawn returns immediately"| P["agent-babysitter<br/>MCP proxy + loopback daemon"]
    P -->|"headless run"| W["Workers<br/>27 CLIs + mock"]
    W -->|"stream events · sessions"| P
    P -->|"babysitter_inbox<br/>non-blocking"| D
    B["Background Agents board<br/>approvals · logs · modes"] --- P
```

1. The **director** calls `babysitter_spawn` (single task or batch) with a provider, prompt, cwd, and optional tier/model.
2. The **MCP proxy** forwards the call to a local **daemon** that owns the async session pool, approvals, director scoping, and persistence under `state/`.
3. A **worker CLI** runs headless in its own process tree. Its output is parsed into normalized events.
4. The director keeps working, then checks `babysitter_inbox` — or the user watches the **Background Agents** board.

Default shared state lives at `~/.agent-babysitter/state`; a development checkout keeps `<repo>/state`.

---

## Quick start

**Requirements:** Python 3.11+ and Node.js 20+ (Node is only needed for the Antigravity board sidecar). Windows, macOS, and Linux are supported. No third-party Python packages. Worker CLIs are installed and authenticated separately — install only the ones you plan to use.

### Option 1 — Claude Code plugin (recommended)

Inside a Claude Code session, run:

```
/plugin install agent-babysitter --marketplace JamesonMa/agent-babysitter
```

Or from your shell:

```bash
claude plugin marketplace add JamesonMa/agent-babysitter
claude plugin install agent-babysitter@agent-babysitter
```

Restart the session. This loads the `babysitter` skill, the `agent-babysitter` MCP server (17 tools), and the Claude Code TUI panel. Claude Code keeps the plugin updated from the marketplace.

### Option 2 — Download from GitHub Releases

1. Open the [latest release](https://github.com/JamesonMa/agent-babysitter/releases/latest) and download the release archive.
2. Extract it and run the installer from the extracted folder:

```bash
# macOS / Linux
python3 scripts/install_agents.py --agent claude --agent codex

# Windows (PowerShell)
python scripts\install_agents.py --agent claude --agent codex
```

Or use the wrappers:

```bash
bash ./scripts/install.sh
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

### Option 3 — Clone from GitHub

```bash
git clone https://github.com/JamesonMa/agent-babysitter.git
cd agent-babysitter
python scripts/install_agents.py --all
```

Replace `--all` with specific agents if you prefer, e.g. `--agent claude --agent codex`.

The installer:

- copies the plugin to `~/.agent-babysitter` (plus legacy trees for Antigravity and Claude Code), using an in-place overlay so running hosts and locked files are not broken;
- preserves existing `state/` and migrates legacy per-tree state into the shared `~/.agent-babysitter/state`;
- seeds shared `providers.json` and `python.json`;
- writes or merges each agent's MCP config (BOM/JSONC-safe, refuses to overwrite malformed configs, validates merged Codex TOML);
- writes `BABYSITTER_DIRECTOR` and the same `BABYSITTER_STATE_DIR` into every generated config.

### Option 4 — Manual MCP config (any MCP-capable agent)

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

### First delegation

Restart your agent session, then ask it to delegate **without waiting**. For example:

> "Delegate the mechanical refactors and test runs to cheap workers in the background, report the session IDs, and don't wait."

> "Spawn three cheap workers to investigate these failing tests in parallel. Check `babysitter_inbox` when done and summarize."

> "Spawn a worker for the rename pass using the DeepSeek model my Claude Code settings already use, and keep going on the API design yourself."

Check progress later with `babysitter_inbox` / `babysitter_status`, or open the Background Agents board.

---

## Task tiers

Give each worker a `tier` so the router knows how much brain power the job deserves:

| Tier | Use for | Routed to |
| --- | --- | --- |
| `cheap` (default) | Mechanical, deterministic work: grep, renames, formatting, test runs, scaffolding, dependency bumps, log triage, codemods, repetitive edits | Cheapest worker model |
| `standard` | Clear implementation with some judgment: small features, refactors from a spec, tests for named cases | Standard worker model |
| `frontier` | Ambiguous design, architecture, hard debugging, trade-offs, final review of risky changes | **The director** by default; the backend's own frontier model if `frontier_delegate` is enabled |

---

## Model routing

Providers are often redirected behind the scenes (CC Switch, proxies, custom base URLs). Agent Babysitter reads the **effective** configuration and resolves what backend each agent is really using:

- **Environment variables:** `ANTHROPIC_BASE_URL`, `ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_*_MODEL`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `<PROVIDER>_BASE_URL`, `<PROVIDER>_MODEL`, …
- **Every agent's live config file** — parsed as JSON, JSONC (comments allowed), TOML, or YAML:
  - `~/.claude/settings.json` (`env`, `modelSettings`) and `~/.codex/config.toml` (`model`, profiles, `model_providers`)
  - `~/.config/opencode/opencode.json`, `~/.openclaw/openclaw.json`, `~/.hermes/config.yaml`, `~/.grok/config.toml`, `~/.codebuddy/settings.json`, `~/.gemini/settings.json`, `~/.copilot/config.json`, `~/.continue/config.yaml`, `~/.config/mimocode/mimocode.jsonc`
  - plus `~/.<provider>/config.*`, `~/.<provider>/settings.*`, and `~/.config/<provider>/...` for the remaining providers
- **CC Switch** — legacy `~/.cc-switch/config.json` **and** CC Switch v4's `~/.cc-switch/cc-switch.db` (SQLite) + `settings.json`. CC Switch fills in only when the live config files say nothing or point at its local proxy.

For example, if `~/.claude/settings.json` points `ANTHROPIC_BASE_URL` at `https://api.deepseek.com/anthropic` with `ANTHROPIC_MODEL=deepseek-flash[1M]`, detection reports **backend `deepseek`, model `deepseek-flash`**. The same reading applies to OpenCode (`deepseek/deepseek-v4-pro` from `opencode.json`), OpenClaw (`deepseek/deepseek-flash`), Hermes (`deepseek-v4-pro` from `config.yaml`), Grok (gateway-mapped `claude-opus-5-6`), CodeBuddy (`gpt-6.1-sol`), and Gemini (via CC Switch when `settings.json` has no model).

Configured models are exposed as `models.configured_models` and merged into `models.known`, together with the agent's native model ids — so Claude Code still lists every Anthropic id even when redirected to DeepSeek, and Grok keeps xAI ids alongside its gateway model. Claude Code's extended-context suffix (`deepseek-flash[1M]`) is stripped to the real API model id. When no hints exist, the provider's native backend is assumed (Claude → Anthropic, Codex → OpenAI, Kimi → Moonshot, MiniMax → MiniMax, Gemini → Google, Qwen → Qwen, MiMo → MiMo, Grok → xAI).

### Routing rules

1. **Explicit `model` always wins** — routing rules are bypassed, and the model id is passed through the provider's own model flag.
2. **DeepSeek backend → `deepseek-flash`** (DeepSeek V4.1 Flash) for cheap and standard workers.
3. **MiniMax backend → `MiniMax-M3.1-Flash`** for cheap and standard workers. `MiniMax-M4` is MiniMax's **frontier** model — only used for frontier work and only on the MiniMax backend.
4. **Frontier work stays with the director by default.** With `model_policy.frontier_delegate: true`, a frontier worker uses its **own backend's** frontier model — never another vendor's. `frontier_model` (optional) overrides that choice for every backend.
5. **Other backends** use the catalog for their tier. If a backend has no catalog entry (OpenRouter, local, unknown), no `--model` flag is passed and the CLI's own default is used.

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

- `frontier_model` is unset by default: each backend uses its own frontier model from the catalog.
- `tier: "frontier"` without an explicit model is refused for workers unless `frontier_delegate` is true (the director should do that work itself).
- Inspect decisions with `babysitter_model` (`action: "detect" | "resolve" | "policy"`); `babysitter_providers` shows detected backends and per-provider model metadata.

<details>
<summary><strong>Current model catalog (December 2026)</strong></summary>

Every id below is the exact string the vendor's API expects.

| Backend | `cheap` | `standard` | `frontier` (used only when `frontier_delegate: true`) |
| --- | --- | --- | --- |
| `anthropic` | `claude-haiku-5-5` | `claude-sonnet-5-6` | `claude-fable-5-2` |
| `openai` | `gpt-6-luna` | `gpt-6.2-sol` | `gpt-6.3-astra` |
| `deepseek` | `deepseek-flash` | `deepseek-flash` | `deepseek-v4-pro` |
| `minimax` | `MiniMax-M3.1-Flash` | `MiniMax-M3.1-Flash` | `MiniMax-M4` |
| `moonshot` | `kimi-k3.1-pro` | `kimi-k3.1-pro` | `kimi-k3.1-pro` |
| `zhipu` | `glm-5.3-flash` | `glm-5.3` | `glm-5.4` |
| `qwen` | `qwen3.8-flash` | `qwen3.7-plus` | `qwen4-max` |
| `google` | `gemini-helium` | `gemini-4-neon` | `gemini-4-carbon` |
| `mimo` | `mimo-v2.6-flash` | `mimo-v2.6-pro` | `mimo-v2.6-pro-ultraspeed` |
| `xai` | `grok-4.3` | `grok-4.6` | `grok-4.7` |
| `openrouter` / `local` / `unknown` | — (CLI default) | — (CLI default) | — |

Known sibling ids (e.g. `claude-opus-5-6`, `claude-mythos-5-2`, `gpt-6.2-astra`, `MiniMax-M4-Highspeed`, `kimi-k3.2-flash`, `glm-5.3-flashx`, `qwen3.8-max`, `grok-4.5`) are listed per provider by `babysitter_providers` with `provider=<name>`.

Recent lineup changes: **GPT-6.3 Astra** (`gpt-6.3-astra`) released Dec 11, 2026 supersedes GPT-6.2 Astra as OpenAI's frontier model; **Gemini Helium** (`gemini-helium`) released Dec 18, 2026 replaces `gemini-4-hydrogen` as Google's cheap tier, and `gemini-4-argon` was retired Dec 15, 2026 (auto-routes to `gemini-4-carbon`). Claude **Opus 5.6** and **Sonnet 5.6** shipped Dec 21, 2026 at 5.5 prices; Kimi **K3.2 Flash** (`kimi-k3.2-flash`) launched Dec 22, 2026 (available in Kimi Code; public API ramp in progress).

Note on Claude: Anthropic positions **Fable 5.2** ($8/$40) as the frontier model for the hardest reasoning and **Opus 5.6** ($4/$20) as the recommended default for most coding work; **Sonnet 5.6** ($2/$10) is the current standard-tier Sonnet; **Mythos 5.2** is the same underlying model as Fable 5.2 with fewer safety layers (check eligibility in your account). To delegate frontier work to Opus 5.6 instead of Fable 5.2, set `catalog.anthropic.frontier` to `claude-opus-5-6`.

Model lineups change fast — override anything with `model_policy.catalog`, `deepseek_model`, `minimax_model`, or an explicit `model` on the task.

</details>

<details>
<summary><strong>How Claude Code and Codex handle models</strong></summary>

- **Claude Code** (`claude --model`): accepts the tier aliases `haiku`, `sonnet`, `opus`, `fable`, `mythos` or a full model id — every id is passed through unchanged, so both Anthropic models and redirect targets such as DeepSeek work. Aliases resolve through `ANTHROPIC_DEFAULT_<ALIAS>_MODEL` (in `~/.claude/settings.json` `env` or the shell), and `ANTHROPIC_MODEL` overrides the default for new sessions. Current ids verified from Claude Code 2.1.355: `claude-haiku-5-5`, `claude-sonnet-5-6`, `claude-opus-5-6`, `claude-fable-5-2`, `claude-mythos-5-2` (plus previous 5.5 and older 4.x/5.0 ids). Their `models` metadata also exposes `aliases` and keeps every native Anthropic id in `known` even when detection reports backend `deepseek`. Claude Code's reasoning effort flag is `--effort low|medium|high|xhigh|max` (supported by our adapter).
- **Codex** (`codex exec -m/--model`): model comes from `-m`, `config.toml` `model`/profiles, or the built-in catalog. Run `codex debug models` to see the live catalog — Codex 0.171 exposed 14 entries (visible: `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna`, `gpt-5.5`; hidden: Daybreak Blue/Red, `codex-auto-review`). GPT-6.3 Astra (`gpt-6.3-astra`, released Dec 11, 2026) is the current frontier model in Codex and the API; `codex debug models` in current releases lists it. Reasoning effort is passed as `-c model_reasoning_effort="<level>"`. Calling `babysitter_providers({"probe": true})` includes the live Codex catalog under `models.discovered` and derives tier models from it, so future model updates don't require editing the static catalog. Static defaults: cheap `gpt-6-luna`, standard `gpt-6.2-sol`, frontier `gpt-6.3-astra`.

</details>

---

## Supported agents

**27 real CLIs + a built-in `mock` provider.** Each is matched against a real npm/PyPI package or documented installer and its headless entry point. You only need to install and authenticate the CLIs you actually want to use as workers; `babysitter_providers` reports what is installed.

| Provider | CLI binary | Package / install | Headless entry |
| --- | --- | --- | --- |
| `claude` | `claude` | `@anthropic-ai/claude-code` | `claude -p … --output-format stream-json` |
| `codex` (alias `chatgpt`) | `codex` | `@openai/codex` | `codex exec … --json` |
| `opencode` | `opencode` | `@opencode/cli` | `opencode run --format json` |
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

Each provider carries a `models` block: `{backend, tiers: {cheap, standard, frontier}, known: [...], detected_model, configured_models, frontier: {owner, delegate_model}}` (plus `discovered` for Codex's live catalog and `aliases` for Claude Code).

- **Experimental adapters** (flags less certain across releases): `cursor`, `agy`, `qoder`, `codebuddy`, `kilo`, `goose`, `amp`, `droid`, `grok`, `mimo`. Override anything with `custom_providers` or `BABYSITTER_CLI_<PROVIDER>`.
- **Not workers:** GUI-only agents with no real headless coding CLI (Windsurf, Zed) are omitted from the worker registry; they may still host the MCP server as directors.
- **Aliases:** `claude-code`, `openai-codex`, `chatgpt`, `chat-gpt`, `open-code`, `kimi-code`, `kimi-cli`, `minimax-code`, `mcode`, `oh-my-pi`, `ohmy-pi`, `pi-code`, `hermes-agent`, `open-claw`, `github-copilot`, `cursor-cli`, `cursor-agent`, `antigravity`, `anti-gravity`, `gemini-cli`, `qwen-code`, `qoder-cli`, `codebuddy-code`, `tencent-codebuddy`, `kilocode`, `kilo-code`, `factory`, `continue-cli`, `mimo-code`, …
- **Naming notes:** ChatGPT is not a separate CLI — the `chatgpt` alias resolves to OpenAI Codex (`@openai/codex`). Oh My Pi (`omp`) and Pi (`pi`) are separate projects. Antigravity's CLI is `agy`; MiniMax's CLI is `mcode`.

---

## Co-directors: Claude Code + Codex side by side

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

---

## MCP tools (17)

| Tool | Purpose |
| --- | --- |
| `babysitter_spawn` | Fire-and-forget spawn of one or a batch of sessions (`provider`, `prompt`, `cwd`, `tier`, `model`, `mode`, …). |
| `babysitter_send` | Follow-up prompt to a managed or external session (accepts `tier`, `mode`). |
| `babysitter_switch_model` | Switch model/effort and optionally continue. |
| `babysitter_set_mode` | Change permission mode for the next turn (`auto` is gated unless the user applies it). |
| `babysitter_status` | Instant snapshot of sessions, slots, counts, model/backend/tier/director. |
| `babysitter_inbox` | **Non-blocking** list of completed/failed/approval-needed sessions; `ack: true` clears the returned page. |
| `babysitter_wait` | Opt-in blocking wait only (never used by default). |
| `babysitter_logs` | Last N parsed events (default 20; each text clipped to 500 chars) from a session or an external JSONL log inside a known session store. |
| `babysitter_discover` | Discover existing sessions across agent session stores. |
| `babysitter_stop` | Stop one session or all active sessions (scoped to director). |
| `babysitter_approvals` | List pending or decided risky approvals. |
| `babysitter_decide` | Approve/deny a pending approval (own director only; cross-director always refused). |
| `babysitter_config` | Update concurrency, default models/modes, `model_policy`, webhook, custom providers, policy regexes. Security-sensitive fields require the user path. |
| `babysitter_providers` | Slim summary of all providers by default (installed, backend/effective model, **model tiers**); pass `provider=<name>` for full CLI path, version, capabilities, modes, known/configured models, and install hints (`probe=true` runs `--version` and Codex's live catalog). |
| `babysitter_model` | Explain detection (`detect`), routing (`resolve`), or policy (`policy`). |
| `babysitter_swarm` | Swarm mode: `create` / `list` / `status` / `board` / `inbox` / `dm` / `post` / `stop` (board/inbox default to 10 items, texts clipped to 1000 chars). |
| `babysitter_update` | GitHub updates: `check` / `status` (read-only), `apply` (user-confirmed, SHA-256 verified). |

**Non-blocking by design:** the director is instructed never to call `babysitter_wait` unless the user explicitly demands it — use `babysitter_inbox` instead.

**Lean toolset for Metered directors:** set `BABYSITTER_TOOLSET=core` in the MCP server env to expose only the 8-tool delegate/check loop (`spawn`, `send`, `status`, `inbox`, `logs`, `stop`, `approvals`, `decide`) — ~5.9 KB of schema instead of ~13.5 KB. The installer sets this for Antigravity; the director playbook keeps its core workflow within those tools and lists the rest under full-toolset extras. `BABYSITTER_TOOLSET=full` (default) keeps all 17 tools. The installer doctor runs a real MCP handshake using each installed tree agent's configured env, so an Antigravity install is checked against the 8-tool core profile.

**Worker usage ledger and caps:** terminal provider events (Claude `result`, Codex `turn.completed`, OpenCode `step_finish`) report token usage and cost when available; sessions accumulate totals plus a per-UTC-day bucket shown in `babysitter_status`, `babysitter_swarm` status, the board drawer, and result cards. Configure `session_token_cap`, `daily_token_cap`, `session_cost_cap`, `daily_cost_cap` via `babysitter_config` (0 = unlimited); caps are checked before each new prompt/DM and the refused turn reports the cap reached. Providers that do not report usage show unknown.

---

## Swarm mode — workers that talk to each other

`babysitter_spawn` gives you independent workers. **Swarm mode** gives you a *team*: a named group of
workers that share a board, message each other directly, and keep talking in the background.

- **A shared board.** Any member posts a note; every member can read it. A post is passive — it wakes
  nobody, so a busy swarm cannot storm itself.
- **1-to-1 messages.** A DM wakes the recipient for another turn. That is the only thing that starts
  a new model call.
- **Continuous chat.** A swarm member's session goes `live` between turns — idle but *resumable* —
  so the next message continues the same conversation instead of starting from nothing.
- **Works on every provider.** Members talk through a small CLI the daemon injects into their
  environment, so no MCP support is required from the underlying CLI.

```json
{"action": "create", "name": "auth-refactor", "members": [
  {"name": "scout", "provider": "codex", "role": "researcher", "prompt": "Find where the session cookie is set."},
  {"name": "fixer", "provider": "claude", "role": "implementer", "prompt": "Fix the cookie expiry bug once you know where it is."}
]}
```

The director can join in: `action: "dm"` messages a member (waking it), `action: "post"` adds a board
note, `action: "inbox"` reads what the workers sent you. The **Swarm** tab in the board shows the
members, the board and the messages addressed to you.

**What keeps a swarm honest.** A member gets a scoped token for its own swarm, so it can only act as
itself and cannot reach another swarm or the director's tools. A message that trips the risky-command
policy pauses for **your** approval exactly like a director prompt — a peer cannot turn another
worker into running something destructive without you seeing it. The swarm's turn budget
(`swarm_turn_budget`, default 40 wake-ups) and the per-session `max_turns` cap the cost, and a swarm
that goes quiet for `swarm_idle_timeout` (default 30 min) is closed automatically — a swarm with a
member in the middle of a turn is not considered idle.

A provider without a resume flag (`kilo`, `cline`, `aider`, `amp`, `droid`, `grok`) still
works as a swarm member, but each turn starts with a fresh context — the board is where it keeps what
it learned.

---

## Background Agents board

`sidecars/board/` — Antigravity sidecar/aux-pane UI for watching and steering workers:

- **At a glance:** provider/model catalog side pane, director badges (`by claude` / `by codex`), model/backend/tier tooltip, active/queued counts.
- **Control:** approve, deny, stop, send prompts, switch modes, read live logs, and see an update banner.
- **Swarm tab:** swarm picker, members with role and provider, the shared board, and the messages addressed to you — post a note or DM a member (a DM wakes them).
- **Readable anywhere:** self-contained light/dark theme (`--ab-*` token namespace, immune to host CSS variables), AA contrast, per-provider colors, status-tinted cards, theme/density toggles, responsive row layout.
- **Audit trail:** approval pauses/grants/denials and mode changes are logged (`GATE` tag).
- **Keyboard:** `j`/`k` select, `a`/`d` approve/deny the visible approval only, `/` search, `r` refresh, `1`/`2`/`3`/`4` or arrow keys tabs, `Esc` close.

A Claude Code TUI panel lives in `hooks/register.tsx`.

---

## Configuration, state, and custom providers

### State directory

- Installed trees / board: `~/.agent-babysitter/state` (override with `BABYSITTER_STATE_DIR`).
- Development checkout: `<repo>/state` unless `BABYSITTER_STATE_DIR` is set.
- Contains `sessions.json`, `approvals.json`, `config.json`, `providers.json`, `update_status.json`, `swarms.json`, `swarm_tokens.json`, and `logs/`.

### Custom providers (wire any CLI)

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

---

## GitHub releases and auto-updates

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
- Releases: <https://github.com/JamesonMa/agent-babysitter/releases>

---

## Security model

- **Model path (`/rpc`) is restricted:** `babysitter_config` refuses `permission_mode`, allow/deny policy lists, `custom_providers`, `update_repo/channel/auto_check/check_interval`, webhook, default models/modes, and `director_defaults`; `babysitter_update apply` and repository overrides require the user path (Background Agents panel `/user/*` or CLI).
- **Approvals are a workflow/user gate:** the director is instructed to ask the user before `babysitter_decide`, but a prompt-injected model is not a hard security boundary against itself. Cross-director decisions are always blocked (even with `scope: "all"`). Review risky work in the panel.
- **Updater fails closed:** release assets must carry a published `sha256:` digest; the repo is pinned to the configured repository; archives are link/traversal/size-checked.
- **Windows shims are never run through `cmd.exe`:** `.cmd`/`.bat` npm shims resolve directly to their node script or executable; child processes are killed as a process tree.
- **Logs boundary:** external log paths must resolve inside known agent session stores and are read as bounded tails.
- **Secrets stay out of detection hints:** API keys/tokens in agent configs are skipped and never surfaced in provider metadata.

---

## Installer reference

With no flags the installer auto-detects installed agents (falls back to Antigravity if none). Explicit choices:

```bash
python scripts/install_agents.py --agent claude --agent codex
python scripts/install_agents.py --all
python scripts/install_agents.py --claude        # legacy: Antigravity + Claude Code
python scripts/install_agents.py --list
python scripts/install_agents.py --doctor --all  # verify configs + MCP handshake
python scripts/install_agents.py --dry-run --all
```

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

---

## Troubleshooting & FAQ

<details>
<summary><strong>Do I need to install all 27 agent CLIs?</strong></summary>

No. Install and authenticate only the workers you plan to use, plus whichever agent(s) you want as directors. `babysitter_providers` shows what is installed and which binaries are missing. The `mock` provider works out of the box for trying the flow without any real worker CLI.

</details>

<details>
<summary><strong>Why does it say my Claude Code is using DeepSeek?</strong></summary>

Because detection reads your live config: if `~/.claude/settings.json` sets `ANTHROPIC_BASE_URL` to a DeepSeek endpoint and `ANTHROPIC_MODEL` to `deepseek-flash[1M]` (or CC Switch points you there), that is what the CLI will actually call. You can still pass an explicit `model` to override routing, and all native Claude ids remain in `models.known`. Check with `babysitter_model` (`action: "detect"`).

</details>

<details>
<summary><strong>Does Agent Babysitter store or copy my API keys?</strong></summary>

No. It reads each agent's own config files to learn model/provider/base-URL hints, skips secret-named keys and env tokens, and never writes credentials into its state. Worker CLIs keep using their own existing authentication.

</details>

<details>
<summary><strong>Where are sessions, approvals, and config stored?</strong></summary>

In `~/.agent-babysitter/state` (or `BABYSITTER_STATE_DIR`): `sessions.json`, `approvals.json`, `config.json`, `providers.json`, `update_status.json`, `swarms.json`, `swarm_tokens.json`, and `logs/`. A development checkout uses `<repo>/state` instead unless overridden.

</details>

<details>
<summary><strong>Why didn't my agent wait for the worker to finish?</strong></summary>

That is the point. `babysitter_spawn` is fire-and-forget; the director gets session IDs and continues, then uses `babysitter_inbox` to collect completed, failed, or approval-needed work. `babysitter_wait` exists for explicit user-requested waits only.

</details>

<details>
<summary><strong>How do updates work?</strong></summary>

Use the Claude Code plugin marketplace, download a newer GitHub release, or run `babysitter_update` / `python server/updater.py check|apply`. Automatic apply requires a release asset with a published SHA-256 digest and runs only on the user path.

</details>

<details>
<summary><strong>An agent is installed but shows "experimental" — what does that mean?</strong></summary>

Its headless CLI flags are less certain across releases. Check `babysitter_providers` for capabilities and install hints, or override the binary with `BABYSITTER_CLI_<PROVIDER>` / define a `custom_providers` entry.

</details>

---

## Development & contributing

Contributions are welcome — bug reports, provider fixes, docs, and board improvements. Please open an issue or PR on [GitHub](https://github.com/JamesonMa/agent-babysitter).

### Repository layout

```text
VERSION                         single version source (2.2.1)
plugin.json / .claude-plugin/   agent manifests (Antigravity plugin.json; Claude Code plugin.json + marketplace.json)
SKILL.md / skills/babysitter/   director playbooks (non-blocking, routing, model rules)
CLAUDE.md                       contributor/agent engineering guide
TODO.md                         status / roadmap checklist
server/
  babysitter_mcp.py             17-tool MCP stdio proxy
  daemon.py                     loopback daemon + /user/* actions
  manager.py                    core session pool, spawn/send/turns, director scoping, persistence
  swarm_ops.py                  swarm members, board, DMs, wakeups, lifecycle
  approval_ops.py               approval queue (create/list/decide)
  config_ops.py                 configuration, model reports, updater
  session_ops.py                status, logs, wait, stop, inbox
  tool_api.py                   MCP tool + panel action dispatch
  records.py                    shared compact-record helpers
  swarm.py                      swarm store (members, board, DMs, per-member tokens)
  swarm_cli.py                  worker-facing swarm CLI
  models.py                     backend detection + cost-aware model policy
  providers.py                  declarative registry for 27 real CLIs + mock
  updater.py                    GitHub auto-updater (check/apply/status)
  policy.py                     risky-action approval rules
  paths.py                      shared state-dir resolution
sidecars/board/                 Background Agents sidecar UI (app.js, process_view.js, swarm_panel.js, styles.css, state.mjs, main.mjs)
hooks/register.tsx              Claude Code TUI panel
scripts/
  install_agents.py             cross-agent installer + doctor
  install.ps1 / install.sh      thin wrappers
tests/                          Python + Node test suites
```

### Running tests

248 tests (Python 3.13 / Node 24):

```bash
python tests/test_babysitter.py     # 38 tests: policy, modes, daemon, MCP e2e
python tests/test_v2.py             # 163 tests: providers/models, updater security, director scoping, inbox, installer, board assets, swarms
python tests/test_swarm_http.py     # 3 tests: worker CLI over the real daemon HTTP surface
node --test sidecars/board/state.test.mjs sidecars/board/daemon_api.test.mjs sidecars/board/board_v2.test.mjs sidecars/board/swarm_panel.test.mjs sidecars/board/process_view.test.mjs   # 44 tests
```

Useful checks before opening a PR:

```bash
node --check sidecars/board/app.js
node --check sidecars/board/swarm_panel.js
node --check sidecars/board/process_view.js
python -m py_compile server/*.py scripts/install_agents.py tests/*.py
python scripts/install_agents.py --list
python scripts/install_agents.py --dry-run --all
```

See [CLAUDE.md](CLAUDE.md) for architecture invariants, security boundaries, model rules, and installer/board contracts. [TODO.md](TODO.md) tracks completed and planned work.

### Adding a provider or model

- Add the real `ProviderSpec` in `server/providers.py` with its real CLI binary, headless flags, stream parser, and model flag.
- Add its backend/model ids to `DEFAULT_CATALOG` / `KNOWN_MODELS` in `server/models.py` and a live config path to `PROVIDER_CONFIG_FILES`.
- If it has a UI color, add the `--ab-p-<provider>` tokens (light/dark), `.provider-badge[data-provider="<name>"]`, and update provider test lists.
- Run the test suites and update docs/SKILL.md examples when behavior changes.

---

## License

MIT — see [LICENSE](LICENSE).
