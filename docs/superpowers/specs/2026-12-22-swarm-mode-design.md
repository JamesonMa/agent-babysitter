# Swarm mode — design

Date: 2026-12-22
Status: approved in conversation (transport: CLI + daemon HTTP; wake rules: DM wakes, board is passive)

## Intent and why

Today agent-babysitter is strictly fire-and-forget: the director spawns a worker, the worker runs one
prompt headlessly, exits, and the director reads the result later. There is no way for one worker to
talk to another, no shared surface where several workers leave notes, and no way for a worker to be
pushed a follow-up while it stays alive.

A **swarm** is a named group of workers that behave like a team rather than a batch:

- they **post to a shared board** other members (and the user) can read,
- they **send 1-to-1 messages** to each other,
- they **stay alive and keep talking** instead of finishing one prompt and disappearing.

The point is collaborative work: one worker finds the bug, another fixes it, a third reviews the fix —
without the director having to relay every message. The director remains the frontier brain and the
final authority; the swarm is the cheap collective doing the legwork.

## Goals

1. A swarm of N workers with names, spawned in one call, each with a role.
2. A shared per-swarm **board**: append-only posts, readable by all members and by the user.
3. **1-to-1 messages** between members. A DM **wakes** the recipient: it starts a new turn on that
   worker's live session.
4. **Continuous chat**: a swarm member's session stays *live* (not completed) between turns, so the
   next message resumes the same conversation with its context intact.
5. The board UI shows the swarm: members, board posts, DM inbox, and lets the user post/DM.
6. The director can create a swarm, read the board, read DMs, and stop a swarm — non-blocking, and
   subject to the existing approval and director-scoping rules.

## Non-goals

- Not a general message bus between unrelated sessions. DMs only exist inside a swarm.
- Not a replacement for the approval gate. Anything a worker would do that trips the risky-prompt
  policy still pauses for the user.
- No cross-swarm messaging, no cross-director messaging.
- No new model routing. Swarm members use the existing cost-aware policy (cheap tier by default).

## Anti-goals

- **No runaway swarms.** A swarm must not be able to spend unbounded tokens. DM wake-ups consume
  worker turns and are capped by the existing `max_turns` guardrail and by the swarm's own turn budget.
- **No infinite ping-pong.** Two agents messaging each other forever is a failure, not a feature. The
  board is passive for exactly this reason.
- **No silent privilege escalation.** A worker that gets a DM prompt still goes through the same
  policy gate as a director prompt. A worker cannot approve anything or reach another swarm.

## Constraints

- Everything is pure Python stdlib + Node stdlib (no `pip install`, no `npm install`). The repo's
  zero-dependency rule is a hard invariant.
- Windows support, including the no-visible-console rule for spawned children.
- Workers are 27 different CLIs with different flags. **Any feature that requires worker-side
  capabilities must work for a CLI that only takes a prompt and prints text.** MCP injection into
  workers would only work for the handful of CLIs that support MCP config — rejected.
- The board sidecar (`sidecars/board/`) reads state as read-only JSON files and mutates only through
  the daemon's `/user/<action>` path. The swarm store must follow the same shape.
- The MCP tool list is a published contract (`tests/test_babysitter.py` asserts the exact tool set,
  `tests/test_v2.py` asserts the "16 tools" count). Adding tools means updating both.

## Approaches considered

### A. File-based blackboard (rejected)

Workers write JSON into a shared directory; the daemon tails it.

- **For:** no daemon round-trip, works even if the daemon is restarting, dead simple to inspect.
- **Against:** the daemon cannot reliably attribute a write to a worker (any process can write the
  file), so director scoping and the approval trail break. Wake-ups need a poller. Writes race.

### B. Inject the babysitter MCP server into workers (rejected)

Each worker gets `babysitter_*` tools via the provider's MCP config.

- **For:** workers get first-class tools; no shell-out.
- **Against:** MCP config injection is per-CLI (`claude --mcp-config`, `codex -c mcp_servers...`,
  `opencode` has its own format). Most of the 27 CLIs have no such flag. Swarm membership would be
  limited to 3-4 providers, defeating the point.

### C. CLI + daemon HTTP with scoped tokens (chosen)

The daemon exposes a small swarm HTTP surface on loopback. Each worker gets a **scoped swarm token**
and a tiny CLI (`server/swarm_cli.py`) it can run from its shell:

```
babysitter-swarm board post "found the bug in auth.py:42"
babysitter-swarm dm reviewer "patch ready, please review"
babysitter-swarm board read
babysitter-swarm inbox
```

