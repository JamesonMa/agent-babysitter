# CLAUDE.md — Agent Babysitter

Guidance for Claude Code working in this repository.

## Project overview

Agent Babysitter is a fire-and-forget multi-agent orchestrator. A director agent (Claude Code, Codex, Antigravity, ...) calls MCP tools (`babysitter_*`) to spawn headless workers across 27 coding-agent CLIs, route them to cheap models, and monitor them without blocking.

Terminology: the **director** (the "babysitter" in the plugin name) is the agent that plans the work and directs subagents; **workers** are the spawned headless agents it delegates to.

Architecture:

- `server/babysitter_mcp.py` — JSON-RPC 2.0 stdio MCP proxy (16 tools). Reads `BABYSITTER_DIRECTOR` from env and forwards every `/rpc` call to the daemon.
- `server/daemon.py` — loopback HTTP daemon owning all sessions; `/rpc` (model path, gates + director scoping) and `/user/<action>` (panel/user path, trusted).
- `server/manager.py` — async session pool, non-blocking inbox, approvals, director ownership/scoping/defaults, persistence under `state/`.
- `server/providers.py` — declarative `ProviderSpec` registry for real CLIs + `mock`; command building, stream parsing, session discovery, provider catalog.
- `server/models.py` — backend detection (env, settings, Codex TOML, CC Switch legacy `config.json` + v4 SQLite `cc-switch.db`) and cost-aware routing policy. `DEFAULT_CATALOG` / `KNOWN_MODELS` must hold real, current vendor model ids.
- `server/updater.py` — GitHub Releases auto-updater (requires published SHA-256 digest, pinned repo, user-only apply, target-version verification, atomic swap with overlay fallback for Windows locks, preserves `state/` + `.claude/` + `.env*`).
- `server/paths.py` — shared state-dir resolver: env `BABYSITTER_STATE_DIR` > dev checkout `<repo>/state` > shared `~/.agent-babysitter/state` for installed trees/board.
- `sidecars/board/` — Antigravity "Background agents" web UI (`index.html`, `app.js`, `styles.css`, `state.mjs`, `main.mjs`).
- `hooks/register.tsx`, `types/index.d.ts` — Claude Code TUI panel + TS contract.
- `scripts/install_agents.py` — cross-agent installer/doctor (wrappers: `install.ps1`, `install.sh`).
- `SKILL.md`, `skills/babysitter/SKILL.md` — director playbooks.
- `tests/test_babysitter.py`, `tests/test_v2.py`, `sidecars/board/*.test.mjs` — test suites.

## Commands

```bash
# Tests (all must pass)
python tests/test_babysitter.py
python tests/test_v2.py
node --test sidecars/board/state.test.mjs sidecars/board/daemon_api.test.mjs sidecars/board/board_v2.test.mjs

# Syntax/compile
node --check sidecars/board/app.js
python -m py_compile server/*.py scripts/install_agents.py tests/*.py

# Installer (writes configs; never installs CLI packages)
python scripts/install_agents.py --list
python scripts/install_agents.py --agent claude --agent codex
python scripts/install_agents.py --agent antigravity
python scripts/install_agents.py --doctor --agent antigravity
python scripts/install_agents.py --dry-run --all

# Updater
python server/updater.py status
python server/updater.py check
python server/updater.py apply --force
```

## Core invariants / gotchas

