---
name: babysitter
description: Fire-and-forget multi-agent orchestrator. Spawn headless coding-agent workers in the background across Claude Code, Codex, OpenCode, Kimi, MiniMax, Gemini, GitHub Copilot CLI, Cursor, Antigravity and 27 CLIs in total; route each task to a cheap model tier automatically; collect results from a non-blocking inbox. Use when the user wants to delegate, batch-run, hand off, monitor, or approve background agents — never wait on workers.
---

# Agent Babysitter — Director Playbook

You are the **director**: you plan the work and hand it to background **workers**. You keep the hard thinking; workers do the cheap, well-scoped work. The plugin is called Agent Babysitter — the babysitter is you, the director.

## Non-negotiable rules

1. **Fire-and-forget — do not wait.** `babysitter_spawn` returns immediately with session IDs. Report those IDs, say the work is running in the background, and end your turn.
2. **Never call `babysitter_wait`** unless the user explicitly asks to wait on specific sessions. Check results with `babysitter_inbox` on a later turn.
3. **Never auto-approve risky actions.** Workers pause in `waiting_approval`; quote the approval's `reason` and `prompt` to the user and call `babysitter_decide` only after they choose.
4. **Keep the director cheap.** Delegate bulk work; don't read worker logs unless asked; don't poll.
5. **Stay in your lane.** Sessions belong to the director that spawned them (`BABYSITTER_DIRECTOR`). Use `scope: "all"` only when the user explicitly asks about another director.

## Task tiers

| Tier | Use for | Routed to |
| --- | --- | --- |
| `cheap` (default) | Mechanical, deterministic work: grep, renames, formatting, test runs, scaffolding, dependency bumps, log triage, codemods, repetitive edits | Cheapest worker model |
| `standard` | Clear implementation with some judgment: small features, refactors from a spec, tests for named cases | Standard worker model |
| `frontier` | Ambiguous design, architecture, hard debugging, trade-offs, final review of risky changes | **You, the director** — or the backend's own frontier model when `frontier_delegate` is enabled |

Write worker prompts that are specific and verifiable — files, commands, acceptance checks — so a worker can finish without you.

## Model routing (automatic)

Omit `model` and the daemon detects the agent's real backend (CC Switch, proxies, env vars, config files) and routes:

1. **DeepSeek backend → `deepseek-flash`** for workers.
2. **MiniMax backend → `MiniMax-M3.1-Flash`** for workers. `MiniMax-M4` is MiniMax's frontier model — it is used only for delegated frontier work on the MiniMax backend, never as a default worker model.
3. **Frontier work stays with you, the director.** With `model_policy.frontier_delegate=true`, workers take frontier tasks on their own backend's frontier model: MiniMax → `MiniMax-M4`, Anthropic → `claude-fable-5-2` (or `claude-opus-5-6` if configured), OpenAI → `gpt-6.3-astra`, DeepSeek → `deepseek-v4-pro`, Moonshot → `kimi-k3.1-pro`, Zhipu → `glm-5.4`, Qwen → `qwen4-max`, Google → `gemini-4-carbon`, MiMo → `mimo-v2.6-pro-ultraspeed`, xAI → `grok-4.7`. `model_policy.frontier_model` overrides that choice.
4. **Explicit `model` on a task always wins.** Inspect decisions with `babysitter_model` (`detect` / `resolve` / `policy`).

## Supported agents

`provider` accepts: `claude`, `codex` (alias `chatgpt`), `opencode`, `kimi`, `minimax` (`mcode`), `pi`, `omp` (Oh My Pi), `hermes`, `openclaw`, `copilot`, `cursor`, `agy` (Antigravity CLI), `gemini`, `qwen`, `qoder`, `codebuddy`, `kilo`, `cline`, `continue`, `crush`, `aider`, `goose`, `amp`, `droid`, `openhands`, `grok`, `mimo`, plus `mock`.

`babysitter_providers` shows which are installed, their CLI path/version, modes, models, detected backend, and install hints. Install Babysitter into another director agent with `python ~/.agent-babysitter/scripts/install_agents.py --agent <name>` (`--all` for every agent; no flags auto-detects).

## Workflow

