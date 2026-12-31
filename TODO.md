# Agent Babysitter — Project TODO (v2.2.1 status)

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
- [x] Rule 1: DeepSeek → `deepseek-flash`. Rule 2: MiniMax → `MiniMax-M3.1-Flash`. Rule 3: frontier → director itself; with `frontier_delegate`, workers use their own backend's frontier model (MiniMax → `MiniMax-M4`, Anthropic → `claude-fable-5-2`, OpenAI → `gpt-6.3-astra`, DeepSeek → `deepseek-v4-pro`, …). Rule 4: cheap default workers.
- [x] Configurable `model_policy` (auto_route, default_tier, frontier_delegate, frontier_model, deepseek_model, minimax_model, catalog) + routing decision logged per session.
- [x] `babysitter_model` (`detect` / `resolve` / `policy`) + tests including CC Switch redirects.
- [x] Per-provider `models` metadata everywhere (`provider_catalog`, `provider_info`, `babysitter_providers`, board legend): `{backend, tiers: cheap/standard/frontier, known, detected_model, frontier owner/delegate}`.
- [ ] Deferred: live `/models` catalog refresh from provider APIs.

## 4. UX enhancement — DONE
- [x] Root-caused & fixed "gray until hover": removed host `--background`/`--foreground` leakage, explicit complete light/dark palettes, resting-state contrast, repaint invalidation for WebView stale paints.
- [x] WCAG contrast verified programmatically for all tokens (fg/muted/status/provider colors) in both themes.
- [x] Provider colors for all 27 providers; status-tinted cards; inline glyphs; hover only intensifies.
- [x] Theme toggle (persisted), compact density toggle (persisted), version tag, update banner with Install button.
- [x] Keyboard shortcuts (`j`/`k`, `a`/`d`, `/`, `r`, `1`/`2`/`3`/`4`, `Esc`), focus-visible, ARIA, `prefers-reduced-motion`, scroll preservation, dynamic provider pills + mode/install legend.
- [x] Model/backend/tier shown on cards (title tooltip); live logs + incremental append.
- [x] Claude Code TUI panel shows backend/tier.
- [ ] Deferred: in-panel settings drawer (configuration stays in `babysitter_config`/config file).

## 5. Prompts, skills, descriptions, install — DONE
- [x] Both `SKILL.md` files rewritten: fire-and-forget, never wait, task router, model rules, all agents, tool workflow, reporting format.
- [x] MCP tool descriptions/schemas updated with 17 tools (spawn/send/status/wait/inbox/providers/model/update/config/swarm, plus the rest).
- [x] `scripts/install_agents.py` cross-agent installer: auto-detect, per-agent MCP config formats (JSON `mcpServers`, OpenCode, Codex TOML blocks, Zed context_servers, Claude plugin), skill copies, idempotent merges, `--list`, `--dry-run`, `--doctor` (MCP handshake verification).
- [x] Thin `install.ps1` (PowerShell switch mapping incl. legacy `-Claude`) and `install.sh` wrappers.
- [x] README rewritten with all install targets, model policy, updater, custom providers, board features.
- [x] Plugin manifests in sync with `VERSION` (2.2.1) — Antigravity `plugin.json` and Claude Code `.claude-plugin/plugin.json` + `marketplace.json`.

## 6. Testing — DONE
- [x] `tests/test_babysitter.py` — 38 tests (policy, modes, daemon, MCP e2e).
- [x] `tests/test_v2.py` — 163 tests (routing, providers, updater, inbox/webhook, stress 120 tasks, installer all agents/doctor, board assets/contrast, swarms, MCP config scopes).
- [x] `tests/test_swarm_http.py` — 3 tests (worker CLI over the real daemon HTTP surface).
- [x] Node tests — 44 tests (`state.test.mjs`, `daemon_api.test.mjs`, `board_v2.test.mjs`, `swarm_panel.test.mjs`, `process_view.test.mjs`). Total: 248 tests (38 + 163 + 3 + 44).
- [x] Repeated full runs green; compile/syntax checks green.
- [x] Real browser verification of the board via headless Chrome (light/dark at-rest computed styles, screenshots, theme persistence, keyboard nav, approve, update install, logs, legend, search).

