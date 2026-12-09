"""MCP stdio server for agent-babysitter: a proxy to the session daemon.

The daemon owns the sessions. This process answers the MCP handshake and
forwards every tool call to it over loopback, so Claude Code, Antigravity and
the panel all act on the same sessions.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import providers  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_VERSION = "0.2.0"
MODE_ENUM = ["default", "plan", "manual", "edits", "auto"]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "babysitter_spawn",
        "description": (
            "Spawn one or a batch of headless Claude Code, Codex, or OpenCode sessions. "
            "Large batches queue cleanly behind max_concurrent; risky prompts pause for approval."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "List of tasks to spawn. Each needs provider and prompt.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "provider": {"type": "string", "enum": list(providers.SUPPORTED_PROVIDERS)},
                            "prompt": {"type": "string"},
                            "cwd": {"type": "string"},
                            "model": {"type": "string"},
                            "effort": {"type": "string"},
                            "name": {"type": "string"},
                            "mode": {
                                "type": "string",
                                "enum": MODE_ENUM,
                                "description": "Permission mode for this session's turns.",
                            },
                        },
                        "required": ["provider", "prompt"],
                    },
                },
                "provider": {"type": "string", "enum": list(providers.SUPPORTED_PROVIDERS)},
                "prompt": {"type": "string"},
                "cwd": {"type": "string"},
                "model": {"type": "string"},
                "effort": {"type": "string"},
                "name": {"type": "string"},
                "mode": {
                    "type": "string",
                    "enum": MODE_ENUM,
                    "description": "Permission mode for this session's turns.",
                },
            },
        },
    },
    {
        "name": "babysitter_send",
        "description": "Send a follow-up prompt / answer to a managed or discovered external session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "provider": {"type": "string", "enum": list(providers.SUPPORTED_PROVIDERS)},
                "external_session_id": {"type": "string"},
                "cwd": {"type": "string"},
                "prompt": {"type": "string"},
                "model": {"type": "string"},
                "effort": {"type": "string"},
                "mode": {
                    "type": "string",
                    "enum": MODE_ENUM,
                    "description": "Permission mode to run this turn in.",
                },
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "babysitter_switch_model",
        "description": "Switch model/effort for a session and optionally run a continuation turn.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "model": {"type": "string"},
                "effort": {"type": "string"},
                "prompt": {"type": "string"},
            },
            "required": ["session_id", "model"],
        },
    },
    {
        "name": "babysitter_set_mode",
        "description": (
            "Put a session in a permission mode (plan, manual, edits, auto) for its next turn. "
            "Modes a provider does not have are refused."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "mode": {"type": "string", "enum": MODE_ENUM},
                "prompt": {
                    "type": "string",
                    "description": "Optional continuation prompt, run in the new mode.",
                },
            },
            "required": ["session_id", "mode"],
        },
    },
    {
        "name": "babysitter_status",
        "description": (
            "Get status, counts, and metadata for one or all managed sessions. "
            "Prefer babysitter_wait over repeated polls when you are waiting for work to finish."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "provider": {"type": "string", "enum": list(providers.SUPPORTED_PROVIDERS)},
                "status": {
                    "type": "string",
                    "enum": ["queued", "running", "waiting_approval", "completed", "failed", "stopped"],
                },
                "limit": {"type": "integer", "default": 100},
            },
        },
    },
    {
        "name": "babysitter_wait",
        "description": (
            "Block until watched sessions finish, need an approval decision, or the timeout elapses. "
            "Use this instead of polling babysitter_status in a loop."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Sessions to watch. Defaults to every active session.",
                },
                "timeout_seconds": {"type": "number", "default": 300},
                "until": {
                    "type": "string",
                    "enum": ["all_done", "any_done", "any_approval"],
                    "default": "all_done",
                },
                "stop_on_approval": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "babysitter_logs",
        "description": "Read the last N parsed events from a managed session or an external JSONL log file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "external_log_path": {"type": "string"},
                "tail": {"type": "integer", "default": 40},
            },
        },
    },
    {
        "name": "babysitter_discover",
        "description": "Discover existing Claude Code, Codex, and OpenCode sessions on disk.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": ["all", "claude", "codex", "opencode"]},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
    {
        "name": "babysitter_stop",
        "description": "Stop one session or all active/queued sessions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "all": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "babysitter_approvals",
        "description": "List pending or all risky approval requests.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending", "approved", "denied", "all"], "default": "pending"},
            },
        },
    },
    {
        "name": "babysitter_decide",
        "description": "Approve or deny a pending approval; approved sessions resume automatically.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "approval_id": {"type": "string"},
                "decision": {"type": "string", "enum": ["approve", "deny"]},
                "note": {"type": "string"},
            },
            "required": ["approval_id", "decision"],
        },
    },
    {
        "name": "babysitter_config",
        "description": (
            "Get or update max_concurrent, default models, default modes, and custom policy rules."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_concurrent": {"type": "integer"},
                "default_models": {"type": "object"},
                "default_modes": {
                    "type": "object",
                    "description": "Default permission mode per provider.",
                },
                "extra_allow_patterns": {"type": "array", "items": {"type": "string"}},
                "extra_deny_patterns": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
]


def _write_message(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _state_dir() -> Path:
    override = os.environ.get("BABYSITTER_STATE_DIR")
    if override:
        return Path(override)
    return SERVER_DIR.parent / "state"


class DaemonClient:
    """Talks to the session daemon, starting it when it is not up."""

    def __init__(self) -> None:
        self.info_path = _state_dir() / "daemon.json"
        self.opened = False

    def _info(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.info_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _post(self, path: str, body: dict[str, Any], timeout: float = 300.0) -> dict[str, Any]:
        info = self._info()
        if not info:
            raise RuntimeError("the babysitter daemon is not running")
        req = urllib.request.Request(
            f"http://127.0.0.1:{info['port']}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {info['token']}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def ensure(self) -> None:
        """Make sure a daemon is up, and that this client is registered with it."""
        started = False
        for _ in range(40):
            info = self._info()
            if info:
                try:
                    if not self.opened:
                        self._post("/client/open", {})
                        self.opened = True
                    return
                except (urllib.error.URLError, OSError, KeyError, ValueError):
                    self.opened = False
            # Start at most one daemon per ensure() call: a second process may
            # be booting, and spawning on every retry used to leave a swarm of
            # daemons racing over daemon.json.
            if not started:
                self._start()
                started = True
            time.sleep(0.25)
        raise RuntimeError("the babysitter daemon did not come up")

    def _start(self) -> None:
        state = _state_dir()
        state.mkdir(parents=True, exist_ok=True)
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        subprocess.Popen(
            [sys.executable, str(SERVER_DIR / "daemon.py"), "--state-dir", str(state)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )

    def call_tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.ensure()
        result = self._post("/rpc", {"tool": tool, "args": args})
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error") or "the daemon call failed"))
        return result.get("data") or {}

    def close(self) -> None:
        if not self.opened:
            return
        try:
            self._post("/client/close", {})
        except Exception:
            pass
        self.opened = False


def _render(data: Any) -> str:
    """Render a tool payload with its one-line summary first."""
    if isinstance(data, dict) and "summary" in data:
        ordered = {"summary": data.pop("summary")}
        ordered.update(data)
        data = ordered
    return json.dumps(data, indent=2, ensure_ascii=False)


def _error_text(exc: Exception) -> str:
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    return str(exc)


def main() -> None:
    client = DaemonClient()

    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    try:
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                print(f"[agent-babysitter] invalid json: {exc}", file=sys.stderr, flush=True)
                continue

            req_id = msg.get("id")
            method = msg.get("method")
            params = msg.get("params") or {}

            if method == "notifications/initialized" or req_id is None:
                continue

            if method == "initialize":
                _write_message(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": PROTOCOL_VERSION,
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "agent-babysitter", "version": SERVER_VERSION},
                        },
                    }
                )
                continue

            if method == "ping":
                _write_message({"jsonrpc": "2.0", "id": req_id, "result": {}})
                continue

            if method == "tools/list":
                _write_message({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
                continue

            if method == "tools/call":
                tool_name = str(params.get("name", ""))
                tool_args = params.get("arguments") or {}
                try:
                    data = client.call_tool(tool_name, tool_args)
                    _write_message(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "content": [{"type": "text", "text": _render(data)}],
                                "isError": False,
                            },
                        }
                    )
                except Exception as exc:
                    _write_message(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "content": [{"type": "text", "text": f"Error: {_error_text(exc)}"}],
                                "isError": True,
                            },
                        }
                    )
                continue

            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            )
    finally:
        client.close()


if __name__ == "__main__":
    main()