- **Non-blocking by default — NEVER wait**: `babysitter_spawn` returns immediately; the director never waits on workers. `babysitter_wait` is discouraged and must not be called unless the user explicitly demands it; use `babysitter_inbox` instead. Keep skills/descriptions aligned.
- **Security boundaries (review-hardened)**: model path `/rpc` cannot mutate `extra_allow/deny_patterns`, `custom_providers`, `update_repo/channel/auto_check`, `notify_webhook_url`, `default_models/modes`, `permission_mode`, or `director_defaults` (`update_config(..., trusted=False)` refuses them); `babysitter_update apply` is user-path only; model-path `babysitter_logs external_log_path` is restricted to known session stores; `scope: "all"` cannot decide another director's approval; clients without `BABYSITTER_DIRECTOR` see only unowned sessions. The approval gate remains a workflow/user gate (model-path `babysitter_decide` is still callable after asking the user) — not a sandbox against a prompt-injected director.
- **Windows shims**: never launch `.cmd`/`.bat` through `cmd.exe` (injection/spaces); `providers._resolve_batch_shim` resolves npm shims to node+script/exe; child shutdown uses tree-kill (`taskkill /T /F`).
- **Model rules**: DeepSeek backend → `deepseek-flash`; MiniMax backend → `MiniMax-M3.1-Flash`; frontier work stays with the director, and with `frontier_delegate` uses the backend's *own* frontier model (MiniMax → `MiniMax-M4`, Anthropic → `claude-fable-5-2`, OpenAI → `gpt-6.2-astra`, DeepSeek → `deepseek-v4-pro`, Moonshot → `kimi-k3.1-pro`, Zhipu → `glm-5.4`, Qwen → `qwen4-max`, Google → `gemini-4-carbon`, MiMo → `mimo-v2.6-pro-ultraspeed`, xAI → `grok-4.7`). `model_policy.frontier_model` overrides that; leave it unset. M4 is MiniMax's frontier model — never a global default. Explicit `model` always wins. Keep `DEFAULT_CATALOG`/`KNOWN_MODELS` on real, current ids verified against the CLIs (Dec 21, 2026): Claude Code 2.1.x aliases `haiku|sonnet|opus|fable|mythos` (+ `ANTHROPIC_DEFAULT_<ALIAS>_MODEL`; ids `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`, `claude-mythos-5-2`); Codex 0.171 `codex debug models` catalog (cheap `gpt-6-luna`, standard `gpt-6.2-sol`, frontier `gpt-6.2-astra`; **never** a made-up `gpt-6.3-astra`). `models.discover_cli_models("codex")` provides the live catalog; `babysitter_providers(probe=true)` attaches it under `models.discovered` and derives tiers from it. Codex effort passes via `-c model_reasoning_effort="<level>"`. Each provider exposes `models: {backend, tiers, known, detected_model, configured_models, frontier}`. Detection reads every agent's live config files uniformly (`PROVIDER_CONFIG_FILES` + `_parse_config_file`: JSON/JSONC/TOML/YAML, plus CC Switch fallback) — Claude `~/.claude/settings.json`, Codex `~/.codex/config.toml`, OpenCode `~/.config/opencode/opencode.json`, OpenClaw `~/.openclaw/openclaw.json`, Hermes `~/.hermes/config.yaml`, Grok `~/.grok/config.toml`, CodeBuddy, Gemini, Copilot (JSONC), etc. Configured models merge into `known` and the provider's native ids stay listed even when redirected (e.g. Claude→DeepSeek).
- **Real CLIs only in `providers.py`**: `chatgpt` is an alias of `codex` (no separate provider); `pi` (`@mariozechner/pi-coding-agent`) and `omp` (`@oh-my-pi/pi-coding-agent`) are separate; Antigravity binary is `agy`; MiniMax is `mcode`; Kimi is `kimi` (`@moonshot-ai/kimi-code`). Don't add GUI-only agents without a real headless CLI as workers. Adapters with less-certain flags stay `experimental=True`.
- **Director ownership**: sessions carry `director` (from `BABYSITTER_DIRECTOR` env in MCP configs). `status`/`inbox`/`approvals`/`logs`/`send`/`set_mode`/`switch_model`/`stop`/`wait` are scoped to the caller by default; `scope: "all"` widens. `director_defaults` supports per-director `tier`, `cwd`, `default_mode`, `max_concurrent`. Keep installer-written configs setting `BABYSITTER_DIRECTOR`.
- **Chain-avoidance / review fixes**: `GATED_MODES=("auto",)` gates `set_mode` and `send(mode="auto")`; stopped turns are awaited/cancelled with per-turn tokens; pause transitions set `acknowledged=False`/`finished_at`/webhook; external logs bounded + allowlisted; daemon wait/update timeouts sized per tool and idle-exit only when no active sessions/clients; malformed JSON bodies return structured 400; POSIX state dir 0700 / daemon.json 0600; `_load_json` backs up corrupt files.
- **CSS token namespace**: all board CSS custom properties must use `--ab-*` (e.g. `--ab-muted`, `--ab-p-<provider>`). Antigravity's preload sets host tokens inline on `<html>` (`--muted`, `--border`, `--accent`, `--warning`, `--success`, ...) which otherwise override same-named variables. `body` colors/fonts use `!important` to beat the host inline style. Adding a provider requires: token in light/dark palettes, `.provider-badge[data-provider="<name>"]` rule, provider entry in `providers.py`, and test list updates.
- **Windows lock safety**: Antigravity keeps a cwd lock on `sidecars/board`. The installer updates files in place (overlay + retries) instead of deleting the tree; the updater falls back from atomic move-swap to overlay when a directory is locked. Never `rmtree` the installed plugin dir blindly; preserve `state/`.
- **Installer hygiene**: no CLI package `npm install`/`npx` during tests or installs; only write config/skill files. `EXCLUDES` skips `.git`, `state`, `__pycache__`, `node_modules`, `.pytest_cache`, `.claude`, `.ppt/.pptx`. Every generated MCP config gets `BABYSITTER_DIRECTOR` + the same `BABYSITTER_STATE_DIR` (`~/.agent-babysitter/state`); installer seeds shared `providers.json` + `python.json`, and migrates legacy per-tree `state/` into shared state without deleting it. JSON merges strip BOM/support Zed JSONC and abort without overwriting malformed configs; Codex TOML strips both marker-managed and unmarked `[mcp_servers.agent-babysitter*]` tables and validates with `tomllib`.
- **Version**: `VERSION` at repo root is the single source (also mirrored in `plugin.json`, `.claude-plugin/plugin.json`, MCP `serverInfo`). Update together.
- **State directory**: `state/` under plugin root or `BABYSITTER_STATE_DIR`; contains `sessions.json`, `approvals.json`, `config.json`, `providers.json`, `update_status.json`, `logs/`. Tests always use temp dirs and `BABYSITTER_DISABLE_UPDATE_CHECK=1`.
- **Board static contract**: tests assert no host `var(--background/--foreground)`, namespaced tokens, contrast ratios, provider badge rules, `director-badge`, `legend-models`, density/theme controls, and JS syntax. Update those tests if UI changes intentionally.
- **Model/tool schemas**: adding/removing MCP tools or properties requires updating `server/babysitter_mcp.py` `TOOLS` and the tool-count assertions in `tests/test_babysitter.py` / `tests/test_v2.py`.

## Workflow expectations

- Run the three test suites above after backend/provider/board changes; current expected totals: `test_babysitter.py` 37, `test_v2.py` 98, Node 19 (154 total); content-edit docs check only.
- Keep changes focused; do not install external packages or modify the user's agent configs unless asked.
- Do not commit generated state, local `.claude/` settings, or the unrelated `.ppt` file (gitignored).
