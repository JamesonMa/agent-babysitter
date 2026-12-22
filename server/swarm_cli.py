"""The worker-facing CLI for an agent-babysitter swarm.

A swarm member talks to the daemon through this script:

    python swarm_cli.py board-post "found the bug in auth.py:42"
    python swarm_cli.py board-read
    python swarm_cli.py dm reviewer "patch ready, please review"
    python swarm_cli.py inbox
    python swarm_cli.py members

The daemon owns every write. This script only carries a request and prints the
answer, so a worker can never corrupt the swarm state directly.

It authenticates with the member's own swarm token, which the daemon injects
into the worker's environment as BABYSITTER_SWARM_TOKEN. That token is scoped
to one member of one swarm: it cannot read or change another swarm, and it
cannot reach the director's tools.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

TIMEOUT = 20.0

USAGE = """agent-babysitter swarm CLI

Usage:
  swarm_cli.py board-post <message>      Post a note to the swarm board
  swarm_cli.py board-read [limit]        Read recent board posts
  swarm_cli.py dm <member> <message>     Message a member (wakes them)
  swarm_cli.py inbox [limit]             Read your unread messages
  swarm_cli.py members                   List the swarm members

The daemon address and your token come from the environment. If this script
cannot find them, you are not running as a swarm member.
"""


def _fail(message: str, code: int = 1) -> "int":
    print(message, file=sys.stderr)
    return code


def _state_dir() -> Path:
    raw = os.environ.get("BABYSITTER_STATE_DIR")
    if raw:
        return Path(raw)
    home = Path.home() / ".agent-babysitter" / "state"
    return home


def _daemon_endpoint() -> str:
    """Resolve the daemon's loopback URL from the state dir.

    Resolved at call time, not baked in: the daemon picks a new port when it
    restarts, and a live swarm member must survive that.
    """
    token = os.environ.get("BABYSITTER_SWARM_TOKEN")
    if not token:
        raise RuntimeError(
            "BABYSITTER_SWARM_TOKEN is not set. You are not running as a swarm member."
        )
    info_path = _state_dir() / "daemon.json"
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
        port = int(info["port"])
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Could not reach the babysitter daemon ({info_path} unreadable: {exc})."
        ) from exc
    return f"http://127.0.0.1:{port}/swarm/call", token


def _call(action: str, args: dict) -> dict:
    url, token = _daemon_endpoint()
    payload = json.dumps({"action": action, "args": args}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", "")
        except Exception:
            pass
        raise RuntimeError(detail or f"the daemon answered with HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            "The babysitter daemon is not reachable. It may have stopped."
        ) from exc
    # The daemon wraps every answer in {"ok": ..., "data": ...}.
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("error") or "the swarm call failed"))
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def _render_board(posts: list) -> None:
    if not posts:
        print("The board is empty.")
        return
    for post in posts:
        author = post.get("author") or "?"
        when = str(post.get("at") or "")[:19].replace("T", " ")
        print(f"[{when}] {author}: {post.get('text') or ''}")


def _render_messages(messages: list) -> None:
    if not messages:
        print("No messages.")
        return
    for msg in messages:
        who = msg.get("from") or "?"
        when = str(msg.get("at") or "")[:19].replace("T", " ")
        print(f"[{when}] {who}: {msg.get('text') or ''}")


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        print(USAGE)
        return 0

    action = argv[1]
    rest = argv[2:]
    try:
        if action == "board-post":
            text = " ".join(rest).strip()
            if not text:
                return _fail("board-post needs a message.")
            result = _call("board_post", {"text": text})
            print(result.get("summary") or "Posted.")
            return 0

        if action == "board-read":
            limit = int(rest[0]) if rest and rest[0].isdigit() else 20
            result = _call("board_read", {"limit": limit})
            _render_board(result.get("posts") or [])
            return 0

        if action == "dm":
            text = " ".join(rest[1:]).strip()
            if len(rest) < 2 or not rest[0].strip() or not text:
                return _fail('dm needs a member name and a message: dm <member> "message"')
            result = _call("dm_send", {"to": rest[0], "text": text})
            print(result.get("summary") or "Message sent.")
            return 0

        if action == "inbox":
            limit = int(rest[0]) if rest and rest[0].isdigit() else 20
            result = _call("inbox", {"limit": limit})
            _render_messages(result.get("messages") or [])
            return 0

        if action == "members":
            result = _call("members", {})
            rows = result.get("members") or []
            if not rows:
                print("No members.")
                return 0
            for row in rows:
                you = " (you)" if row.get("is_you") else ""
                role = row.get("role") or "no role given"
                print(
                    f"{row.get('name')}{you} — {row.get('provider')}, {role}, "
                    f"{row.get('status')}"
                )
            return 0
    except RuntimeError as exc:
        return _fail(str(exc))
    except Exception as exc:  # never traceback into a worker's transcript
        return _fail(f"the swarm call failed: {exc}")

    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
