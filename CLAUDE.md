# CLAUDE.md — Agent Babysitter

Guidance for Claude Code working in this repository.

## Project overview

Agent Babysitter is a fire-and-forget multi-agent orchestrator. A director agent (Claude Code, Codex, Antigravity, ...) calls MCP tools (`babysitter_*`) to spawn headless workers across 27 coding-agent CLIs, route them to cheap models, and monitor them without blocking.

Architecture:

- `server/babysitter_mcp.py` — JSON-RPC 2.0 stdio MCP proxy (16 tools). Reads `BABYSITTER_DIRECTOR` from env and forwards every `/rpc` call to the daemon.
- `server/daemon.py` — loopback HTTP daemon owning all sessions; `/rpc` (model path, gates + director scoping) and `/user/<action>` (panel/user path, trusted).
- `server/manager.py` — async session pool, non-blocking inbox, approvals, director ownership/scoping/defaults, persistence under `state/`.
- `server/providers.py` — declarative `ProviderSpec` registry for real CLIs + `mock`; command building, stream parsing, session discovery, provider catalog.
- `server/models.py` — backend detection (env, settings, Codex TOML, CC Switch) and cost-aware routing policy.
- `server/updater.py` — GitHub Releases auto-updater (atomic swap with overlay fallback for Windows locks, checksum verify, state preservation).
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

- **Non-blocking by default**: `babysitter_spawn` returns immediately; never make the director wait on workers. `babysitter_wait` is opt-in only; use `babysitter_inbox` instead. Keep skills/descriptions aligned.
- **Model rules**: DeepSeek backend → `deepseek-flash`; MiniMax backend → `m3.1-flash` (M3.1 Flash, not F3.1); frontier intelligence → director itself, `m4` only via `frontier_delegate`/explicit `model`. Explicit `model` always wins. Each provider exposes `models: {backend, tiers, known, detected_model, frontier}`.
- **Real CLIs only in `providers.py`**: `chatgpt` is an alias of `codex` (no separate provider); `pi` (`@mariozechner/pi-coding-agent`) and `omp` (`@oh-my-pi/pi-coding-agent`) are separate; Antigravity binary is `agy`; MiniMax is `mcode`; Kimi is `kimi` (`@moonshot-ai/kimi-code`). Don't add GUI-only agents without a real headless CLI as workers. Adapters with less-certain flags stay `experimental=True`.
- **Director ownership**: sessions carry `director` (from `BABYSITTER_DIRECTOR` env in MCP configs). `status`/`inbox`/`approvals`/`logs`/`send`/`set_mode`/`switch_model`/`stop`/`wait` are scoped to the caller by default; `scope: "all"` widens. `director_defaults` supports per-director `tier`, `cwd`, `default_mode`, `max_concurrent`. Keep installer-written configs setting `BABYSITTER_DIRECTOR`.
- **CSS token namespace**: all board CSS custom properties must use `--ab-*` (e.g. `--ab-muted`, `--ab-p-<provider>`). Antigravity's preload sets host tokens inline on `<html>` (`--muted`, `--border`, `--accent`, `--warning`, `--success`, ...) which otherwise override same-named variables. `body` colors/fonts use `!important` to beat the host inline style. Adding a provider requires: token in light/dark palettes, `.provider-badge[data-provider="<name>"]` rule, provider entry in `providers.py`, and test list updates.
- **Windows lock safety**: Antigravity keeps a cwd lock on `sidecars/board`. The installer updates files in place (overlay + retries) instead of deleting the tree; the updater falls back from atomic move-swap to overlay when a directory is locked. Never `rmtree` the installed plugin dir blindly; preserve `state/`.
- **Installer hygiene**: no CLI package `npm install`/`npx` during tests or installs; only write config/skill files. `EXCLUDES` skips `.git`, `state`, `__pycache__`, `node_modules`, `.pytest_cache`, `.claude` (project-local settings). Master copy lives at `~/.agent-babysitter`; Antigravity/Claude keep their legacy trees.
- **Version**: `VERSION` at repo root is the single source (also mirrored in `plugin.json`, `.claude-plugin/plugin.json`, MCP `serverInfo`). Update together.
- **State directory**: `state/` under plugin root or `BABYSITTER_STATE_DIR`; contains `sessions.json`, `approvals.json`, `config.json`, `providers.json`, `update_status.json`, `logs/`. Tests always use temp dirs and `BABYSITTER_DISABLE_UPDATE_CHECK=1`.
- **Board static contract**: tests assert no host `var(--background/--foreground)`, namespaced tokens, contrast ratios, provider badge rules, `director-badge`, `legend-models`, density/theme controls, and JS syntax. Update those tests if UI changes intentionally.
- **Model/tool schemas**: adding/removing MCP tools or properties requires updating `server/babysitter_mcp.py` `TOOLS` and the tool-count assertions in `tests/test_babysitter.py` / `tests/test_v2.py`.

## Workflow expectations

- Run the three test suites above after backend/provider/board changes; content-edit docs check only.
- Keep changes focused; do not install external packages or modify the user's agent configs unless asked.
- Do not commit generated state, local `.claude/` settings, or the unrelated `.ppt` file (gitignored).