The worker's prompt is prefixed with a **swarm briefing** that tells it: its own name, the other
members' names, the exact CLI command to use, and the rules (board is passive, DMs wake the target,
don't loop forever).

- **For:** works with every CLI that can run a shell command (all 27). The daemon stays the single
  writer, so scoping, ordering, and the audit trail all work. Tokens are revocable per swarm.
- **Against:** depends on the worker's shell — a provider with no shell tool cannot participate. In
  practice all 27 can (that's how they edit files).

### Wake rules (chosen)

DM wakes the recipient; board posts do not.

- **For:** DM is an explicit "you, now" signal; a board post is a "when you get to it" note. Only one
  direction of traffic generates model calls, so cost is predictable and there is no storm.
- **Against:** an agent that only reads the board never learns something new. Mitigated by the
  briefing telling workers to check the board at the start of each turn, and the daemon including
  recent board posts in every wake prompt.

## Design

### Concepts

- **Swarm**: `{id, name, director, created_at, members[], board[], dms[], closed}`.
- **Member**: a swarm participant `{name, session_id, provider, role, model, tier, status}`.
  `name` is the short handle peers use (`reviewer`, not `ses_ab12…`).
- **Board post**: `{id, swarm_id, author, at, text, kind}` where kind is `post` | `system`.
- **DM**: `{id, swarm_id, from, to, at, text, read}`.

### Storage

New file `state/swarms.json`, written only by the daemon, exactly like `sessions.json` and
`approvals.json`. Shape:

```json
{
  "swarms": {
    "swm_ab12cd34": {
      "id": "swm_ab12cd34",
      "name": "auth-refactor",
      "director": "claude",
      "created_at": "2026-12-22T10:00:00Z",
      "closed": false,
      "members": {
        "scout":   {"name": "scout", "session_id": "ses_1", "role": "researcher", "provider": "claude", "model": "deepseek-flash", "tier": "cheap", "status": "live"},
        "fixer":   {"name": "fixer", "session_id": "ses_2", "role": "implementer", "provider": "codex", "model": "gpt-6-luna", "tier": "cheap", "status": "live"}
      },
      "board": [ {"id": "post_1", "author": "scout", "at": "...", "kind": "post", "text": "..."} ],
      "dms": [ {"id": "dm_1", "from": "scout", "to": "fixer", "at": "...", "text": "...", "read": false} ],
      "turn_budget": 40
    }
  }
}
```

The board sidecar reads this file read-only (like `sessions.json`) and mutates only via the daemon.

### Session lifecycle: continuous chat

Today a worker runs one turn and exits; `status` becomes `completed`. For a swarm we need the
worker's session to stay **live** so a follow-up can resume it.

Two changes to `SessionManager`:

1. **New session status `live`.** A swarm member's session is `live` after its first turn finishes
   successfully (instead of `completed`), with `external_session_id` retained so the next turn
   resumes the same provider conversation (`--resume` / `exec resume` / `--session` per provider —
   already supported by `providers.build_command`). `live` means: *idle right now, still resumable.*
   A swarm member goes to `completed` only when the swarm closes or the user stops it.
   - `_compact_session`, `status`, and the board's status vocabulary need the new value.
   - The board CSS needs a `.row[data-status="live"]` rule and a token; the board test asserts a
     fixed status list, so it must be updated.
2. **Wake-up scheduling.** `SessionManager._swarm_wake(session_id, prompt, reason)` starts a turn on a
   `live` session exactly like `send()` does, but:
   - it does **not** consume a director turn slot separately — it reuses `_schedule_turn`, so
     `max_concurrent` still applies;
   - it appends the wake context (the DM text + recent board posts + member list) to the prompt;
   - it counts against the swarm's `turn_budget` and the session's `max_turns`.

Turn cap: `max_turns` in config already caps turns per session. Swarm wake-ups respect it, and the
swarm's `turn_budget` caps total wake-ups across the swarm. When the budget is exhausted the swarm is
closed with a system board post.

### Daemon HTTP surface

New path family under the existing loopback server, on a **separate bearer token space** from the
director's daemon token:

- `POST /swarm/call` with `Authorization: Bearer <swarm_token>`.

Each **member** gets its own token, minted when the swarm is created and stored (plaintext, 0600)
in `state/swarm_tokens.json` — a file separate from `swarms.json` so the board never reads a
credential. A token authorises exactly one member of exactly one swarm. It is **not** the daemon's
master token and grants no access to `/rpc` or `/user/<action>` — a leaked swarm token cannot
approve, spawn, or configure anything.

The token must be retrievable, not hashed: the daemon re-injects it into the worker process on
every turn so a member can keep talking across resumes. See Q1.

The body is `{"action": "...", "args": {...}}`; actions:

| action | meaning | wakes? |
| --- | --- | --- |
| `board_post` | append a post to the swarm board | no |
| `board_read` | read the board | no |
| `dm_send` | send a DM to a member of the same swarm | **yes** |
| `inbox` | read the caller's unread DMs (marks them read) | no |
| `members` | list members and their status | no |

Every call is attributed to the swarm the token belongs to. `from`/`author` is taken from the token's
member, never from the payload — a worker cannot post as another member.

### The worker CLI

`server/swarm_cli.py`, a standalone stdlib script. It reads `BABYSITTER_SWARM_TOKEN` and
`BABYSITTER_SWARM_URL` from the environment, posts to `/swarm/call`, and prints a short human-readable
result. Subcommands: `board-post`, `board-read`, `dm`, `inbox`, `members`.

The daemon sets those two env vars on the spawned worker process. To do that, `providers.build_command`
gains an `env` passthrough (currently `CommandSpec` has only `argv`/`stdin_text`), and
`_execute_turn` passes a copy of `os.environ` plus the swarm vars.

The worker needs the CLI on disk at a path it can run. The daemon copies `swarm_cli.py` into the
worker's `cwd` as `.babysitter-swarm` (a `.cmd` shim on Windows is avoided — see the Windows-shim
invariant; instead the briefing gives the absolute path to `python <server_dir>/swarm_cli.py`).
Simplest and most robust: **the briefing contains the absolute interpreter path and script path**, so
the worker runs `python "C:/…/server/swarm_cli.py" dm fixer "text"` with no install step and no PATH
assumptions. The env vars carry the token and URL.

