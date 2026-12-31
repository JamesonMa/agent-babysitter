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

import models  # noqa: E402
import paths  # noqa: E402
import providers  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"


def _read_version() -> str:
    try:
        text = (SERVER_DIR.parent / "VERSION").read_text(encoding="utf-8").strip()
        if text:
            return text.splitlines()[0].strip()
    except OSError:
        pass
    return "0.0.0"


SERVER_VERSION = _read_version()
MODE_ENUM = ["default", "plan", "manual", "edits", "auto"]
TIER_ENUM = list(models.TIERS)
PROVIDER_DESC = (
    "Provider name or alias, e.g. claude, codex (alias chatgpt), opencode, kimi, minimax, "
    "gemini, cursor, agy, mock; a custom provider name is also accepted. "
    "Full list: babysitter_providers."
)
SCOPE_DESC = "Director scope: 'mine' (default) or 'all'."

TOOLS: list[dict[str, Any]] = [
    {
        "name": "babysitter_spawn",
        "description": (
            "Fire-and-forget: spawn one or a batch of headless coding-agent sessions across 27 "
            "supported CLIs. Returns IMMEDIATELY with session IDs — report them and return "
            "control; never wait. Omit `model` for cost-aware routing (cheap tier by default); "
            "`tier` is cheap/standard/frontier; frontier stays with the director unless "
            "frontier_delegate is enabled."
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
                            "provider": {"type": "string", "description": PROVIDER_DESC},
                            "prompt": {"type": "string"},
                            "cwd": {"type": "string"},
                            "model": {"type": "string", "description": "Override; bypasses routing."},
                            "effort": {"type": "string"},
                            "name": {"type": "string"},
                            "tier": {"type": "string", "enum": TIER_ENUM, "description": "Routing tier."},
                            "mode": {
                                "type": "string",
                                "enum": MODE_ENUM,
                                "description": "Permission mode.",
                            },
                        },
                        "required": ["provider", "prompt"],
                    },
                },
                "provider": {"type": "string", "description": PROVIDER_DESC},
                "prompt": {"type": "string"},
                "cwd": {"type": "string"},
                "model": {"type": "string", "description": "Override; bypasses routing."},
                "effort": {"type": "string"},
                "name": {"type": "string"},
                "tier": {"type": "string", "enum": TIER_ENUM, "description": "Routing tier."},
                "mode": {
                    "type": "string",
                    "enum": MODE_ENUM,
                    "description": "Permission mode.",
                },
            },
        },
    },
    {
        "name": "babysitter_send",
        "description": (
            "Send a follow-up prompt / answer to a managed or discovered external session. "
            "Returns immediately; the turn runs in the background."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {

                "session_id": {"type": "string"},
                "provider": {"type": "string", "description": PROVIDER_DESC},
                "external_session_id": {"type": "string"},
                "cwd": {"type": "string"},
                "prompt": {"type": "string"},
                "model": {"type": "string"},
                "effort": {"type": "string"},
                "tier": {"type": "string", "enum": TIER_ENUM},
                "mode": {
                    "type": "string",
                    "enum": MODE_ENUM,
                    "description": "Permission mode for this turn.",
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
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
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
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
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
            "Snapshot of sessions, counts, slots, and metadata; scoped to this director "
            "(scope='all' for all). Non-blocking: call once or use babysitter_inbox; "
            "do not loop to wait."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
                "session_id": {"type": "string"},
                "provider": {"type": "string", "description": PROVIDER_DESC},
                "status": {
                    "type": "string",
                    "enum": ["queued", "running", "waiting_approval", "live", "completed", "failed", "stopped"],
                },
                "limit": {"type": "integer", "default": 100},
            },
        },
    },
    {
        "name": "babysitter_inbox",
        "description": (
            "Non-blocking completion inbox: lists sessions that finished, failed, or need an "
            "approval since the last acknowledgement, with a one-line summary each. Scoped to this "
            "director by default (scope='all' for every director). Call with "
            "ack=true to mark them acknowledged. Never blocks and never waits for workers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
                "ack": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "babysitter_wait",
        "description": (
            "Do NOT call this — never wait for workers. The director must not block on "
            "spawned sessions; babysitter is fire-and-forget, so check babysitter_inbox instead. "
            "Only use this if the user explicitly demands waiting on specific sessions (then it "
            "blocks until they finish, need approval, or time out)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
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
        "description": "Read the last N parsed events (each text clipped to 500 chars) from a managed session or external JSONL log.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
                "session_id": {"type": "string"},
                "external_log_path": {"type": "string"},
                "tail": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "babysitter_discover",
        "description": (
            "Discover existing sessions on disk across every supported agent "
            "(provider='all' or one provider)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string", "description": "Provider name, or 'all'."},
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
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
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
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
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
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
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
            "Get or update max_concurrent, default models/modes, model_policy, webhook, "
            "custom providers, policy patterns, and turn/swarm limits."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_concurrent": {"type": "integer"},
                "permission_mode": {"type": "string"},
                "default_models": {"type": "object"},
                "default_modes": {
                    "type": "object",
                    "description": "Default mode per provider.",
                },
                "model_policy": {
                    "type": "object",
                    "description": "Routing overrides: auto_route, default_tier, frontier_delegate, frontier_model, deepseek_model, minimax_model, catalog.",
                },
                "notify_webhook_url": {"type": "string"},
                "custom_providers": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Custom CLI adapters: name, binaries/command, modes, flags, install_hint.",
                },
                "update_repo": {"type": "string", "description": "GitHub owner/repo for auto-updates."},
                "update_channel": {"type": "string", "enum": ["stable", "beta"]},
                "update_auto_check": {"type": "boolean", "description": "Check GitHub on daemon start."},
                "update_check_interval": {"type": "integer", "description": "Seconds between update checks (default 86400)."},
                "max_turns": {"type": "integer", "description": "Per-session turn cap (0 = unlimited)."},
                "swarm_turn_budget": {"type": "integer", "description": "Swarm wake-up budget (default 40)."},
                "swarm_idle_timeout": {"type": "integer", "description": "Quiet seconds before a swarm closes (default 1800)."},
                "session_token_cap": {"type": "integer", "description": "Per-session token cap (0=unlimited)."},
                "daily_token_cap": {"type": "integer", "description": "Daily token cap across sessions (0=unlimited)."},
                "session_cost_cap": {"type": "number", "description": "Per-session USD cost cap when reported (0=unlimited)."},
                "daily_cost_cap": {"type": "number", "description": "Daily USD cost cap when reported (0=unlimited)."},
                "director_defaults": {
                    "type": "object",
                    "description": "Per-director defaults: tier, cwd, default_mode, max_concurrent; null clears.",
                },
                "extra_allow_patterns": {"type": "array", "items": {"type": "string"}},
                "extra_deny_patterns": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "babysitter_providers",
        "description": (
            "List supported agents: installed status, detected backend/effective model, and "
            "model tiers. Default is a slim all-provider summary; pass `provider` for full "
            "details (modes, flags, known models, install hint). `probe=true` runs `--version` "
            "and Codex's model catalog."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "provider": {"type": "string"},
                "probe": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "babysitter_model",
        "description": (
            "Explain model detection and routing. action='detect' (backend/model per agent), "
            "'resolve' (model for provider+tier), or 'policy' (active policy). "
            "DeepSeek -> deepseek-flash; MiniMax -> MiniMax-M3.1-Flash."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["resolve", "detect", "policy"], "default": "resolve"},
                "provider": {"type": "string"},
                "tier": {"type": "string", "enum": TIER_ENUM},
                "model": {"type": "string", "description": "Explicit model override to explain."},
            },
        },
    },
    {
        "name": "babysitter_swarm",
        "description": (
            "Swarm mode: named workers share a board and DM each other. Actions: create "
            "(members: name/provider/prompt/role; returns swarm and session ids immediately), "
            "list, status, board, inbox, dm (wakes recipient), post (passive), stop. "
            "Check the board later instead of waiting."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["mine", "all"], "description": SCOPE_DESC},
                "action": {
                    "type": "string",
                    "enum": ["create", "list", "status", "board", "inbox", "dm", "post", "stop"],
                    "default": "list",
                },
                "swarm_id": {"type": "string", "description": "Swarm id (all actions except create/list)."},
                "name": {"type": "string", "description": "Swarm name."},
                "members": {
                    "type": "array",
                    "description": "Members for create: name, provider, prompt, optional role/cwd/model/effort/tier/mode.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Short handle (e.g. reviewer)."},
                            "provider": {"type": "string", "description": PROVIDER_DESC},
                            "prompt": {"type": "string", "description": "Task for this member."},
                            "role": {"type": "string", "description": "Role shown to peers."},
                            "cwd": {"type": "string"},
                            "model": {"type": "string"},
                            "effort": {"type": "string"},
                            "tier": {"type": "string", "enum": TIER_ENUM},
                            "mode": {"type": "string", "enum": MODE_ENUM},
                        },
                        "required": ["name", "provider", "prompt"],
                    },
                },
                "to": {"type": "string", "description": "Member to message."},
                "text": {"type": "string", "description": "Message text."},
                "limit": {"type": "integer", "default": 10, "description": "Max posts/messages (text clipped to 1000 chars)."},
                "ack": {"type": "boolean", "default": False, "description": "Mark director messages read."},
                "turn_budget": {"type": "integer", "description": "Total wake-ups for the swarm."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "babysitter_update",
        "description": (
            "GitHub auto-updater: check compares VERSION with releases; apply verifies sha256, "
            "swaps files preserving state/, and restarts the daemon; status reports version "
            "and last check."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["check", "apply", "status"], "default": "check"},
                "channel": {"type": "string", "enum": ["stable", "beta"]},
                "force": {"type": "boolean", "default": False},
                "version": {"type": "string"},

            },
        },
    },
]


