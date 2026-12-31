"""Swarm operations for SessionManager: members, board, DMs, wakeups, lifecycle."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import providers
import swarm as swarm_mod
from records import _compact_usage, _utc_now

SWARM_RESPONSE_LIMIT = 10
SWARM_RESPONSE_TEXT_LIMIT = 1000
SWARM_WAKE_CONTEXT_POSTS = 5
SWARM_WAKE_CONTEXT_CHARS = 800


def _clip_swarm_text(text: Any, limit: int) -> str:
    """Clip a board/DM body for tool responses and wake context."""
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + f"… (+{len(value) - limit} chars clipped)"


def _compact_swarm_item(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    if "text" in out:
        out["text"] = _clip_swarm_text(out.get("text"), SWARM_RESPONSE_TEXT_LIMIT)
    return out


class SwarmMixin:
    """Swarm operations for SessionManager: members, board, DMs, wakeups, lifecycle."""

    def _swarm(self, swarm_id: str) -> dict[str, Any]:
        try:
            return self.swarm_store.get(swarm_id)
        except swarm_mod.SwarmError as exc:
            raise KeyError(str(exc)) from exc

    def _can_access_swarm(
        self,
        swarm: dict[str, Any],
        director: str | None,
        scope: str | None = None,
    ) -> bool:
        """A director sees its own swarms; scope='all' widens the view."""
        if self._scope_all(scope):
            return True
        norm = self._norm_director(director)
        owner = self._norm_director(swarm.get("director"))
        if norm is None:
            return owner is None
        return owner is None or owner == norm

    def _owns_swarm(
        self,
        swarm: dict[str, Any],
        director: str | None,
    ) -> bool:
        """Ownership, for anything that *changes* a swarm.

        scope='all' widens what a director can read, never what it can change:
        a director must not be able to post to, DM into, or stop another
        director's swarm. Only the user path (the panel) may act across
        directors.
        """
        norm = self._norm_director(director)
        owner = self._norm_director(swarm.get("director"))
        if norm is None:
            return owner is None
        return owner is None or owner == norm

    def _require_swarm_access(
        self,
        swarm: dict[str, Any],
        director: str | None,
        scope: str | None = None,
        write: bool = False,
        trusted: bool = False,
    ) -> None:
        if trusted:
            # The user's own path (the panel): the user has already decided.
            return
        allowed = (
            self._owns_swarm(swarm, director)
            if write
            else self._can_access_swarm(swarm, director, scope)
        )
        if not allowed:
            raise KeyError(f"Unknown swarm: {swarm.get('id')}")

    def _swarm_cli_path(self) -> str:
        """Absolute path of the worker-facing swarm CLI."""
        return str(Path(__file__).resolve().parent / "swarm_cli.py")

    def _swarm_python(self) -> str:
        """The interpreter to run the swarm CLI with, quoted for a shell.

        A bare "python" is not safe: the daemon may have been started with an
        absolute interpreter path, and the worker's shell need not have one on
        PATH. On Windows a quoted path also needs PowerShell's call operator.
        """
        exe = sys.executable or "python"
        if os.name == "nt" and " " in exe:
            return f'& "{exe}"'
        if " " in exe:
            return f'"{exe}"'
        return exe

    def _swarm_briefing(
        self,
        swarm: dict[str, Any],
        member_name: str,
        role: str,
        members: list[dict[str, Any]],
        resumable: bool,
    ) -> str:
        """The prefix that tells a worker how to take part in its swarm."""
        cli = self._swarm_cli_path()
        # The daemon's own interpreter, not a bare "python": the worker's shell
        # may not have one on PATH, and the CLI must be runnable everywhere.
        py = self._swarm_python()
        peers = ", ".join(
            f"{m.get('name')} ({m.get('role') or 'no role given'})" for m in members
        )
        lines = [
            "",
            "=" * 72,
            f"You are '{member_name}' in the agent-babysitter swarm '{swarm.get('name')}'.",
        ]
        if role:
            lines.append(f"Your role: {role}.")
        if peers:
            lines.append(f"Other members: {peers}.")
        lines += [
            "",
            "Talk to them with the babysitter swarm CLI (run it with your shell):",
            "",
            f'  {py} "{cli}" board-post "your message"',
            f'  {py} "{cli}" board-read',
            f'  {py} "{cli}" dm "<member>" "your message"',
            f'  {py} "{cli}" inbox',
            f'  {py} "{cli}" members',
            "",
            "Rules:",
            "- A board post is a note for others to read later. It does not wake anyone.",
            "- A DM wakes that member immediately for a new turn. Use it when you need an answer now.",
            "- At the start of a turn, catch up: read the board (board-read) and your inbox (inbox).",
            "- Do not DM the same member in a loop. Prefer a board post unless you need a reply now.",
        ]
        if not resumable:
            lines += [
                "- Note: your provider cannot resume a previous conversation, so each turn starts "
                "with a fresh context. Keep important findings on the board.",
            ]
        lines.append("=" * 72)
        return "\n".join(lines)

    async def swarm_create(
        self,
        name: str,
        members: list[dict[str, Any]],
        director: str | None = None,
        turn_budget: int | None = None,
    ) -> dict[str, Any]:
        """Create a swarm: N named workers that share a board and can DM each other."""
        specs = [m for m in (members or []) if isinstance(m, dict)]
        if not specs:
            raise ValueError("A swarm needs at least one member.")
        if len(specs) > 32:
            raise ValueError("A swarm can have at most 32 members.")

        owner_director = self._norm_director(director)
        budget = int(
            turn_budget
            if turn_budget is not None
            else self.config.get("swarm_turn_budget", swarm_mod.DEFAULT_TURN_BUDGET)
        )
        if budget < 1:
            raise ValueError("turn_budget must be >= 1.")

        # Validate every member before creating anything.
        seen: set[str] = set()
        for idx, spec in enumerate(specs):
            raw_provider = str(spec.get("provider", "claude")).strip().lower()
            provider = providers.normalize_provider(raw_provider)
            if not providers.is_supported(provider):
                raise ValueError(
                    f"Member {idx}: unsupported provider '{raw_provider}'. "
                    f"Expected one of {providers.list_provider_names()}."
                )
            member_name = str(spec.get("name") or "").strip().lower().replace(" ", "-")
            if not member_name:
                raise ValueError(f"Member {idx}: 'name' is required.")
            if member_name == "director":
                raise ValueError("Member 'director' is reserved for the owner.")
            if member_name in seen:
                raise ValueError(f"Member {idx}: duplicate name '{member_name}'.")
            seen.add(member_name)
            if not str(spec.get("prompt", "")).strip():
                raise ValueError(f"Member {idx}: 'prompt' is required.")

        swarm = self.swarm_store.create(name, owner_director, budget)

        # Build the member roster first so every briefing can name every peer.
        roster: list[dict[str, Any]] = []
        for spec in specs:
            provider = providers.normalize_provider(str(spec.get("provider", "claude")).strip().lower())
            roster.append(
                {
                    "name": str(spec.get("name")).strip().lower().replace(" ", "-"),
                    "role": str(spec.get("role") or "")[:120],
                    "provider": provider,
                    "resumable": providers.supports_resume(provider),
                }
            )

        created: list[dict[str, Any]] = []
        try:
            # Register the whole roster and mint every token BEFORE any worker
            # starts. A member whose first turn begins early must still find
            # its peers on the roster and its own token already in place.
            for entry in roster:
                self.swarm_store.add_member(
                    swarm,
                    entry["name"],
                    "",
                    role=entry["role"],
                    provider=entry["provider"],
                    resumable=entry["resumable"],
                )
                # The token is per member, so one worker cannot speak as another.
                self.swarm_store.set_member_token(swarm["id"], entry["name"])

            for spec, entry in zip(specs, roster):
                prompt = str(spec.get("prompt", "")).strip()
                briefing = self._swarm_briefing(
                    swarm,
                    entry["name"],
                    entry["role"],
                    [m for m in roster if m["name"] != entry["name"]],
                    entry["resumable"],
                )
                spawned = await self.spawn(
                    [
                        {
                            "provider": entry["provider"],
                            "prompt": briefing + "\n\nYour task:\n" + prompt,
                            "cwd": spec.get("cwd"),
                            "model": spec.get("model"),
                            "effort": spec.get("effort"),
                            "mode": spec.get("mode"),
                            "tier": spec.get("tier"),
                            "name": f"{swarm.get('name')}-{entry['name']}",
                            "swarm_id": swarm["id"],
                            "swarm_member": entry["name"],
                        }
                    ],
                    director=director,
                )
                session_id = spawned["sessions"][0]["id"]
                member = swarm["members"][entry["name"]]
                member["session_id"] = session_id
                member["model"] = spawned["sessions"][0].get("model")
                member["tier"] = spawned["sessions"][0].get("tier")
                self.swarm_store.save()
                created.append(
                    {
                        "name": entry["name"],
                        "role": entry["role"],
                        "provider": entry["provider"],
                        "session_id": session_id,
                        "model": spawned["sessions"][0].get("model"),
                        "tier": spawned["sessions"][0].get("tier"),
                        "resumable": entry["resumable"],
                    }
                )
        except Exception:
            # A half-built swarm is worse than none: close it through the normal
            # path so started members are stopped and minted tokens revoked.
            await self._close_swarm(swarm, "Creation failed.")
            raise

        self.swarm_store.post(
            swarm,
            "system",
            f"Swarm '{swarm.get('name')}' created with {len(created)} member(s).",
            kind="system",
        )
        return {
            "swarm_id": swarm["id"],
            "name": swarm["name"],
            "non_blocking": True,
            "members": created,
            "turn_budget": budget,
            "summary": (
                f"Created swarm '{swarm.get('name')}' ({swarm['id']}) with "
                f"{len(created)} member(s). Non-blocking: members talk to each other in the "
                "background; check the board later with babysitter_swarm."
            ),
        }

    def swarm_list(
        self,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        rows = self.swarm_store.list(self._norm_director(director), self._scope_all(scope))
        compact = [
            {
                "swarm_id": s.get("id"),
                "name": s.get("name"),
                "director": s.get("director"),
                "created_at": s.get("created_at"),
                "closed": bool(s.get("closed")),
                "members": len(s.get("members") or {}),
                "board_posts": len(s.get("board") or []),
                "turns_used": s.get("turns_used", 0),
                "turn_budget": s.get("turn_budget"),
            }
            for s in rows
        ]
        return {
            "count": len(compact),
            "summary": f"{len(compact)} swarm(s)",
            "swarms": compact,
        }

    def swarm_status(
        self,
        swarm_id: str,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        swarm = self._swarm(swarm_id)
        self._require_swarm_access(swarm, director, scope)
        members = []
        for name, member in (swarm.get("members") or {}).items():
            session = self.sessions.get(str(member.get("session_id") or ""))
            row = dict(member)
            row["session_status"] = session.get("status") if session else "unknown"
            row["turns"] = session.get("turns") if session else 0
            usage = _compact_usage(session.get("usage")) if session else None
            if usage:
                row["usage"] = usage
            members.append(row)
        members.sort(key=lambda m: str(m.get("name")))
        unread = self.swarm_store.unread_count(swarm, "director")
        return {
            "swarm_id": swarm.get("id"),
            "name": swarm.get("name"),
            "director": swarm.get("director"),
            "closed": bool(swarm.get("closed")),
            "close_reason": swarm.get("close_reason"),
            "members": members,
            "turns_used": swarm.get("turns_used", 0),
            "turn_budget": swarm.get("turn_budget"),
            "turns_left": self.swarm_store.budget_left(swarm),
            "board_posts": len(swarm.get("board") or []),
            "unread_dms": unread,
            "summary": (
                f"Swarm '{swarm.get('name')}' ({swarm.get('id')}): {len(members)} member(s), "
                f"{len(swarm.get('board') or [])} board post(s), {unread} unread DM(s), "
                f"{self.swarm_store.budget_left(swarm)} turn(s) left."
            ),
        }

    def swarm_board(
        self,
        swarm_id: str,
        limit: int = SWARM_RESPONSE_LIMIT,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        swarm = self._swarm(swarm_id)
        self._require_swarm_access(swarm, director, scope)
        posts = [
            _compact_swarm_item(post)
            for post in self.swarm_store.board(swarm, limit)
            if isinstance(post, dict)
        ]
        return {
            "swarm_id": swarm.get("id"),
            "count": len(posts),
            "summary": f"{len(posts)} board post(s) in swarm '{swarm.get('name')}'",
            "posts": posts,
        }

    def swarm_inbox(
        self,
        swarm_id: str,
        ack: bool = False,
        limit: int = SWARM_RESPONSE_LIMIT,
        director: str | None = None,
        scope: str | None = None,
        trusted: bool = False,
    ) -> dict[str, Any]:
        swarm = self._swarm(swarm_id)
        # Reading is widened by scope; marking read is a change, so it needs
        # ownership (or the trusted user path).
        self._require_swarm_access(swarm, director, scope, write=ack, trusted=trusted)
        messages = [
            _compact_swarm_item(message)
            for message in self.swarm_store.inbox(swarm, "director", limit, mark_read=ack)
            if isinstance(message, dict)
        ]
        return {
            "swarm_id": swarm.get("id"),
            "count": len(messages),
            "acknowledged": bool(ack),
            "summary": f"{len(messages)} DM(s) addressed to the director",
            "messages": messages,
        }

    def swarm_post(
        self,
        swarm_id: str,
        text: str,
        director: str | None = None,
        scope: str | None = None,
        trusted: bool = False,
    ) -> dict[str, Any]:
        """The director posts a note on the swarm board."""
        swarm = self._swarm(swarm_id)
        self._require_swarm_access(swarm, director, scope, write=True, trusted=trusted)
        if swarm.get("closed"):
            raise ValueError("This swarm is closed.")
        if not str(text or "").strip():
            raise ValueError("'text' must not be empty.")
        post = self.swarm_store.post(swarm, "director", text)
        return {
            "swarm_id": swarm.get("id"),
            "post": _compact_swarm_item(post),
            "summary": f"Posted to the board of swarm '{swarm.get('name')}'",
        }

    async def swarm_dm(
        self,
        swarm_id: str,
        to: str,
        text: str,
        director: str | None = None,
        scope: str | None = None,
        trusted: bool = False,
    ) -> dict[str, Any]:
        """The director messages a member, waking it for a new turn."""
        swarm = self._swarm(swarm_id)
        self._require_swarm_access(swarm, director, scope, write=True, trusted=trusted)
        if swarm.get("closed"):
            raise ValueError("This swarm is closed.")
        if not str(text or "").strip():
            raise ValueError("'text' must not be empty.")
        recipient = str(to or "").strip().lower()
        if recipient == "director":
            raise ValueError("The director cannot DM itself.")
        member = (swarm.get("members") or {}).get(recipient)
        if not member:
            raise KeyError(f"No swarm member named '{recipient}'.")
        message = self.swarm_store.send_dm(
            swarm, "director", recipient, text, trusted=trusted
        )
        session_id = str(member.get("session_id") or "")
        session = self.sessions.get(session_id)
        if not session:
            raise KeyError(f"Session {session_id} is gone; stop the swarm.")
        woken = await self._swarm_wake(swarm, member, message, session, trusted=trusted)
        return {
            "swarm_id": swarm.get("id"),
            "message": _compact_swarm_item(message),
            "session_id": session_id,
            "woken": woken,
            "summary": (
                f"DM sent to '{recipient}' in swarm '{swarm.get('name')}'"
                + (". The member is now working on it." if woken else ".")
            ),
        }

    async def swarm_stop(
        self,
        swarm_id: str,
        director: str | None = None,
        scope: str | None = None,
        trusted: bool = False,
    ) -> dict[str, Any]:
        """Close a swarm and stop every member session."""
        swarm = self._swarm(swarm_id)
        self._require_swarm_access(swarm, director, scope, write=True, trusted=trusted)
        stopped: list[str] = []
        for member in (swarm.get("members") or {}).values():
            session_id = str(member.get("session_id") or "")
            session = self.sessions.get(session_id)
            if not session:
                continue
            if session.get("status") in ("queued", "running", "waiting_approval", "live"):
                stopped.append(session_id)
        await self._close_swarm(swarm, "Stopped by the director.")
        return {
            "swarm_id": swarm.get("id"),
            "stopped": stopped,
            "summary": (
                f"Swarm '{swarm.get('name')}' closed; stopped {len(stopped)} member session(s)."
            ),
        }

    def _swarm_context_block(
        self,
        swarm: dict[str, Any],
        cwd: str = "",
        limit: int = SWARM_WAKE_CONTEXT_POSTS,
    ) -> str:
        """Recent board posts for the wake prompt, minus anything the policy screen rejects.

        The screen is the same one a director prompt goes through, including
        the user's own allow/deny rules — otherwise a post that a custom deny
        rule forbids would still reach the model.
        """
        posts = self.swarm_store.board(swarm, limit)
        kept: list[str] = []
        withheld = 0
        for post in posts:
            text = str(post.get("text") or "")
            if text and self._evaluate_prompt(text, cwd).action == "pause":
                withheld += 1
                continue
            kept.append(
                f"[{post.get('author')}] {_clip_swarm_text(text, SWARM_WAKE_CONTEXT_CHARS)}"
            )
        if not kept:
            return ""
        block = "Recent board posts:\n" + "\n".join(kept)
        if withheld:
            block += f"\n({withheld} board post(s) were withheld: they matched a risky-command rule.)"
        return block

    def _hold_swarm_dm(
        self,
        swarm: dict[str, Any],
        member: dict[str, Any],
        message: dict[str, Any],
        session: dict[str, Any],
        prompt: str,
        decision: Any,
        busy: bool,
    ) -> None:
        """Hold a risky DM for approval. A busy member keeps running its turn."""
        session_id = str(member.get("session_id") or session.get("id") or "")
        message["held"] = True
        approval = self._create_approval(
            session_id=session_id,
            action_type="swarm_dm",
            reason=(
                f"A message from swarm member '{message.get('from')}' matched a risky rule: "
                f"{decision.reason}"
            ),
            payload={
                "provider": session.get("provider"),
                "director": swarm.get("director"),
                "cwd": session.get("cwd"),
                "prompt": prompt,
                "model": session.get("model"),
                "effort": session.get("effort"),
                "swarm_id": swarm.get("id"),
                "swarm_member": member.get("name"),
                "dm_from": message.get("from"),
                "dm_id": message.get("id"),
            },
        )
        now = _utc_now()
        if not busy:
            session["status"] = "waiting_approval"
            session["pending_approval_id"] = approval["approval_id"]
            session["error"] = decision.reason
            session["acknowledged"] = False
            session["finished_at"] = now
            session["updated_at"] = now
        self._append_log(
            session_id,
            {
                "kind": "swarm_dm_paused",
                "approval_id": approval["approval_id"],
                "from": message.get("from"),
                "reason": decision.reason,
            },
        )
        self._save_sessions()
        if not busy:
            self._notify_completion(session)
        self.swarm_store.post(
            swarm,
            "system",
            f"A message to '{member.get('name')}' was held for your approval.",
            kind="system",
        )

    async def _swarm_wake(
        self,
        swarm: dict[str, Any],
        member: dict[str, Any],
        message: dict[str, Any],
        session: dict[str, Any],
        trusted: bool = False,
    ) -> bool:
        """Start a new turn on a member's session because it received a DM.

        The DM body goes through the same risky-prompt gate as a director prompt,
        even while the recipient is busy: a risky message is held before it can
        be read from the inbox or reach a model. A gated message is *held*: it
        stays out of the recipient's inbox and out of every prompt until the
        user approves it.
        """
        if swarm.get("closed"):
            return False
        if message.get("held"):
            # Already held for approval or refused.
            return False
        session_id = str(member.get("session_id") or "")
        if not session_id or session_id not in self.sessions:
            return False
        status = str(session.get("status") or "")
        busy = status in ("queued", "running", "waiting_approval")
        if not busy and status != "live":
            # The member is finished, failed or stopped. A DM must not
            # resurrect it.
            return False

        dm_body = str(message.get("text") or "")
        cwd = session.get("cwd") or ""
        prompt = self._swarm_wake_prompt(swarm, member, dm_body, cwd)

        if not busy:
            try:
                self._check_usage_caps(session)
            except RuntimeError as exc:
                self.swarm_store.post(
                    swarm,
                    "system",
                    f"{member.get('name')} was not woken: {exc}",
                    kind="system",
                )
                return False
            max_turns = int(self.config.get("max_turns") or 0)
            if max_turns > 0 and int(session.get("turns", 0)) >= max_turns:
                self.swarm_store.post(
                    swarm,
                    "system",
                    f"{member.get('name')} hit max_turns={max_turns}; the DM was not delivered.",
                    kind="system",
                )
                return False
            if self.swarm_store.budget_left(swarm) <= 0:
                await self._close_swarm(swarm, "Turn budget exhausted.")
                return False

        if not (trusted or message.get("trusted") or message.get("approved")):
            decision = self._evaluate_prompt(dm_body, cwd)
            if decision.action == "pause":
                self._hold_swarm_dm(
                    swarm, member, message, session, prompt, decision, busy
                )
                return False

        if busy:
            # The member is busy; the DM waits in its inbox and is delivered
            # when the member comes back to live.
            return False

        # Only an actual model wake-up charges the swarm turn budget: a held
        # message charges it when approved, and a denied one charges nothing.
        if not self.swarm_store.consume_turn(swarm):
            await self._close_swarm(swarm, "Turn budget exhausted.")
            return False
        self._append_log(
            session_id,
            {"kind": "swarm_dm", "from": message.get("from"), "text": dm_body},
        )
        message["read"] = True
        self._schedule_turn(session_id, prompt)
        member["status"] = "live"
        self.swarm_store.touch(swarm)
        self.swarm_store.save()
        return True

    async def _charge_swarm_turn(self, session: dict[str, Any]) -> None:
        """Charge one turn for a direct send to a swarm member.

        A closed swarm cannot be restarted through the generic send path, and
        every member turn counts against the swarm's turn budget.
        """
        swarm_id = session.get("swarm_id")
        if not swarm_id:
            return
        swarm = self.swarm_store.find(str(swarm_id))
        if not swarm or swarm.get("closed"):
            raise RuntimeError("This swarm is closed; start a new swarm to continue.")
        if not self.swarm_store.consume_turn(swarm):
            await self._close_swarm(swarm, "Turn budget exhausted.")
            raise RuntimeError("The swarm's turn budget is exhausted; the swarm was closed.")

    async def _close_swarm(self, swarm: dict[str, Any], reason: str) -> None:
        """Close a swarm and retire its members, using the normal stop path.

        Closing without stopping the members would leave live sessions behind:
        the daemon counts them as active, so a closed swarm could pin it open
        forever.
        """
        if swarm.get("closed"):
            return
        # Close first: nothing may start a new turn in a closed swarm.
        self.swarm_store.close(swarm, reason)
        for member in (swarm.get("members") or {}).values():
            session_id = str(member.get("session_id") or "")
            session = self.sessions.get(session_id)
            if not session:
                continue
            if session.get("status") in ("queued", "running", "waiting_approval", "live"):
                await self.stop(session_id=session_id, scope="all")
        self.swarm_store.revoke_swarm_tokens(str(swarm.get("id")))

    async def _swarm_drain_pending(self, swarm: dict[str, Any], member: dict[str, Any]) -> None:
        """Deliver DMs that arrived while the member was busy."""
        recipient = str(member.get("name") or "")
        session_id = str(member.get("session_id") or "")
        session = self.sessions.get(session_id)
        if not session or session.get("status") != "live":
            return
        pending = self.swarm_store.pending_for(swarm, recipient)
        if not pending:
            return
        for message in pending:
            if session.get("status") != "live":
                return
            await self._swarm_wake(
                swarm, member, message, session,
                trusted=bool(message.get("trusted")),
            )

    def _swarm_wake_prompt(
        self,
        swarm: dict[str, Any],
        member: dict[str, Any],
        dm_body: str,
        cwd: str = "",
    ) -> str:
        """The prompt a woken member receives: the DM, plus the board context."""
        parts = [
            "",
            f"[swarm '{swarm.get('name')}'] You received a direct message.",
            "",
            dm_body,
        ]
        peers = ", ".join(
            f"{m.get('name')} ({m.get('role') or 'no role given'})"
            for m in (swarm.get("members") or {}).values()
        )
        if peers:
            parts += ["", f"Swarm members: {peers}"]
        block = self._swarm_context_block(swarm, cwd)
        if block:
            parts += ["", block]
        parts += [
            "",
            "Reply with a DM if you need an answer, or post to the board otherwise.",
        ]
        return "\n".join(parts)

    async def swarm_call(
        self,
        token: str,
        action: str,
        args: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Handle a call from a swarm worker (the /swarm/call endpoint)."""
        args = args or {}
        resolved = self.swarm_store.member_by_token(token)
        if not resolved:
            # The swarm may have been created by another manager instance
            # sharing this state dir; re-read before giving up.
            self.swarm_store.reload()
            resolved = self.swarm_store.member_by_token(token)
        if not resolved:
            raise PermissionError("Unknown swarm token.")
        swarm_id, member_name = resolved
        swarm = self.swarm_store.find(swarm_id)
        if not swarm:
            raise PermissionError("Unknown swarm.")
        if swarm.get("closed"):
            raise PermissionError("This swarm is closed.")
        member = (swarm.get("members") or {}).get(member_name)
        if not member:
            raise PermissionError("Unknown swarm member.")
        session_id = str(member.get("session_id") or "")
        session = self.sessions.get(session_id) or {}

        name = str(action or "").strip()
        if name == "board_post":
            text = str(args.get("text") or "")
            if not text.strip():
                raise ValueError("'text' must not be empty.")
            post = self.swarm_store.post(swarm, member_name, text)
            return {
                "ok": True,
                "post": post,
                "summary": f"Posted to the board of swarm '{swarm.get('name')}'.",
            }
        if name == "board_read":
            posts = self.swarm_store.board(swarm, int(args.get("limit") or 20))
            return {
                "ok": True,
                "posts": posts,
                "summary": f"{len(posts)} board post(s).",
            }
        if name == "dm_send":
            recipient = str(args.get("to") or "").strip().lower()
            text = str(args.get("text") or "")
            if not text.strip():
                raise ValueError("'text' must not be empty.")
            if recipient == member_name:
                raise ValueError("You cannot DM yourself.")
            if recipient == "director":
                message = self.swarm_store.send_dm(swarm, member_name, "director", text)
                return {
                    "ok": True,
                    "message": message,
                    "summary": "Message sent to the director.",
                }
            target = (swarm.get("members") or {}).get(recipient)
            if not target:
                raise KeyError(f"No swarm member named '{recipient}'.")
            message = self.swarm_store.send_dm(swarm, member_name, recipient, text)
            target_session = self.sessions.get(str(target.get("session_id") or ""))
            woken = False
            if target_session:
                woken = await self._swarm_wake(swarm, target, message, target_session)
            return {
                "ok": True,
                "message": message,
                "woken": woken,
                "summary": (
                    f"Message sent to '{recipient}'."
                    + (" They are working on it now." if woken else "")
                ),
            }
        if name == "inbox":
            messages = self.swarm_store.inbox(
                swarm,
                member_name,
                int(args.get("limit") or 20),
                mark_read=True,
                unread_only=True,
            )
            return {
                "ok": True,
                "messages": messages,
                "summary": f"{len(messages)} unread message(s).",
            }
        if name == "members":
            roster = []
            for m_name, m in (swarm.get("members") or {}).items():
                s = self.sessions.get(str(m.get("session_id") or ""))
                roster.append(
                    {
                        "name": m_name,
                        "role": m.get("role"),
                        "provider": m.get("provider"),
                        "status": s.get("status") if s else "unknown",
                        "resumable": m.get("resumable", True),
                        "is_you": m_name == member_name,
                    }
                )
            return {
                "ok": True,
                "members": roster,
                "summary": f"{len(roster)} member(s) in swarm '{swarm.get('name')}'.",
            }
        raise ValueError(f"Unknown swarm action: {name}")

    async def sweep_idle_swarms(self) -> list[str]:
        """Close swarms that have been quiet for too long. Returns closed ids.

        Must run on the manager's event loop: it stops member sessions, and
        the state files are written from there.
        """
        timeout = int(self.config.get("swarm_idle_timeout", swarm_mod.DEFAULT_IDLE_TIMEOUT) or 0)
        closed: list[str] = []
        for swarm in self.swarm_store.idle_swarms(timeout):
            # A member in the middle of a turn (or waiting on an approval) is
            # activity, even though it has not touched the board: closing the
            # swarm now would kill the running turn.
            if self._swarm_has_active_member(swarm):
                continue
            await self._close_swarm(swarm, "Idle timeout.")
            closed.append(str(swarm.get("id")))
        return closed

    def _swarm_has_active_member(self, swarm: dict[str, Any]) -> bool:
        for member in (swarm.get("members") or {}).values():
            session = self.sessions.get(str(member.get("session_id") or ""))
            if session and session.get("status") in ("queued", "running", "waiting_approval"):
                return True
        return False

    def _swarm_env_for(self, session: dict[str, Any]) -> dict[str, str] | None:
        """The environment a swarm member's process needs to talk to its swarm.

        The token is per member, so a worker can only act as itself. The URL is
        resolved at call time from the daemon info file, so a daemon restart on a
        new port does not strand live members.
        """
        swarm_id = session.get("swarm_id")
        member = session.get("swarm_member")
        if not swarm_id or not member:
            return None
        token = self.swarm_store.token_for(str(swarm_id), str(member))
        if not token:
            return None
        return {
            "BABYSITTER_SWARM_TOKEN": token,
            "BABYSITTER_SWARM_ID": str(swarm_id),
            "BABYSITTER_SWARM_MEMBER": str(member),
            "BABYSITTER_STATE_DIR": str(self.state_dir),
        }

    async def _swarm_after_turn(self, session: dict[str, Any], exit_code: int) -> None:
        """A swarm member finished a turn: publish its reply to the board.

        The board is how a member tells its peers what it found without
        spending a model call to wake them. Any DM that arrived while the
        member was busy is delivered now that it is live again.
        """
        swarm_id = session.get("swarm_id")
        member_name = session.get("swarm_member")
        if not swarm_id or not member_name:
            return
        swarm = self.swarm_store.find(str(swarm_id))
        if not swarm or swarm.get("closed"):
            return
        member = (swarm.get("members") or {}).get(str(member_name))
        if member:
            member["status"] = "live"
        reply = str(session.get("last_message") or "").strip()
        if reply:
            self.swarm_store.post(swarm, str(member_name), reply)
        # The turn just ended: count it as activity so a long turn does not
        # leave the swarm looking idle the moment it finishes.
        self.swarm_store.touch(swarm)
        self.swarm_store.save()
        if member:
            await self._swarm_drain_pending(swarm, member)

    def _swarm_find_message(self, swarm: dict[str, Any], message_id: str) -> dict[str, Any] | None:
        if not message_id:
            return None
        for message in swarm.get("dms", []):
            if message.get("id") == message_id:
                return message
        return None

    def _swarm_release_message(
        self, swarm: dict[str, Any] | None, message_id: str, mark_read: bool = True
    ) -> None:
        """Make an approved message readable.

        It is marked read as well as released when it wakes the member at once,
        so the pending-drain does not deliver it a second time. A message
        released while the member is busy stays unread so the drain delivers it,
        and is marked approved so it is never gated again.
        """
        if not swarm:
            return
        message = self._swarm_find_message(swarm, message_id)
        if message is not None:
            message["held"] = False
            message["approved"] = True
            if mark_read:
                message["read"] = True
            self.swarm_store.save()

    def _swarm_refuse_message(self, approval: dict[str, Any]) -> None:
        """Keep a denied message unreadable, and tell the sender it was refused."""
        payload = approval.get("payload") or {}
        swarm_id = payload.get("swarm_id")
        if not swarm_id:
            return
        swarm = self.swarm_store.find(str(swarm_id))
        if not swarm:
            return
        message = self._swarm_find_message(swarm, str(payload.get("dm_id") or ""))
        if message is not None:
            # Mark it refused: it stays out of every inbox for good.
            message["held"] = True
            message["refused"] = True
            self.swarm_store.save()

    def _notify_swarm_dm_result(
        self,
        approval: dict[str, Any],
        approved: bool,
        note: str | None = None,
    ) -> None:
        """Tell the swarm that a gated message was approved or refused."""
        payload = approval.get("payload") or {}
        swarm_id = payload.get("swarm_id")
        sender = payload.get("dm_from")
        if not swarm_id or not sender:
            return
        swarm = self.swarm_store.find(str(swarm_id))
        if not swarm or swarm.get("closed"):
            return
        member = payload.get("swarm_member") or "?"
        verdict = "was delivered to" if approved else "was refused for"
        extra = f" ({note})" if note else ""
        self.swarm_store.post(
            swarm,
            "system",
            f"Your message {verdict} '{member}'{extra}.",
            kind="system",
        )