### The briefing prefix

When a swarm member is spawned, its prompt is prefixed with a generated block:

```
You are "scout" in the agent-babysitter swarm "auth-refactor".
Your role: researcher. Other members: fixer (implementer), reviewer (reviewer).

Talk to them with the babysitter swarm CLI (run it with your shell):

  python "<abs>/server/swarm_cli.py" board-post "your message"
  python "<abs>/server/swarm_cli.py" board-read
  python "<abs>/server/swarm_cli.py" dm "<member>" "your message"
  python "<abs>/server/swarm_cli.py" inbox
  python "<abs>/server/swarm_cli.py" members

Rules:
- A board post is a note for others to read later. It does not wake anyone.
- A DM wakes that member immediately for a new turn. Use it when you need an answer now.
- Read the board (board-read) at the start of a turn to catch up.
- Do not DM the same member in a loop. Prefer a board post unless you need a reply now.
```

This is what makes the swarm work with *every* provider: it is plain prompt text plus a shell
command. No provider-specific flags, no MCP config.

### Director tools

One new MCP tool, `babysitter_swarm`, with an `action` switch — matching the style of
`babysitter_model` and `babysitter_update` (both are action-switched) rather than adding six tools
and growing the published tool count by six.

| action | args | notes |
| --- | --- | --- |
| `create` | `name`, `members[]` (each: `name`, `provider`, `prompt`, `role`, `cwd`, `tier`, `model`, `mode`) | spawns N workers with a briefing prefix; returns swarm id + session ids; **non-blocking** |
| `list` | — | swarms owned by the director |
| `status` | `swarm_id` | members, board tail, unread DM count, turn budget |
| `board` | `swarm_id`, `limit` | board posts |
| `inbox` | `swarm_id`, `ack` | DMs addressed to the director |
| `dm` | `swarm_id`, `to`, `text` | director → member; **wakes** the member |
| `post` | `swarm_id`, `text` | director → board post |
| `stop` | `swarm_id` | stops all member sessions, closes the swarm |

Tool count goes 16 → 17. `tests/test_babysitter.py`'s exact tool set and `tests/test_v2.py`'s
"16 tools" assertion both need updating.