# Antigravity directors usually only need the core delegate/check loop; the
# full toolset stays the default for other clients and for admin/swarm work.
CORE_TOOL_NAMES = (
    "babysitter_spawn",
    "babysitter_send",
    "babysitter_status",
    "babysitter_inbox",
    "babysitter_logs",
    "babysitter_stop",
    "babysitter_approvals",
    "babysitter_decide",
)


def active_tools() -> list[dict[str, Any]]:
    """Tools exposed to the client for the configured toolset profile."""
    toolset = (os.environ.get("BABYSITTER_TOOLSET") or "full").strip().lower()
    if toolset in ("core", "minimal", "lite"):
        core = set(CORE_TOOL_NAMES)
        return [tool for tool in TOOLS if tool.get("name") in core]
    return TOOLS


def _write_message(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _state_dir() -> Path:
    return paths.default_state_dir()


class DaemonClient:
    """Talks to the session daemon, starting it when it is not up."""

    def __init__(self) -> None:
        self.info_path = _state_dir() / "daemon.json"
        self.opened = False
        self._opened_key: tuple[int, str, int] | None = None
        self.director = (os.environ.get("BABYSITTER_DIRECTOR") or "").strip().lower() or None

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
                    key = (int(info.get("port", 0)), str(info.get("token", "")), int(info.get("pid", 0)))
                    if not self.opened or self._opened_key != key:
                        self._post("/client/open", {})
                        self.opened = True
                        self._opened_key = key
                    return
                except (urllib.error.URLError, OSError, KeyError, ValueError):
                    # The daemon is gone. Forget the cached handle so the next
                    # attempt really reconnects instead of trusting a stale file.
                    self.opened = False
                    self._opened_key = None
            # Start at most one daemon per ensure() call: a second process may
            # be booting, and spawning on every retry used to leave a swarm of
            # daemons racing over daemon.json.
            if not started:
                self._start()
                started = True
            time.sleep(0.25)
        raise RuntimeError(
            "the babysitter daemon did not come up. If it was killed, its "
            "state/daemon.json may be stale; delete it and retry."
        )

    def _start(self) -> None:
        state = _state_dir()
        state.mkdir(parents=True, exist_ok=True)
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(
            [sys.executable, str(SERVER_DIR / "daemon.py"), "--state-dir", str(state)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kwargs,
        )

    def call_tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.ensure()
        timeout = 300.0
        if tool == "babysitter_wait":
            try:
                timeout = max(300.0, float(args.get("timeout_seconds", 300)) + 30.0)
            except (TypeError, ValueError):
                timeout = 330.0
        elif tool == "babysitter_update" and str(args.get("action") or "") == "apply":
            timeout = 330.0
        elif tool == "babysitter_providers" and bool(args.get("probe", False)):
            timeout = 150.0
        try:
            result = self._rpc(tool, args, timeout)
        except (urllib.error.URLError, OSError) as exc:
            # The daemon disappeared between ensure() and the call. The usual
            # cause is a daemon that was killed without cleaning up, leaving a
            # stale daemon.json that ensure() took at face value. Drop the
            # cached handle, start a fresh daemon, and try once more.
            self.opened = False
            self._opened_key = None
            try:
                self.ensure()
                result = self._rpc(tool, args, timeout)
            except Exception:
                raise RuntimeError(
                    f"the babysitter daemon is not reachable ({exc}). "
                    "It was restarted; please retry the call."
                ) from exc
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error") or "the daemon call failed"))
        return result.get("data") or {}

    def _rpc(self, tool: str, args: dict[str, Any], timeout: float) -> dict[str, Any]:
        return self._post(
            "/rpc",
            {"tool": tool, "args": args, "director": self.director},
            timeout=timeout,
        )

    def close(self) -> None:
        if not self.opened:
            return
        try:
            self._post("/client/close", {})
        except Exception:
            pass
        self.opened = False


def _render(data: Any) -> str:
    """Render a tool payload compactly with its one-line summary first."""
    if isinstance(data, dict) and "summary" in data:
        data = {
            "summary": data["summary"],
            **{k: v for k, v in data.items() if k != "summary"},
        }
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _error_text(exc: Exception) -> str:
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    text = str(exc)
    return text if text.strip() else type(exc).__name__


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
                _write_message({"jsonrpc": "2.0", "id": req_id, "result": {"tools": active_tools()}})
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