## 6b. Swarm mode — DONE
- [x] `server/swarm.py` store: swarms, members, board posts, DMs, per-member tokens (`state/swarms.json` + `state/swarm_tokens.json`).
- [x] `server/swarm_cli.py` worker CLI (`board-post`, `board-read`, `dm`, `inbox`, `members`) over the daemon's `/swarm/call` path; absolute path + token injected into the worker's env.
- [x] Per-member scoped tokens: a worker acts only as itself and reaches only its own swarm; separate credential space from the director's daemon token.
- [x] New session status `live` (idle but resumable) so a DM continues the same conversation; counts toward daemon liveness and `stop_all`.
- [x] DM wakes the recipient; board posts are passive. DM bodies go through the risky-prompt gate (`action_type: "swarm_dm"`); a denied DM returns the member to `live`.
- [x] Cost caps: `swarm_turn_budget` (default 40, swarm-global), `max_turns` per session, `swarm_idle_timeout` (default 1800s) closes a quiet swarm.
- [x] `babysitter_swarm` MCP tool (one tool, `action` switch: create/list/status/board/inbox/dm/post/stop); tool count 16 → 17.
- [x] Board: **Swarm tab** (picker, members, board, messages for you, post + DM composer); `--ab-live` token and `.row[data-status="live"]` rules.
- [x] Providers without a resume flag still join a swarm; the briefing says plainly that each turn starts fresh.
- [x] Codex review pass (`gpt-6.2-sol`): 12 findings, all fixed — a crashing `swam` typo in worker DMs, cross-director writes under `scope: "all"`, gated DMs readable before approval, deny rules ignored for board context, idle-sweep teardown, budget overshoot, DMs restarting stopped workers, stranded unread messages, board draft sent to the wrong swarm, composer losing the caret on poll, briefing assuming `python` on PATH, and tests asserting less than they claimed.
- [x] MCP client recovery: a daemon killed without cleanup left a stale `state/daemon.json`, and `DaemonClient.ensure()` trusted it — every later tool call in that session died with `urlopen error [WinError 10061]` (188 failures in 56s in one real session). `call_tool` now drops the cached handle, starts a fresh daemon and retries once. Regression test kills a daemon hard and asserts the next call recovers.
- [x] Second review pass: idle sweep skips swarms with an active member turn; closed swarms reject post/DM; denying a gated DM drains queued messages; panel DMs bypass the peer gate; `swarm_list` normalizes director; creation rollback goes through `_close_swarm`; multi-word CLI messages survive; held/refused DMs stay out of the board; `live` counts as active on the board; the composer is safe with no/closed swarm.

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
- [x] `DEFAULT_CATALOG` / `KNOWN_MODELS` updated to real December 2026 model ids, audited against vendor docs on Dec 18: Claude 5 (`claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-fable-5-2`, with `claude-opus-5-5` as sibling), GPT-6 (`gpt-6-luna`, `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6-astra`, `gpt-6.1-sol`, `gpt-6.1-terra`, `gpt-6-sol`), DeepSeek (`deepseek-flash`, `deepseek-v4-pro` — removed `deepseek-reasoner`), MiniMax (`MiniMax-M3.1-Flash`, `MiniMax-M4`, `MiniMax-M4-Highspeed`), Kimi (`kimi-k3.1-pro`, `kimi-k3`), GLM (`glm-5.3-flash`, `glm-5.3`, `glm-5.4`, `glm-5.3-flashx`, `glm-5-turbo`, `glm-5v-turbo`), Qwen (`qwen3.8-flash`, `qwen3.7-plus`, `qwen4-max`), Gemini 4 (`gemini-4-hydrogen`, `gemini-4-neon`, `gemini-4-carbon`, `gemini-4-argon`), MiMo v2.6, Grok (`grok-4.3`/`4.6`/`4.7`, siblings `grok-4.5` and 4.20 variants). Added `mimo` and `xai` backends.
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

## 11. v2.1.0 — model/provider data refresh (Dec 22, 2026)
- Verified `DEFAULT_CATALOG` / `KNOWN_MODELS` / `CLAUDE_CODE_ALIASES` against the latest CLIs and vendor docs (Claude Code 2.1.355, Codex 0.179, Gemini CLI 0.74.1, Kimi Code, MiMo 0.1.14, DeepSeek/Qwen/MiniMax/Zhipu/xAI docs).
- Claude: Opus 5.6 / Sonnet 5.6 (`claude-opus-5-6`, `claude-sonnet-5-6`, Dec 21) added; standard tier and `sonnet`/`opus` aliases updated to 5.6 (frontier stays Fable 5.2).
- OpenAI: GPT-6.3 Astra (`gpt-6.3-astra`, Dec 11) is the frontier model in Codex and the API; frontier catalog updated from gpt-6.2-astra.
- Google: `gemini-helium` (Dec 18) replaces `gemini-4-hydrogen` as the cheap tier; retired `gemini-4-argon` removed from known ids.
- Moonshot: `kimi-k3.2-flash` (Dec 22, Kimi Code; public API ramp in progress) added to known siblings; API-served tier defaults stay `kimi-k3.1-pro`.
- MiMo: `mimo-auto` added to known ids; verified `--session` resume support added to the adapter (resumable in swarms again).
- OpenCode: install hint updated from the stale `opencode-ai` package to `@opencode/cli` (providers.py, installer, board fallback, README).