**Security boundaries** (the repo's existing model-path rules apply):
- The director can only see/stop swarms it owns (`director` field, `scope: "all"` widens for
  reading, consistent with sessions).
- `babysitter_swarm` on the model path may not be used to approve anything, mutate config, or reach
  another director's swarm.
- A worker DM that trips the risky-prompt policy **pauses the target session for approval**, exactly
  like a director prompt. A swarm message cannot bypass the gate. This matters: a peer could
  otherwise escalate a "please run rm -rf" into an executed command.
- A swarm token cannot call `/rpc`, `/user/*`, or any other swarm's endpoints.

### Board UI

The Antigravity board (`sidecars/board/`) gains a fourth tab, **Swarm**:

- swarm picker (swarms the daemon reports),
- member list with provider badge, role, live/idle status, turn count,
- board posts (author, relative time, text),
- DM inbox for the director,
- the user can post to the board and DM a member (director-side, via `/user/swarm_*`).

New daemon user actions: `swarm_board_post`, `swarm_dm`, `swarm_stop`, `swarm_list`. The board reads
`state/swarms.json` through `sidecars/board/state.mjs` (read-only) and acts through the daemon.

All new CSS uses the `--ab-*` namespace (host-token collision invariant), needs a
`.row[data-status="live"]` rule plus an `--ab-live` token in both palettes (the board test asserts
contrast ≥ 4.5 for each status token), and the board test's fixed status list must include `live`.

### Testing

`tests/test_v2.py` (Python, daemon-level):
- swarm create persists to `state/swarms.json` with the right members and briefing prefix;
- board post/read round-trips;
- DM to a member schedules a new turn on that member's session and it resumes (mock provider);
- DM does **not** wake for board posts;
- a DM containing a risky command pauses for approval instead of running;
- a swarm token cannot reach `/rpc` or `/user/*`, and cannot touch another swarm;
- a member cannot post as another member;
- turn budget exhaustion closes the swarm.

`tests/test_babysitter.py` (MCP-level): the exact tool set grows by `babysitter_swarm`; a
`babysitter_swarm create` round-trip over the real MCP proxy with the `mock` provider.

`sidecars/board/*.test.mjs`: `state.mjs` reads `swarms.json` into rows; the Swarm tab's DOM contract.

## Parts the builder still owns

- Exact wording of the briefing and of the CLI help text.
- The Swarm tab's layout within the existing board visual language.

## Resolved open questions

A builder-check pass over this document raised eight questions. All were answered here rather than
interrupting the user, because each has one defensible engineering answer.

### Q1 — Token model: per-member, plaintext at rest

**Per-member tokens.** The original wording ("a scoped swarm token", "the token's member") was
self-contradictory: a single per-swarm token cannot say *which* member is calling, so "the author
is taken from the token, never the payload" is only enforceable with a per-member token.

At rest the token is **plaintext**, in a separate `state/swarm_tokens.json` (0600), not hashed in
`swarms.json`. Reason: the daemon must re-inject the *same* token into the worker process on every
turn, so it must be retrievable. A hash cannot be re-injected. This matches the repo's existing
posture — `state/daemon.json` already holds a plaintext bearer token in a 0700 state dir.

The token file is separate from `swarms.json` so the board (which reads `swarms.json`) never sees a
credential. The worker CLI resolves the daemon's port from `state/daemon.json` and authenticates
with the swarm token, so it never needs the master token.

### Q2 — Which providers may join a swarm: all of them

**All 27.** The swarm is a coordination surface (board + DMs); a provider without a resume flag
still receives DMs and still posts to the board — it just starts each turn with a fresh context
instead of resuming. Rejecting seven CLIs would make the swarm useless for exactly the cheap
workers it is meant for.

Members whose provider has no resume flag are marked `resumable: false` in the swarm record and the
briefing says so plainly, so nobody is promised continuity the CLI cannot deliver.

### Q3 — Swarm lifetime vs daemon lifetime

- An open swarm **keeps the daemon alive**: a `live` member is idle but resumable, so it counts
  toward `daemon._has_active_sessions()`. Otherwise the daemon would exit after 300s and the swarm
  would silently die.
- `babysitter_stop(all=true)` includes `live` sessions.
- A swarm has an **idle timeout** (`swarm_idle_timeout`, default 1800s). When no member has posted
  or received anything for that long, the daemon closes the swarm and stops its members. This is
  the safety valve that stops a swarm from pinning the daemon forever.
- The worker CLI resolves the daemon port from `state/daemon.json` **at call time**, not from a
  value baked into the worker's env, so a daemon restart on a new port does not strand live members.

### Q4 — Can a worker DM the director

**Yes.** `director` is a reserved recipient name. A DM addressed to it wakes nothing (the director
is not a worker session) but is recorded, shows up in `babysitter_swarm inbox` and in the board's DM
list, and is marked read when the director reads it. This lets a worker escalate to the human
through the same channel its peers use.

### Q5 — Where the risky-prompt gate applies

The gate is applied to **the DM body only**, because the DM is the actionable instruction channel.
A DM whose body trips a risky rule pauses the target session with an approval
(`action_type: "swarm_dm"`), exactly like a director prompt.

Board posts are notes, not instructions, so they are **not** gated — refusing to store a note
because it quotes `rm -rf` would be a worse failure than storing it. But a board post's text later
flows into wake prompts, so any board post that trips the policy screen is **excluded from the
injected context**, and the agent is told how many posts were withheld. Both channels are covered
without false-positiveing on quotes.

### Q6 — Director `dm` / `post` on the model path

**Yes, both.** `babysitter_swarm` gains `dm` and `post` actions. The user asked for 1-to-1
messaging and for the director to be part of the conversation, not only an observer of it. A
director DM wakes the member exactly like a peer DM does.

### Q7 — Turn-budget accounting

- The budget is **global to the swarm**, not per member. One chatty member must not be able to
  starve the others, and a swarm-level number is the cost-control knob a user actually wants.
- Only **wake-ups** count. The initial spawn turn is the setup cost the user asked for; the budget
  bounds the conversation.
- On close, member sessions go to `stopped` (not `completed`) — the swarm was torn down, it did not
  finish its work.
- `swarm_turn_budget` is configurable via `babysitter_config` on the model path, matching
  `max_turns`, which is already model-path settable.

### Q8 — A denied swarm DM must not kill the member

On deny, the member returns to `live`, not `stopped`, and the sender is told the message was
refused. One denied message should not end a swarm member's life. This needs a swarm-aware branch
in `decide_approval` keyed on `action_type == "swarm_dm"`.

## Known limits, stated honestly

- A worker with shell access to the shared state directory can read `state/daemon.json` and
  therefore the master daemon token. This is **not a new escalation**: the same worker can already
  run arbitrary shell commands in its cwd, and `CLAUDE.md` already states the approval gate is a
  workflow gate, "not a sandbox against a prompt-injected director". The swarm token is scoped
  separately so that *ordinary* worker traffic cannot reach the director's tools.
- The gate filters *prompt content*, not the commands a worker runs. A worker asked to delete
  something may still do so under its provider's own permission mode. The DM gate stops a peer
  from *issuing* such an instruction without the user seeing it.

## Review findings, fixed

A Codex reviewer (`gpt-6.2-sol`) read the implementation and reported twelve findings. All were
verified against the code before fixing; the design decisions above were left alone.

| # | Finding | Fix |
| --- | --- | --- |
| 1 | Worker-to-worker DMs always failed — `swarm_call` passed an undefined `swam` to `send_dm` | Fixed the variable; added an end-to-end HTTP test that DMs a peer and reads it back |
| 2 | `scope: "all"` widened *writes* as well as reads, letting a director post to / DM / stop another director's swarm | Reads still widen; mutations now require ownership (`_owns_swarm`). The user path (the panel) passes `trusted=True` |
| 3 | A gated DM was stored before screening, so the recipient could read a held or refused message | Gated messages are stored `held`: they never appear in an inbox and never reach a model until approved. A refused message stays held for good |
| 4 | Board posts entered wake prompts without the user's own deny rules | The context block now screens posts through `_evaluate_prompt`, which includes the configured allow/deny patterns |
| 5 | The idle sweep retired sessions without cancelling tasks, ran off the manager loop (racing on the state file), and a later approval could restart a closed swarm | The sweep is async and runs on the manager loop; it uses the shared `_close_swarm` teardown (which stops sessions properly); approving a DM checks the swarm is still open |
| 6 | Budget exhaustion closed the swarm but left live members behind, and the counter overshot the cap | The cap is checked before the counter moves; `_close_swarm` stops the members, so a closed swarm cannot pin the daemon |
| 7 | A DM could restart a stopped worker; DMs to a busy worker were never delivered | Only a `live` member is woken; a DM to a busy member waits and is delivered when the member returns to live (`_swarm_drain_pending`) |
| 8 | A limited inbox could strand older unread messages | Unread messages are paged first; the unread count counts unread, not all |
| 9 | The board could send a draft to the wrong swarm after switching | The draft and its DM target are bound to a swarm id and cleared on switch |
| 10 | Polling every 2s rebuilt the composer and stole the caret | The composer is created once and patched; only the body is rebuilt |
| 11 | The briefing assumed `python` was on PATH | The briefing uses the daemon's absolute `sys.executable`, quoted (with PowerShell's call operator on Windows) |
| 12 | Several tests asserted less than their names claimed | The passive-board test now posts through the worker call path; the identity test forges an author; the approval test asserts exactly one extra turn; new tests cover stopped members, busy members, held/denied messages and cross-director writes |

A second Codex pass (`gpt-6.2-sol`) verified the fixes against the code rather than the table above: all
twelve confirmed genuine. It found one further defect — approving a gated DM still resumed the member
when the *swarm record itself* had vanished, not only when it was closed. Fixed (`swarm_id and (not
swarm or swarm.get("closed"))`), with a regression test.


