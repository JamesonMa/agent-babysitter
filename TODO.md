# Agent Babysitter — Project TODO (v2.0.1 status)

Legend: `[x]` shipped & tested, `[~]` partially shipped, `[ ]` deferred.

## 0. Non-blocking orchestration — DONE
- [x] Fire-and-forget spawn: returns immediately with session IDs + `non_blocking: true`.
- [x] `babysitter_wait` demoted to opt-in only; skills/tool descriptions forbid waiting by default.
- [x] Non-blocking completion inbox (`babysitter_inbox`, `ack` clears) + optional webhook (`notify_webhook_url`).
- [x] Task-router rubric + `tier` (`cheap` / `standard` / `frontier`) in skills, spawn, send, config.
- [x] Async approvals never block the director.
- [~] Guardrails: `max_turns` per-session cap shipped; token/cost accounting deferred (CLI streams don't expose reliable usage across all 27 providers).

## 1. Auto-updater — DONE
- [x] Single `VERSION` source + manifests in sync; version in `/health`/state.
- [x] GitHub Releases check with semver, `stable`/`beta` channels, auth token, caching, git-tag fallback, offline degradation.
- [x] Safe apply: archive download, SHA-256 digest verify when published, zip/tar extraction with traversal guard, staging validation, atomic swap preserving `state/`, `.git/`, `node_modules/`, rollback on failure.
- [x] Daemon restart after swap (delayed stop; next tool call starts updated code).
- [x] Surfaces: `babysitter_update` (`check`/`apply`/`status`), `server/updater.py` CLI, board update banner + Install button, config `update_repo`/`update_channel`/`update_auto_check`/`update_check_interval`.
- [x] Tests: semver, channels, prereleases, up-to-date, error paths, zip/tar apply, HTTP download, checksum mismatch, zip-slip, invalid archive, state preservation, downgrade refusal, force reinstall.

## 2. Every coding agent as a worker — DONE (experimental adapters flagged)
- [x] Declarative `ProviderSpec` registry (28 entries incl. mock): 27 real CLIs + mock, verified against npm/PyPI packages and installed `--help`/docs. ChatGPT fused into `codex` alias; Oh My Pi (`omp`) split from Pi (`pi`); Antigravity binary is `agy`; added CodeBuddy, Qoder CLI, Kilo Code, Grok CLI, MiMo Code; removed GUI-only Windsurf/Zed workers.
- [x] Aliases (`oh-my-pi`→`omp`, `kimi-code`→`kimi`, `cursor-cli`→`cursor`, `github-copilot`→`copilot`, ...).
- [x] `babysitter_providers` tool: installed/CLI/version/capabilities/modes/install hints/detected backend.
- [x] Requested P0 agents: Claude Code, Codex, OpenCode, Kimi Code, ChatGPT, MiniMax Code, Pi/Oh My Pi/Pi Code, Hermes, OpenClaw, GitHub Copilot CLI, Cursor CLI, Antigravity.
- [x] Broad P1 sweep: Gemini, Qwen, Aider, Crush, Goose, Amp, Droid, Cline, Continue, OpenHands.
- [x] Generic `custom_providers` config + `BABYSITTER_CLI_<PROVIDER>` launch override.
- [x] Stream fixtures + per-provider parsers (claude/codex/opencode/gemini/cursor/copilot/kimi/...), discovery across stores, mode refusal contract.
- [~] Verified adapters: `claude`, `codex`, `opencode`, `mock` plus docs/help-checked flags for Kimi, MiniMax (`mcode`), Pi, Oh My Pi, Hermes, OpenClaw, Copilot CLI, Gemini, Qwen, Cline, Continue, Crush, Aider, OpenHands. Less-certain adapters (`cursor`, `agy`, `qoder`, `codebuddy`, `kilo`, `goose`, `amp`, `droid`, `grok`, `mimo`) stay marked `experimental`.
- [ ] Deferred: niche GUI-only agents without a real headless/IPC interface (Roo, Cody, Trae, Kiro, Jules).

## 3. Model detection & model-picking rules — DONE
- [x] Effective-config resolver: env vars, `~/.claude/settings.json`, `~/.codex/config.toml`, CC Switch (legacy `~/.cc-switch/config.json` + v4 `~/.cc-switch/cc-switch.db` + `settings.json`), `~/.<provider>/config.*`; live config files win over stale CC Switch rows.
- [x] Backend fingerprinting (deepseek/minimax/moonshot/zhipu/qwen/google/mimo/xai/openrouter/anthropic/openai/local).
- [x] Rule 1: DeepSeek → `deepseek-flash`. Rule 2: MiniMax → `MiniMax-M3.1-Flash`. Rule 3: frontier → director itself; with `frontier_delegate`, workers use their own backend's frontier model (MiniMax → `MiniMax-M4`, Anthropic → `claude-fable-5-2`, OpenAI → `gpt-6.2-astra`, DeepSeek → `deepseek-v4-pro`, …). Rule 4: cheap default workers.
- [x] Configurable `model_policy` (auto_route, default_tier, frontier_delegate, frontier_model, deepseek_model, minimax_model, catalog) + routing decision logged per session.
- [x] `babysitter_model` (`detect` / `resolve` / `policy`) + tests including CC Switch redirects.
- [x] Per-provider `models` metadata everywhere (`provider_catalog`, `provider_info`, `babysitter_providers`, board legend): `{backend, tiers: cheap/standard/frontier, known, detected_model, frontier owner/delegate}`.
- [ ] Deferred: live `/models` catalog refresh from provider APIs.

## 4. UX enhancement — DONE
- [x] Root-caused & fixed "gray until hover": removed host `--background`/`--foreground` leakage, explicit complete light/dark palettes, resting-state contrast, repaint invalidation for WebView stale paints.
- [x] WCAG contrast verified programmatically for all tokens (fg/muted/status/provider colors) in both themes.
- [x] Provider colors for all 27 providers; status-tinted cards; inline glyphs; hover only intensifies.
- [x] Theme toggle (persisted), compact density toggle (persisted), version tag, update banner with Install button.
- [x] Keyboard shortcuts (`j`/`k`, `a`/`d`, `/`, `r`, `1`/`2`/`3`, `Esc`), focus-visible, ARIA, `prefers-reduced-motion`, scroll preservation, dynamic provider pills + mode/install legend.
- [x] Model/backend/tier shown on cards (title tooltip); live logs + incremental append.
- [x] Claude Code TUI panel shows backend/tier.
- [ ] Deferred: in-panel settings drawer (configuration stays in `babysitter_config`/config file).

## 5. Prompts, skills, descriptions, install — DONE
- [x] Both `SKILL.md` files rewritten: fire-and-forget, never wait, task router, model rules, all agents, tool workflow, reporting format.
- [x] MCP tool descriptions/schemas updated with 16 tools (spawn/send/status/wait/inbox/providers/model/update/config).
- [x] `scripts/install_agents.py` cross-agent installer: auto-detect, per-agent MCP config formats (JSON `mcpServers`, OpenCode, Codex TOML blocks, Zed context_servers, Claude plugin), skill copies, idempotent merges, `--list`, `--dry-run`, `--doctor` (MCP handshake verification).
- [x] Thin `install.ps1` (PowerShell switch mapping incl. legacy `-Claude`) and `install.sh` wrappers.
- [x] README rewritten with all install targets, model policy, updater, custom providers, board features.
- [x] Plugin manifests in sync with `VERSION` (2.0.1) — Antigravity `plugin.json` and Claude Code `.claude-plugin/plugin.json` + `marketplace.json`.

## 6. Testing — DONE
- [x] `tests/test_babysitter.py` — 37 tests (policy, modes, daemon, MCP e2e).
- [x] `tests/test_v2.py` — 92 tests (routing, providers, updater, inbox/webhook, stress 120 tasks, installer all agents/doctor, board assets/contrast).
- [x] Node tests — 19 tests (`state.test.mjs`, `daemon_api.test.mjs`, `board_v2.test.mjs`). Total: 148 tests (37 + 92 + 19).
- [x] Repeated full runs green; compile/syntax checks green.
- [x] Real browser verification of the board via headless Chrome (light/dark at-rest computed styles, screenshots, theme persistence, keyboard nav, approve, update install, logs, legend, search).

## 7. Multiple directors (Claude Code + Codex) — DONE
- [x] `BABYSITTER_DIRECTOR` env in every installer-generated MCP config.
- [x] Sessions tagged with `director`; status/inbox/approvals/logs/send/set_mode/switch_model/stop/wait scoped to caller by default, `scope: "all"` for cross-director view/actions.
- [x] `director_defaults` config (`tier`, `cwd`, `default_mode`, `max_concurrent` per-director slot cap).
- [x] Board shows director badge; tests cover two MCP clients (claude + codex) on one daemon.

## 8. Security & review hardening — DONE
- Shared state dir `~/.agent-babysitter/state` (installer env + path defaults in server/board); installer writes `python.json` for sidecar.
- Updater: tar/zip link rejection, required SHA-256 digest, user-only apply, pinned repo, target-version selection + archive VERSION verification, preserves `.claude`/`.env`.
- Windows shims resolved directly to node/exe (no `cmd.exe`), process-tree kill.
- Model-path config/custom-provider/policy/update mutations refused; cross-director approvals blocked (`scope:all` cannot decide).
- External logs restricted to session stores with bounded tail; daemon wait/update timeouts fixed; idle-exit protects active work; malformed JSON handled; POSIX token perms tightened.
- Installer: BOM/JSONC-safe merges, refuses invalid config overwrite, Codex TOML structural replace + validation, all 27 providers accepted, Gemini/Antigravity auto-detect fixed, Zed env + doctor, verify_mcp timeout, no `.ppt` copy, state migration.
- Board: audit log events rendered, responsive row header, spawn-error handled in sidecar, hidden-approval shortcut bug fixed, action error persists, mode select reverts on failure, history badge colors, legend modes/key, contrast AA, host theme payload, ARIA tabs.

## 9. v2.0.1 — real model catalog, CC Switch v4, docs
- [x] `DEFAULT_CATALOG` / `KNOWN_MODELS` updated to real December 2026 model ids, audited against vendor docs on Dec 18: Claude 5 (`claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-fable-5-2`, with `claude-opus-5-5` as sibling), GPT-6 (`gpt-6-luna`, `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.2-astra`, `gpt-6.1-sol`, `gpt-6.1-terra`, `gpt-6-sol`), DeepSeek (`deepseek-flash`, `deepseek-v4-pro` — removed `deepseek-reasoner`), MiniMax (`MiniMax-M3.1-Flash`, `MiniMax-M4`, `MiniMax-M4-Highspeed`), Kimi (`kimi-k3.1-pro`, `kimi-k3`), GLM (`glm-5.3-flash`, `glm-5.3`, `glm-5.4`, `glm-5.3-flashx`, `glm-5-turbo`, `glm-5v-turbo`), Qwen (`qwen3.8-flash`, `qwen3.7-plus`, `qwen4-max`), Gemini 4 (`gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-argon`), MiMo v2.6, Grok (`grok-4.3`/`4.6`/`4.7`, siblings `grok-4.5` and 4.20 variants). Added `mimo` and `xai` backends.
- [x] Frontier delegation uses each backend's own frontier model; `frontier_model` defaults to unset, so MiniMax's M4 is never sent to other backends. Removed the `frontier_m4_fallback` rule.
- [x] CC Switch v4 detection: reads `~/.cc-switch/cc-switch.db` (SQLite) + `settings.json` when the legacy `config.json` is absent; strips Claude Code's `[1M]` model suffix.
- [x] Live config files win over stale CC Switch rows; CC Switch hints fill in when configs are empty or point at its local proxy. Claude alias `model: "sonnet"` resolves through `ANTHROPIC_DEFAULT_SONNET_MODEL`.
- [x] Docs rewritten for accuracy: README, both SKILL.md copies, plugin descriptions, MCP tool descriptions, CLAUDE.md, board fallback catalog. Tests updated (148 total).
- [x] Updater HTTPS uses certifi's CA bundle when available (Python.org macOS builds ship without a linked CA store). Claude Code marketplace manifest added (`.claude-plugin/marketplace.json`).

## 10. v2.0.2 — verify models against real CLIs
- Fixed OpenAI frontier to `gpt-6.2-astra` (Codex `debug models` has no gpt-6.3); aligned `KNOWN_MODELS.openai` with the live visible Codex catalog.
- Added Claude Code current aliases/ids (`mythos` → `claude-mythos-5-2`, `fable` fallback) plus `ANTHROPIC_DEFAULT_FABLE_MODEL`/`_NAME` env hints; TOML-based Codex config/profile model detection.
- Added Codex `debug models` live discovery (`models.discover_cli_models`, `babysitter_providers(probe=true)` → `models.discovered`, tier derivation) and Codex effort wiring (`-c model_reasoning_effort`).
- Uniform all-agent config detection: `PROVIDER_CONFIG_FILES` + JSON/JSONC/TOML/YAML parsers read each CLI's real config (`~/.claude/settings.json`, `~/.codex/config.toml`, `~/.config/opencode/opencode.json`, `~/.openclaw/openclaw.json`, `~/.hermes/config.yaml`, `~/.grok/config.toml`, `~/.codebuddy/settings.json`, `~/.gemini/settings.json`, `~/.copilot/config.json`, `~/.continue/config.yaml`, `~/.config/mimocode/mimocode.jsonc`, legacy paths). Configured models surface as `models.configured_models` and merge into `known`; native backend ids stay in `known` when an agent is redirected (Claude settings → DeepSeek, Grok gateway model). Fixed CC Switch hints treating env-var names like `GOOGLE_GEMINI_BASE_URL` as model ids and stopped secret env values from entering hints.