## 12. v2.1.1 — token-cost cuts (Dec 30, 2026)
- Compact JSON tool responses in `server/babysitter_mcp.py` (`summary` still first; no indentation) — ~20–35% smaller responses.
- Slim `babysitter_providers` default: compact per-provider rows (~6 KB compact vs ~72 KB before, ~90% smaller); full modes/flags/known models/install hints with `provider=`, or full list with `probe=true`.
- Trimmed MCP tool schemas (~19.8 KB → ~13.5 KB, ~32% smaller) and shortened both `SKILL.md` copies (~8.3 KB → ~4.9 KB, ~41% smaller).
- Log responses now default to 20 events and clip each event's text to 500 chars; swarm `board`/`inbox` default to 10 items and clip text to 1000 chars; wake context includes up to 5 posts clipped to 800 chars. Full text stays on disk.
- Refactor: `SessionManager` split into mixins (`swarm_ops`, `approval_ops`, `config_ops`, `session_ops`, `tool_api`, `records`); Swarm UI split into `sidecars/board/swarm_panel.js`.
- Tests: 237 (38 + 158 + 3 Python, 38 Node), all passing.

## 13. Board process timeline UI (2026-12-31)
- Structured log events: provider stream parser extracts `category` + `tool` metadata (Claude/Codex/OpenCode/mock); manager logs `category`, `turn`, and `tool`; `state.mjs::readLogLines` preserves structured fields and falls back for legacy logs; `/api/state` carries `logSizes` so unchanged expanded logs are not refetched every 2s.
- New `sidecars/board/process_view.js`: turn-grouped timeline (prompt / assistant prose / collapsible tool cards / approval gates / errors / result), safe fenced-code + inline-code rendering, long-message collapse, filter chips (All/Conversation/Tools/Gates/Errors), in-log search, wrap toggle, expand mode, copy transcript, jump-to-newest, load-earlier window, scroll preservation, row phase chip.
- Swarm messages and board posts reuse the rich text renderer; new `--ab-turn/tool/code/gate-bg` tokens in light + dark palettes with contrast tests.
- Tests: state + process view Node suites, BoardAsset wiring/contrast/syntax checks; 244 total passing.

## 14. Core-only MCP toolset (2026-12-31)
- `BABYSITTER_TOOLSET=core` exposes the 8-tool delegate/check loop (`spawn`, `send`, `status`, `inbox`, `logs`, `stop`, `approvals`, `decide`) — 5.9 KB schema vs 13.5 KB full (~56% less). Installer sets it for Antigravity; default remains `full` (17 tools).

## 15. Worker usage ledger and caps (2026-12-31)
- Terminal stream events extract normalized `usage` tokens/cost (Claude result, Codex turn.completed, OpenCode step_finish; cached-subset handling avoids double counting); unknown providers stay unknown.
- Manager accumulates session usage totals + per-UTC-day buckets, exposes them in compact sessions, `_session_line`, status, swarm status, board drawer, and process result cards.
- Config caps `session_token_cap`, `daily_token_cap`, `session_cost_cap`, `daily_cost_cap` (0 = unlimited) validated in `update_config` and enforced before spawn/send/swarm wake; refusals explain which cap was hit. README/CLAUDE updated; tests 246 passing.

## 16. v2.2.0 — board process timeline, core toolset, usage ledger (Dec 31, 2026)
- Includes sections 13–15: restructured process timeline UI, `BABYSITTER_TOOLSET=core` (8 tools, 5.9 KB schema), Antigravity plugin metadata/logo fixes, worker usage ledger with token/cost caps.
- Tests: 248 passing (38 + 163 + 3 Python, 44 Node); headless Chrome verified process UI light/dark.

## 17. v2.2.1 — Antigravity core-skill alignment + doctor handshake (Dec 31, 2026)
- `skills/babysitter/SKILL.md` core workflow references only the 8 core tools; full-toolset extras (providers/model/switch_model/set_mode/discover/update/config/swarm/wait) moved to a clearly marked section for full-profile agents.
- Antigravity `plugin.json` suggested prompts use only core-tool actions.
- Installer doctor now runs a real MCP handshake using each installed tree agent's configured env; Antigravity must report the 8-tool core profile.
- Tests: 248 passing (38 + 163 + 3 Python, 44 Node).
