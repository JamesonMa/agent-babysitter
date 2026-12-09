---
name: babysitter
description: Headlessly spawn, monitor, prompt, switch models, watch existing sessions, and gate risky approvals across Claude Code, Codex, and OpenCode using the agent-babysitter MCP tools. Use when the user wants to batch-run workers, babysit headless sessions, discover prior sessions, or approve/deny risky actions.
---

# Agent Babysitter Orchestration

Use the `agent-babysitter` MCP tools whenever the user wants to spawn, batch-run, monitor, continue, switch models on, or gate risky actions for `claude`, `codex`, or `opencode` sessions.

Every tool result starts with a `summary` line — read it first; it says what happened and what needs attention.

## Core Workflow

1. **Discover existing sessions** when asked to watch, inspect, or continue prior work:
   - Call `babysitter_discover` to list recent sessions from Claude Code (`~/.claude/projects`), Codex (`~/.codex/sessions`), and OpenCode (`opencode session list`).
   - Use `babysitter_logs` with `external_log_path` to inspect an external session's latest events, or `babysitter_send` with `provider` + `external_session_id` + `cwd` to resume/prompt it headlessly.

2. **Spawn single or massive batches** (even 100+ tasks):
   - Call `babysitter_spawn` with `tasks: [...]`.
   - The manager enforces a bounded worker pool (`max_concurrent`, default 16; adjust via `babysitter_config`) so large batches queue cleanly without exhausting CPU/RAM or API rate limits.
   - Safe workspace operations run immediately with each CLI's workspace-safe headless flags (`claude --permission-mode acceptEdits`, `codex exec -s workspace-write --approve-for-me`, `opencode run --auto`).

3. **Wait for work instead of polling**:
   - After spawning, call `babysitter_wait` with the spawned `session_ids` (or nothing, to watch every active session). It blocks until the sessions finish, need an approval, or the timeout elapses — no polling loop needed.
   - Use `until: "any_done"` to return as soon as one finishes, `until: "any_approval"` to return the moment a risky action pauses.
   - Only reach for `babysitter_status` when you want a snapshot *right now* rather than to wait.

4. **Handle risky approvals without silent execution**:
   - Any prompt/command matching risky patterns (destructive deletes, force pushes, `git reset --hard`, system/privilege commands, or destructive paths outside `cwd`) is automatically **paused** in `waiting_approval`.
   - Call `babysitter_approvals` to inspect pending items, summarize the exact `reason` and `summary` to the user, and wait for their decision before calling `babysitter_decide` (`decision: "approve"` or `"deny"`). Never auto-approve risky actions on your own without the user's explicit go-ahead.
   - `babysitter_wait` returns early with `reason: "approval_required"` precisely so you can surface the decision to the user.
   - Approving a session that was already stopped does **not** revive it — the response says so with `resumed: false`.

5. **Monitor, prompt, and switch models**:
   - Read detailed streaming events with `babysitter_logs` (it reports how many events of each kind it returned).
   - To answer a question or steer a session, call `babysitter_send`.
   - To switch models mid-workflow (e.g. `sonnet` -> `opus`, or `gpt-5.4` -> `o3`), call `babysitter_switch_model` (optionally with a continuation `prompt` so the CLI resumes with the new model right away).
   - To halt a stuck session or everything at once, call `babysitter_stop`.

## Reporting back to the user

- Lead with the tool's `summary` line, then the specifics.
- When sessions are still running, say how many are running, how many are queued, and how many slots are in use — the user reads this to decide whether to wait or intervene.
- When an approval is pending, quote the `reason` and the `prompt` verbatim and give the user the choice; do not decide for them.

## Showing the panel in Antigravity

The plugin ships a live control sidecar panel, "Background agents". When the user asks to see, watch, or monitor background sessions in Antigravity, emit this pill on its own line:

[Background agents](sidecar://agent-babysitter/board/)

Clicking it toggles the side pane. From the panel, the user can monitor active and recent sessions, inspect live logs, approve or deny pending actions directly (one-click), stop sessions, send follow-up prompts, and switch permission modes. Note that the model never auto-approves risky actions — only the user decides via the panel or after you ask them and call `babysitter_decide`.
