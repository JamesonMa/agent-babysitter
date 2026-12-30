"""Swarm state for agent-babysitter: shared boards, member-to-member messages,
and the scoped tokens that let a worker reach its own swarm.

The daemon owns every write here. A worker never touches these files: it
calls the daemon over loopback with the member token it was given at spawn
time, and the daemon applies the change under its own rules (director scope,
swarm scope, token scope).

Files under the shared state dir:

  swarms.json        the swarms, their members, boards and messages
  swarm_tokens.json  the per-member tokens, kept apart from the board data
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TURN_BUDGET = 40
DEFAULT_IDLE_TIMEOUT = 1800
MAX_BOARD_POSTS = 500
MAX_MESSAGES = 500
MAX_TEXT = 4000


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def tokens_equal(a: str, b: str) -> bool:
    """Constant-time token comparison."""
    return secrets.compare_digest(str(a or ""), str(b or ""))


def mint_token() -> str:
    return secrets.token_urlsafe(32)


def _safe_chmod(path: Path, mode: int) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _clip(text: Any, limit: int = MAX_TEXT) -> str:
    value = str(text or "").strip()
    return value[:limit]


class SwarmError(Exception):
    """A swarm operation was refused. The message is safe to show a worker."""


class SwarmStore:
    """Persistent swarms: members, boards, and direct messages."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.swarms_file = self.state_dir / "swarms.json"
        self.tokens_file = self.state_dir / "swarm_tokens.json"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.swarms: dict[str, Any] = self._load(self.swarms_file, {"swarms": {}})
        self.tokens: dict[str, Any] = self._load(self.tokens_file, {})
        self._normalize_state()

    def _normalize_state(self) -> None:
        """Drop corrupt entries so one bad row cannot break list/status calls."""
        raw_swarms = self.swarms.get("swarms")
        clean_swarms: dict[str, Any] = {}
        if isinstance(raw_swarms, dict):
            for sid, swarm in raw_swarms.items():
                if not isinstance(swarm, dict):
                    continue
                members = swarm.get("members")
                swarm["members"] = (
                    {k: v for k, v in members.items() if isinstance(v, dict)}
                    if isinstance(members, dict)
                    else {}
                )
                for key in ("board", "dms"):
                    items = swarm.get(key)
                    swarm[key] = (
                        [item for item in items if isinstance(item, dict)]
                        if isinstance(items, list)
                        else []
                    )
                clean_swarms[str(sid)] = swarm
        self.swarms["swarms"] = clean_swarms
        if not isinstance(self.tokens, dict):
            self.tokens = {}
        self.tokens = {k: v for k, v in self.tokens.items() if isinstance(v, dict)}

    # -- persistence --

    def _load(self, path: Path, default: Any) -> Any:
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return default
        except json.JSONDecodeError:
            data = None
        else:
            if isinstance(data, dict):
                return data
            data = None
        # Keep a copy of a corrupt file (bad JSON or a non-object top level)
        # instead of overwriting it later.
        try:
            path.replace(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass
        return default

    def _write(self, path: Path, data: Any, mode: int = 0o600) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        _safe_chmod(path, mode)

    def save(self) -> None:
        self._write(self.swarms_file, self.swarms)
        self._write(self.tokens_file, self.tokens)

    def reload(self) -> None:
        """Re-read the swarm files from disk.

        The daemon is normally the only writer, but the state is shared: a
        swarm created through one manager instance must be visible to another
        that is already running.
        """
        self.swarms = self._load(self.swarms_file, {"swarms": {}})
        self.tokens = self._load(self.tokens_file, {})
        self._normalize_state()

    # -- swarms --

    def create(
        self,
        name: str,
        director: str | None,
        turn_budget: int = DEFAULT_TURN_BUDGET,
    ) -> dict[str, Any]:
        swarm_id = new_id("swm")
        now = _utc_now()
        swarm = {
            "id": swarm_id,
            "name": _clip(name, 120) or swarm_id,
            "director": director,
            "created_at": now,
            "last_activity": now,
            "closed": False,
            "close_reason": None,
            "turn_budget": max(
                1,
                int(DEFAULT_TURN_BUDGET if turn_budget is None else turn_budget),
            ),
            "turns_used": 0,
            "members": {},
            "board": [],
            "dms": [],
        }
        self.swarms["swarms"][swarm_id] = swarm
        self.save()
        return swarm

    def get(self, swarm_id: str) -> dict[str, Any]:
        swarm = self.swarms.get("swarms", {}).get(str(swarm_id))
        if not swarm:
            raise SwarmError(f"Unknown swarm: {swarm_id}")
        return swarm

    def find(self, swarm_id: str) -> dict[str, Any] | None:
        return self.swarms.get("swarms", {}).get(str(swarm_id))

    def list(self, director: str | None = None, scope_all: bool = False) -> list[dict[str, Any]]:
        rows = list(self.swarms.get("swarms", {}).values())
        if not scope_all and director:
            rows = [s for s in rows if not s.get("director") or s.get("director") == director]
        elif not scope_all and not director:
            rows = [s for s in rows if not s.get("director")]
        rows.sort(key=lambda s: str(s.get("created_at") or ""), reverse=True)
        return rows

    def touch(self, swarm: dict[str, Any]) -> None:
        swarm["last_activity"] = _utc_now()

    def close(self, swarm: dict[str, Any], reason: str) -> None:
        if swarm.get("closed"):
            return
        swarm["closed"] = True
        swarm["close_reason"] = _clip(reason, 200)
        self.post(swarm, "system", f"Swarm closed: {swarm['close_reason']}", kind="system")

    # -- members --

    def add_member(
        self,
        swarm: dict[str, Any],
        name: str,
        session_id: str,
        role: str = "",
        provider: str = "",
        model: str | None = None,
        tier: str | None = None,
        resumable: bool = True,
    ) -> dict[str, Any]:
        member_name = _clip(name, 60).strip().lower().replace(" ", "-")
        if not member_name:
            raise SwarmError("A swarm member needs a name.")
        if member_name == "director":
            raise SwarmError("'director' is reserved for the owner.")
        if member_name in swarm.get("members", {}):
            raise SwarmError(f"Swarm member '{member_name}' already exists.")
        member = {
            "name": member_name,
            "session_id": session_id,
            "role": _clip(role, 120),
            "provider": provider,
            "model": model,
            "tier": tier,
            "status": "live",
            "resumable": bool(resumable),
            "created_at": _utc_now(),
        }
        swarm.setdefault("members", {})[member_name] = member
        self.post(swarm, "system", f"{member_name} joined the swarm.", kind="system")
        return member

    def member(self, swarm: dict[str, Any], name: str) -> dict[str, Any]:
        members = swarm.get("members", {})
        found = members.get(str(name))
        if not found:
            raise SwarmError(f"No swarm member named '{name}'.")
        return found

    # -- tokens --

    def _token_key(self, swarm_id: str, member: str) -> str:
        return f"{swarm_id}:{member}"

    def set_member_token(self, swarm_id: str, member: str, token: str | None = None) -> str:
        token = token or mint_token()
        key = self._token_key(swarm_id, member)
        self.tokens[key] = {
            "swarm_id": swarm_id,
            "member": member,
            "token": token,
            "created_at": _utc_now(),
        }
        self.save()
        return token

    def token_for(self, swarm_id: str, member: str) -> str | None:
        entry = self.tokens.get(self._token_key(swarm_id, member))
        return str(entry.get("token")) if entry else None

    def member_by_token(self, token: str) -> tuple[str, str] | None:
        """Resolve a member token to (swarm_id, member_name)."""
        if not token:
            return None
        for entry in self.tokens.values():
            if tokens_equal(str(entry.get("token") or ""), token):
                return str(entry.get("swarm_id")), str(entry.get("member"))
        return None

    def revoke_swarm_tokens(self, swarm_id: str) -> None:
        for key in [k for k in self.tokens if k.startswith(f"{swarm_id}:")]:
            self.tokens.pop(key, None)
        self.save()

    # -- board --

    def post(
        self,
        swarm: dict[str, Any],
        author: str,
        text: str,
        kind: str = "post",
    ) -> dict[str, Any]:
        entry = {
            "id": new_id("post"),
            "author": _clip(author, 60),
            "at": _utc_now(),
            "kind": kind,
            "text": _clip(text),
        }
        board = swarm.setdefault("board", [])
        board.append(entry)
        if len(board) > MAX_BOARD_POSTS:
            del board[: len(board) - MAX_BOARD_POSTS]
        self.touch(swarm)
        self.save()
        return entry

    def board(self, swarm: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
        posts = list(swarm.get("board", []))
        limit = max(1, int(limit or 50))
        return posts[-limit:]

    # -- direct messages --

    def send_dm(
        self,
        swarm: dict[str, Any],
        sender: str,
        recipient: str,
        text: str,
        held: bool = False,
        trusted: bool = False,
    ) -> dict[str, Any]:
        """Record a direct message.

        `held` marks a message that is waiting on the user's approval: it is
        stored, but it is not readable by the recipient and never reaches a
        model until it is approved.
        """
        message = {
            "id": new_id("dm"),
            "from": _clip(sender, 60),
            "to": _clip(recipient, 60),
            "at": _utc_now(),
            "text": _clip(text),
            "read": False,
            "held": bool(held),
        }
        if trusted:
            message["trusted"] = True
        messages = swarm.setdefault("dms", [])
        messages.append(message)
        if len(messages) > MAX_MESSAGES:
            del messages[: len(messages) - MAX_MESSAGES]
        self.touch(swarm)
        self.save()
        return message

    def release_held(self, message: dict[str, Any]) -> None:
        """Make a held message readable (the user approved it)."""
        message["held"] = False
        self.save()

    def inbox(
        self,
        swarm: dict[str, Any],
        recipient: str,
        limit: int = 50,
        mark_read: bool = False,
        unread_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Messages for one recipient, oldest unread first.

        Held messages are never returned: they are waiting on the user's
        approval and must not reach the recipient (or a model) before then.
        """
        rows = [
            m
            for m in swarm.get("dms", [])
            if m.get("to") == recipient
            and not m.get("held")
            and not (unread_only and m.get("read"))
        ]
        limit = max(1, int(limit or 50))
        # Unread messages come first, so a limited page never strands them.
        rows.sort(key=lambda m: (bool(m.get("read")), str(m.get("at") or "")))
        page = rows[:limit]
        if mark_read:
            for message in page:
                message["read"] = True
            self.save()
        return page

    def unread_count(self, swarm: dict[str, Any], recipient: str) -> int:
        return len(
            [
                m
                for m in swarm.get("dms", [])
                if m.get("to") == recipient and not m.get("read") and not m.get("held")
            ]
        )

    def pending_for(self, swarm: dict[str, Any], recipient: str) -> list[dict[str, Any]]:
        """Unread, unheld messages for a member that could not be woken yet."""
        return [
            m
            for m in swarm.get("dms", [])
            if m.get("to") == recipient and not m.get("read") and not m.get("held")
        ]

    # -- budget --

    def consume_turn(self, swarm: dict[str, Any]) -> bool:
        """Charge one wake-up against the swarm's budget. False when exhausted.

        The cap is checked before the counter moves, so an exhausted swarm
        never records a turn it did not get.
        """
        budget = int(swarm.get("turn_budget", DEFAULT_TURN_BUDGET))
        if int(swarm.get("turns_used", 0)) >= budget:
            return False
        swarm["turns_used"] = int(swarm.get("turns_used", 0)) + 1
        self.touch(swarm)
        self.save()
        return True

    def budget_left(self, swarm: dict[str, Any]) -> int:
        return max(
            0,
            int(swarm.get("turn_budget", DEFAULT_TURN_BUDGET))
            - int(swarm.get("turns_used", 0)),
        )

    # -- idle --

    def idle_seconds(self, swarm: dict[str, Any]) -> float:
        stamp = str(swarm.get("last_activity") or swarm.get("created_at") or "")
        try:
            then = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return 0.0
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - then).total_seconds()

    def idle_swarms(self, timeout: int) -> list[dict[str, Any]]:
        limit = int(timeout or 0)
        if limit <= 0:
            return []
        return [
            s
            for s in self.swarms.get("swarms", {}).values()
            if not s.get("closed") and self.idle_seconds(s) > limit
        ]
