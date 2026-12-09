"""CLI adapters and session discovery for Claude Code, Codex, OpenCode, and mock."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SUPPORTED_PROVIDERS = ("claude", "codex", "opencode", "mock")

# One vocabulary across the CLIs. A mode a provider cannot express per run is
# absent here, and asking for it is an error rather than a silent downgrade.
MODES: dict[str, tuple[str, ...]] = {
    "claude": ("default", "plan", "manual", "edits", "auto"),
    "codex": ("default", "plan", "manual", "edits", "auto"),
    "opencode": ("default", "plan", "auto"),
    "mock": ("default", "plan", "manual", "edits", "auto"),
}

# What a new session gets when the caller names no mode.
DEFAULT_MODE: dict[str, str] = {
    "claude": "edits",
    "codex": "auto",
    "opencode": "auto",
    "mock": "default",
}

_MODE_FLAGS: dict[str, dict[str, list[str]]] = {
    "claude": {
        "default": [],
        "plan": ["--permission-mode", "plan"],
        "manual": ["--permission-mode", "default"],
        "edits": ["--permission-mode", "acceptEdits"],
        "auto": ["--permission-mode", "auto"],
    },
    "codex": {
        "default": [],
        "plan": ["-s", "read-only"],
        "manual": ["-s", "workspace-write", "-c", 'approval_policy="on-request"'],
        "edits": ["-s", "workspace-write", "-c", 'approval_policy="never"'],
        "auto": ["--approve-for-me"],
    },
    "opencode": {
        "default": [],
        "plan": ["--agent", "plan"],
        "auto": ["--agent", "build", "--auto"],
    },
    "mock": {},
}


def available_modes(provider: str) -> tuple[str, ...]:
    """Modes `provider` can be put in for a turn."""
    return MODES.get(provider, ("default",))


def mode_flags(provider: str, mode: str) -> list[str]:
    """CLI flags that put `provider` in `mode` for one turn.

    Raises ValueError, naming the modes the provider does have, when it cannot
    express the mode.
    """
    modes = available_modes(provider)
    if mode not in modes:
        raise ValueError(
            f"{provider} has no '{mode}' mode. Available: {', '.join(modes)}."
        )
    return list(_MODE_FLAGS.get(provider, {}).get(mode, []))


@dataclass(frozen=True)
class CommandSpec:
    """Resolved executable argv + optional stdin input for a CLI turn."""

    argv: list[str]
    stdin_text: str | None = None


def _npm_bin_dir() -> Path | None:
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidate = Path(appdata) / "npm"
        if candidate.is_dir():
            return candidate
    home_npm = Path.home() / "AppData" / "Roaming" / "npm"
    return home_npm if home_npm.is_dir() else None


def resolve_cli_prefix(provider: str) -> list[str]:
    """Return the native executable prefix for a provider, avoiding .ps1 issues."""
    if provider == "mock":
        return [sys.executable]

    npm_dir = _npm_bin_dir()
    if provider == "claude":
        if npm_dir:
            native = npm_dir / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
            if native.is_file():
                return [str(native)]
    elif provider == "opencode":
        if npm_dir:
            native = npm_dir / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
            if native.is_file():
                return [str(native)]
    elif provider == "codex":
        if npm_dir:
            codex_js = npm_dir / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            if codex_js.is_file():
                node_exe = npm_dir / "node.exe"
                if not node_exe.is_file():
                    found_node = shutil.which("node")
                    if found_node:
                        node_exe = Path(found_node)
                if node_exe.is_file():
                    return [str(node_exe), str(codex_js)]

    if os.name == "nt":
        cmd = shutil.which(f"{provider}.cmd") or shutil.which(provider)
        if not cmd and npm_dir:
            candidate = npm_dir / f"{provider}.cmd"
            if candidate.is_file():
                cmd = str(candidate)
        if not cmd:
            raise FileNotFoundError(f"CLI executable for '{provider}' not found on PATH.")
        if cmd.lower().endswith((".cmd", ".bat")):
            return ["cmd.exe", "/d", "/s", "/c", cmd]
        return [cmd]

    found = shutil.which(provider)
    if not found:
        raise FileNotFoundError(f"CLI executable for '{provider}' not found on PATH.")
    return [found]


def headless_spawn_kwargs() -> dict[str, Any]:
    """Windows: never allocate a visible console for a spawned CLI.

    The daemon runs without a console, so a child console app (claude.exe,
    node.exe, opencode.exe) would otherwise get a fresh, visible console window
    — the "Claude Code" window that appears when Antigravity runs a session.
    """
    if os.name != "nt":
        return {}
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": creationflags, "startupinfo": startupinfo}


def build_command(
    provider: str,
    prompt: str,
    cwd: str,
    model: str | None = None,
    effort: str | None = None,
    external_session_id: str | None = None,
    mode: str = "default",
) -> CommandSpec:
    """Build the headless subprocess command for a provider turn in `mode`."""
    prefix = resolve_cli_prefix(provider)
    flags = mode_flags(provider, mode)

    if provider == "claude":
        args = [
            *prefix,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            *flags,
        ]
        if model:
            args.extend(["--model", model])
        if effort:
            args.extend(["--effort", effort])
        if external_session_id:
            args.extend(["--resume", external_session_id])
        return CommandSpec(argv=args)

    if provider == "codex":
        # Exec-level options (-s, --approve-for-me, -c) must precede the
        # `resume` subcommand, and -s never goes with --approve-for-me.
        if external_session_id:
            args = [
                *prefix,
                "exec",
                *flags,
                "resume",
                external_session_id,
                "--json",
                "--skip-git-repo-check",
            ]
            if model:
                args.extend(["-m", model])
            args.append(prompt)
            return CommandSpec(argv=args)
        args = [
            *prefix,
            "exec",
            *flags,
            "--json",
            "-C",
            cwd,
            "--skip-git-repo-check",
        ]
        if model:
            args.extend(["-m", model])
        args.append(prompt)
        return CommandSpec(argv=args)

    if provider == "opencode":
        args = [
            *prefix,
            "run",
            "--format",
            "json",
            *flags,
        ]
        if model:
            args.extend(["--model", model])
        if external_session_id:
            args.extend(["--session", external_session_id])
        args.append(prompt)
        return CommandSpec(argv=args)

    if provider == "mock":
        script = (
            "import json, os, sys, time; "
            "payload = json.loads(sys.argv[1]); "
            "sid = payload.get('sid') or f'mock-{os.getpid()}'; "
            "delay = float(payload.get('delay', 0.05)); "
            "time.sleep(delay); "
            "print(json.dumps({'type':'system','session_id':sid,'model':payload.get('model')}), flush=True); "
            "print(json.dumps({'type':'assistant','session_id':sid,'text':f'mock[{payload.get(\"model\") or \"default\"}]: {payload[\"prompt\"]}'}), flush=True)"
        )
        payload = json.dumps(
            {
                "prompt": prompt,
                "model": model,
                "effort": effort,
                "sid": external_session_id,
            }
        )
        return CommandSpec(argv=[*prefix, "-c", script, payload])

    raise ValueError(f"Unsupported provider: {provider}")


def parse_stream_line(provider: str, raw_line: str) -> dict[str, Any]:
    """Parse one stdout line from a headless CLI into a normalized event dict."""
    line = raw_line.strip()
    if not line:
        return {"kind": "empty", "text": "", "raw": raw_line}
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return {"kind": "text", "text": line, "raw": line}

    if not isinstance(obj, dict):
        return {"kind": "json", "text": line, "data": obj}

    session_id = (
        obj.get("session_id")
        or obj.get("sessionId")
        or obj.get("sessionID")
        or obj.get("thread_id")
    )
    if not session_id and isinstance(obj.get("payload"), dict):
        session_id = obj["payload"].get("session_id") or obj["payload"].get("id")

    text = _extract_text(obj)
    event_type = str(obj.get("type") or obj.get("event") or "json")
    return {
        "kind": event_type,
        "session_id": session_id,
        "text": text,
        "data": obj,
    }


def _extract_text(obj: dict[str, Any]) -> str:
    """Best-effort extraction of human-readable assistant text from JSON events."""
    for key in ("result", "text", "message_text"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    msg = obj.get("message")
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, dict):
                    if isinstance(block.get("text"), str):
                        parts.append(block["text"])
                    elif block.get("type") == "tool_use":
                        parts.append(f"[tool:{block.get('name', 'unknown')}]")
            if parts:
                return "\n".join(parts).strip()

    item = obj.get("item")
    if isinstance(item, dict):
        if isinstance(item.get("text"), str) and item["text"].strip():
            return item["text"].strip()
        if isinstance(item.get("command"), str):
            return f"[cmd] {item['command']}"

    part = obj.get("part")
    if isinstance(part, dict):
        if isinstance(part.get("text"), str) and part["text"].strip():
            return part["text"].strip()

    return ""


def _read_jsonl_summary(path: Path, max_head_lines: int = 8, tail_bytes: int = 16384) -> dict[str, Any]:
    """Read session metadata and preview from head and tail of a JSONL file."""
    session_id = path.stem
    cwd: str | None = None
    preview = ""

    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx >= max_head_lines:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    session_id = (
                        obj.get("sessionId")
                        or obj.get("session_id")
                        or (obj.get("payload") or {}).get("session_id")
                        or (obj.get("payload") or {}).get("id")
                        or session_id
                    )
                    cwd = (
                        obj.get("cwd")
                        or (obj.get("payload") or {}).get("cwd")
                        or cwd
                    )

        size = path.stat().st_size
        with path.open("rb") as bfh:
            if size > tail_bytes:
                bfh.seek(size - tail_bytes)
            chunk = bfh.read().decode("utf-8", errors="replace")
        for line in reversed(chunk.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                if not cwd:
                    cwd = obj.get("cwd") or (obj.get("payload") or {}).get("cwd")
                txt = _extract_text(obj)
                if not txt and isinstance(obj.get("payload"), dict):
                    txt = _extract_text(obj["payload"])
                if txt:
                    preview = txt[:200]
                    break
    except OSError:
        pass

    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    except OSError:
        mtime = ""
    return {
        "external_session_id": session_id,
        "cwd": cwd,
        "updated_at": mtime,
        "preview": preview,
        "log_path": str(path),
    }


def discover_existing_sessions(
    provider_filter: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Discover existing Claude Code, Codex, and OpenCode sessions on this machine."""
    results: list[dict[str, Any]] = []
    home = Path.home()

    if provider_filter in (None, "", "all", "claude"):
        claude_root = home / ".claude" / "projects"
        if claude_root.is_dir():
            files = sorted(
                claude_root.rglob("*.jsonl"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:limit]
            for fpath in files:
                info = _read_jsonl_summary(fpath)
                info["provider"] = "claude"
                if not info["cwd"]:
                    info["cwd"] = fpath.parent.name
                results.append(info)

    if provider_filter in (None, "", "all", "codex"):
        codex_root = home / ".codex" / "sessions"
        if codex_root.is_dir():
            files = sorted(
                codex_root.rglob("*.jsonl"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:limit]
            for fpath in files:
                info = _read_jsonl_summary(fpath)
                info["provider"] = "codex"
                results.append(info)

    if provider_filter in (None, "", "all", "opencode"):
        results.extend(_discover_opencode_sessions(limit=limit))

    results.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return results[:limit]


def _discover_opencode_sessions(limit: int = 30) -> list[dict[str, Any]]:
    """Query `opencode session list` cleanly with a short timeout."""
    try:
        prefix = resolve_cli_prefix("opencode")
    except FileNotFoundError:
        return []

    try:
        proc = subprocess.run(
            [*prefix, "session", "list", "--format", "json", "-n", str(limit)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            **headless_spawn_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []

    stdout = (proc.stdout or "").strip()
    if proc.returncode != 0 or not stdout:
        # Fallback: try plain `opencode session list` if --format json isn't supported.
        try:
            proc2 = subprocess.run(
                [*prefix, "session", "list"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
                **headless_spawn_kwargs(),
            )
            stdout2 = (proc2.stdout or "").strip()
            if proc2.returncode != 0 or not stdout2:
                return []
            items: list[dict[str, Any]] = []
            for line in stdout2.splitlines():
                line = line.strip()
                if not line or line.startswith(("-", "ID", "Session")):
                    continue
                parts = line.split()
                if parts:
                    items.append(
                        {
                            "provider": "opencode",
                            "external_session_id": parts[0],
                            "cwd": None,
                            "updated_at": "",
                            "preview": line[:200],
                            "log_path": None,
                        }
                    )
            return items[:limit]
        except (OSError, subprocess.TimeoutExpired):
            return []

    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError:
        return []

    if isinstance(parsed, dict) and isinstance(parsed.get("sessions"), list):
        parsed = parsed["sessions"]
    if not isinstance(parsed, list):
        return []

    items = []
    for row in parsed[:limit]:
        if not isinstance(row, dict):
            continue
        items.append(
            {
                "provider": "opencode",
                "external_session_id": row.get("id") or row.get("sessionID") or "",
                "cwd": row.get("directory") or row.get("cwd"),
                "updated_at": str(row.get("updated") or row.get("time", {}).get("updated", "") or ""),
                "preview": str(row.get("title") or "")[:200],
                "log_path": None,
            }
        )
    return items


def read_external_log_tail(log_path: str, tail: int = 40) -> list[dict[str, Any]]:
    """Read and parse the last `tail` JSONL records of an external session file."""
    path = Path(log_path)
    if not path.is_file():
        raise FileNotFoundError(f"External log file not found: {log_path}")
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    events: list[dict[str, Any]] = []
    for raw in lines[-tail:]:
        parsed = parse_stream_line("external", raw)
        if parsed["kind"] != "empty":
            # Drop the raw payload blob; keep only the readable fields.
            events.append(
                {
                    "kind": parsed["kind"],
                    "text": parsed.get("text", ""),
                    "session_id": parsed.get("session_id"),
                    "ts": parsed.get("ts"),
                }
            )
    return events