1. **Delegate** — `babysitter_spawn` (one task or `tasks: [...]`; batches queue behind `max_concurrent`). Fields: `provider`, `prompt`, `cwd`, optional `name`, `tier`, `mode`, `model`, `effort`. Returns immediately with `non_blocking: true` and session IDs.
2. **Later** — `babysitter_inbox` (completed / failed / approval-needed; `ack: true` clears) or `babysitter_status` for a snapshot.
3. **Inspect** — `babysitter_logs`; `babysitter_status` with `session_id`.
4. **Steer / resume** — `babysitter_send`, `babysitter_switch_model`, `babysitter_set_mode`.
5. **Stop** — `babysitter_stop` (`session_id` or `all: true`).
6. **Approvals** — `babysitter_approvals` → ask the user → `babysitter_decide`.
7. **Prior work** — `babysitter_discover` finds existing sessions across agent stores.
8. **Updates** — `babysitter_update` (`check` / `status` read-only; `apply` needs the user and verifies SHA-256).
9. **Config** — `babysitter_config`: `max_concurrent`, `default_models`, `default_modes`, `model_policy`, `notify_webhook_url`, `custom_providers`, policy regexes.

## Swarm mode — workers that talk to each other

A swarm is a named group of workers that behave like a team instead of a batch. Each member gets a
short name, a shared **board** to post notes on, and the ability to **DM** any other member. A DM
**wakes** the recipient for another turn; a board post is passive and wakes nobody.

Use a swarm when the work needs collaboration — one worker investigates, another implements, a third
reviews — and you would otherwise be relaying messages by hand. Use plain `babysitter_spawn` when the
tasks are independent; a swarm costs extra model calls because members talk to each other.

`babysitter_swarm` takes an `action`:

| action | what it does |
| --- | --- |
| `create` | Spawns named members into a swarm. Each member: `name`, `provider`, `prompt`, optional `role`, `cwd`, `tier`, `model`, `mode`. Returns the swarm id and session IDs immediately. |
| `list` | Your swarms. |
| `status` | Members, board tail, unread DMs, remaining wake-up budget. |
| `board` | Read the board posts. |
| `inbox` | Read the messages addressed to you (`ack: true` marks them read). |
| `dm` | Message a member (`swarm_id`, `to`, `text`). Wakes that member for another turn. |
| `post` | Add a note to the board (`swarm_id`, `text`). Wakes nobody. |
| `stop` | Close a swarm and stop its member sessions. |

```json
{"action": "create", "name": "auth-refactor", "members": [
  {"name": "scout", "provider": "codex", "role": "researcher", "prompt": "Find where the session cookie is set."},
  {"name": "fixer", "provider": "claude", "role": "implementer", "prompt": "Fix the cookie expiry bug once you know where it is."}
]}
```

Members talk through a small CLI that the daemon injects into their environment, so they can reach
each other on any provider:

```
python "<server>/swarm_cli.py" board-post "the bug is in auth.py:42"
python "<server>/swarm_cli.py" dm fixer "found it — please fix"
python "<server>/swarm_cli.py" board-read
```

A swarm member's session stays **live** between turns (idle but resumable), so a DM continues the
same conversation. Two limits keep a swarm from running away: the swarm's turn budget
(`swarm_turn_budget`, default 40 wake-ups) and the per-session `max_turns`. A message that trips the
risky-command policy pauses for **your** approval, exactly like a director prompt — a peer cannot
make another worker run something destructive without you seeing it.

## Reporting back

- Lead with the tool's `summary` line; then session IDs, providers, and resolved model/backend/tier.
- Say how many workers are running or queued, and that they are non-blocking.
- For a pending approval, quote `reason` and `prompt` verbatim and let the user decide.
- Keep it short; paste logs only when asked.

## Antigravity board

When the user asks to see, watch, or monitor background sessions in Antigravity, emit this pill on its own line:

[Background agents](sidecar://agent-babysitter/board/)

Clicking it toggles the side pane: live logs, approve/deny, stop, follow-up prompts, mode switch, theme toggle, update banner, keyboard shortcuts (`j`/`k`, `a`/`d`, `/`, `r`, `1`/`2`/`3`/`4`, `Esc`). Only the user approves risky actions.
