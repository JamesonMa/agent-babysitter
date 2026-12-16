# Agent Babysitter — Project TODO (v2.0.0 status)

Legend: `[x]` shipped & tested, `[~]` partially shipped, `[ ]` deferred.

## 0. Non-blocking orchestration — DONE
- [x] Fire-and-forget spawn: returns immediately with session IDs + `non_blocking: true`.
- [x] `babysitter_wait` demoted to opt-in only; skills/tool descriptions forbid waiting by default.
- [x] Non-blocking completion inbox (`babysitter_inbox`, `ack` clears) + optional webhook (`notify_webhook_url`).
- [x] Task-router rubric + `tier` (`cheap` / `standard` / `frontier`) in skills, spawn, send, config.
- [x] Async approvals never block the director.
- [~] Guardrails: `max_turns` per-session cap shipped; token/cost accounting deferred (CLI streams don't expose reliable usage across all 25 providers).

## 1. Auto-updater — DONE
- [x] Single `VERSION` source (2.0.0) + manifests in sync; version in `/health`/state.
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
- [x] Effective-config resolver: env vars, `~/.claude/settings.json`, `~/.codex/config.toml`, `~/.cc-switch/config.json`, `~/.<provider>/config.*`.
- [x] Backend fingerprinting (deepseek/minimax/moonshot/zhipu/qwen/google/openrouter/anthropic/openai/local).
- [x] Rule 1: DeepSeek → `deepseek-flash`. Rule 2: MiniMax → cheapest `m3.1-flash`. Rule 3: frontier → director itself, `m4` only when explicitly delegated (`frontier_delegate` or explicit model). Rule 4: cheap default workers.
- [x] Configurable `model_policy` (auto_route, default_tier, frontier_delegate, frontier_model, deepseek_model, minimax_model, catalog) + routing decision logged per session.
- [x] `babysitter_model` (`detect` / `resolve` / `policy`) + tests including CC Switch redirects.
- [x] Per-provider `models` metadata everywhere (`provider_catalog`, `provider_info`, `babysitter_providers`, board legend): `{backend, tiers: cheap/standard/frontier, known, detected_model, frontier owner/delegate}`.
- [ ] Deferred: live `/models` catalog refresh from provider APIs.

## 4. UX enhancement — DONE
- [x] Root-caused & fixed "gray until hover": removed host `--background`/`--foreground` leakage, explicit complete light/dark palettes, resting-state contrast, repaint invalidation for WebView stale paints.
- [x] WCAG contrast verified programmatically for all tokens (fg/muted/status/provider colors) in both themes.
- [x] Provider colors for all 25 providers; status-tinted cards; inline glyphs; hover only intensifies.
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
- [x] Antigravity plugin manifests bumped to 2.0.0.

## 6. Testing — DONE
- [x] `tests/test_babysitter.py` — 37 tests (policy, modes, daemon, MCP e2e).
- [x] `tests/test_v2.py` — 90 tests (routing, providers, updater, inbox/webhook, stress 120 tasks, installer all agents/doctor, board assets/contrast).
- [x] Node tests — 19 tests (`state.test.mjs`, `daemon_api.test.mjs`, `board_v2.test.mjs`).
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
