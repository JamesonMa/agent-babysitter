#!/usr/bin/env python3
"""Install Agent Babysitter into every supported coding agent (director side).

Detects which agent CLIs/configs are present and writes the right MCP + skill
configuration for each. Idempotent; preserves unrelated settings.

Usage:
  python scripts/install_agents.py                 # auto-detect installed agents
  python scripts/install_agents.py --agent claude --agent codex
  python scripts/install_agents.py --all
  python scripts/install_agents.py --claude        # legacy: antigravity + claude
  python scripts/install_agents.py --doctor        # verify what is installed
  python scripts/install_agents.py --dry-run --all # show planned writes
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
EXCLUDES = {".git", "state", "__pycache__", "node_modules", ".pytest_cache", ".claude"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo"}

MASTER_DIR_NAME = ".agent-babysitter"
SKILL_MAX = 40


def _rel_home(home: Path, rel: str) -> Path:
    return home / rel


def _agent(
    name: str,
    display: str,
    binaries: tuple[str, ...],
    config_rel: str | None,
    config_format: str = "mcpServers",
    tree_rel: str | None = None,
    skill_rel: str | None = None,
    detect_dirs: tuple[str, ...] = (),
    install_hint: str = "",
    uses_master: bool = True,
) -> dict[str, Any]:
    return {
        "name": name,
        "display": display,
        "binaries": binaries,
        "config_rel": config_rel,
        "config_format": config_format,  # mcpServers | toml | opencode | none
        "tree_rel": tree_rel,
        "skill_rel": skill_rel,
        "detect_dirs": detect_dirs,
        "install_hint": install_hint,
        "uses_master": uses_master,
    }


AGENTS: dict[str, dict[str, Any]] = {
    a["name"]: a
    for a in [
        _agent(
            "antigravity", "Antigravity",
            binaries=("agy",),
            config_rel=".gemini/config/plugins/agent-babysitter/mcp_config.json",
            config_format="mcpServers",
            tree_rel=".gemini/config/plugins/agent-babysitter",
            detect_dirs=(".gemini/config/plugins", ".gemini"),
            install_hint="Install Antigravity.",
            uses_master=False,
        ),
        _agent(
            "claude", "Claude Code",
            binaries=("claude",),
            config_rel=".claude/skills/agent-babysitter/.mcp.json",
            config_format="claude-plugin",
            tree_rel=".claude/skills/agent-babysitter",
            detect_dirs=(".claude",),
            install_hint="npm install -g @anthropic-ai/claude-code",
            uses_master=False,
        ),
        _agent(
            "codex", "OpenAI Codex",
            binaries=("codex",),
            config_rel=".codex/config.toml",
            config_format="toml",
            skill_rel=".codex/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".codex",),
            install_hint="npm install -g @openai/codex",
        ),
        _agent(
            "opencode", "OpenCode",
            binaries=("opencode",),
            config_rel=".config/opencode/opencode.json",
            config_format="opencode",
            detect_dirs=(".config/opencode", ".opencode"),
            install_hint="npm install -g opencode-ai",
        ),
        _agent(
            "kimi", "Kimi Code",
            binaries=("kimi",),
            config_rel=".kimi/mcp.json",
            config_format="mcpServers",
            skill_rel=".kimi/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".kimi",),
            install_hint="npm install -g @moonshot-ai/kimi-code  (binary: kimi)",
        ),
        _agent(
            "minimax", "MiniMax Code",
            binaries=("mcode", "minimax-code"),
            config_rel=".minimax/mcp.json",
            config_format="mcpServers",
            skill_rel=".minimax/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".minimax",),
            install_hint="npm install -g @minimax-ai/code  (binary: mcode)",
        ),
        _agent(
            "pi", "Pi",
            binaries=("pi",),
            config_rel=".pi/mcp.json",
            config_format="mcpServers",
            skill_rel=".pi/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".pi",),
            install_hint="npm install -g @mariozechner/pi-coding-agent  (binary: pi)",
        ),
        _agent(
            "omp", "Oh My Pi",
            binaries=("omp",),
            config_rel=".omp/mcp.json",
            config_format="mcpServers",
            skill_rel=".omp/agent/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".omp",),
            install_hint="npm install -g @oh-my-pi/pi-coding-agent  (binary: omp)",
        ),
        _agent(
            "hermes", "Hermes",
            binaries=("hermes", "hermes-agent"),
            config_rel=".hermes/mcp.json",
            config_format="mcpServers",
            skill_rel=".hermes/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".hermes",),
            install_hint="Install the Hermes Agent CLI.",
        ),
        _agent(
            "openclaw", "OpenClaw",
            binaries=("openclaw", "claw", "clawdbot", "moltbot"),
            config_rel=".openclaw/mcp.json",
            config_format="mcpServers",
            skill_rel=".openclaw/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".openclaw",),
            install_hint="Install the OpenClaw CLI.",
        ),
        _agent(
            "copilot", "GitHub Copilot CLI",
            binaries=("copilot", "github-copilot"),
            config_rel=".copilot/mcp-config.json",
            config_format="mcpServers",
            skill_rel=".copilot/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".copilot",),
            install_hint="npm install -g @github/copilot",
        ),
        _agent(
            "cursor", "Cursor CLI",
            binaries=("cursor-agent", "cursor"),
            config_rel=".cursor/mcp.json",
            config_format="mcpServers",
            skill_rel=".cursor/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".cursor",),
            install_hint="Install Cursor CLI (`cursor-agent`).",
        ),
        _agent(
            "gemini", "Gemini CLI",
            binaries=("gemini",),
            config_rel=".gemini/settings.json",
            config_format="mcpServers",
            detect_dirs=(".gemini",),
            install_hint="npm install -g @google/gemini-cli",
        ),
        _agent(
            "qwen", "Qwen Code",
            binaries=("qwen",),
            config_rel=".qwen/settings.json",
            config_format="mcpServers",
            skill_rel=".qwen/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".qwen",),
            install_hint="npm install -g @qwen-code/qwen-code",
        ),
        _agent(
            "aider", "Aider",
            binaries=("aider",),
            config_rel=None,
            config_format="none",
            skill_rel=".aider/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".aider",),
            install_hint="pip install aider-chat; Aider has no MCP config — use the skill + CLI.",
        ),
        _agent(
            "crush", "Crush",
            binaries=("crush",),
            config_rel=".config/crush/crush.json",
            config_format="mcpServers",
            detect_dirs=(".config/crush", ".crush"),
            install_hint="Install Crush (Charm).",
        ),
        _agent(
            "goose", "Goose",
            binaries=("goose",),
            config_rel=None,
            config_format="none",
            skill_rel=".config/goose/skills/agent-babysitter/SKILL.md",
            detect_dirs=(".config/goose",),
            install_hint="Install Goose CLI; add the MCP server manually in config.yaml.",
        ),
        _agent(
            "amp", "Amp",
            binaries=("amp",),
            config_rel=".config/amp/settings.json",
            config_format="mcpServers",
            detect_dirs=(".config/amp",),
            install_hint="npm install -g @sourcegraph/amp",
        ),
        _agent(
            "droid", "Droid (Factory)",
            binaries=("droid",),
            config_rel=".droid/mcp.json",
            config_format="mcpServers",
            detect_dirs=(".droid",),
            install_hint="Install Factory Droid CLI.",
        ),
        _agent(
            "cline", "Cline CLI",
            binaries=("cline",),
            config_rel=".cline/mcp.json",
            config_format="mcpServers",
            detect_dirs=(".cline",),
            install_hint="Install Cline CLI.",
        ),
        _agent(
            "continue", "Continue CLI",
            binaries=("cn", "continue"),
            config_rel=".continue/mcp.json",
            config_format="mcpServers",
            detect_dirs=(".continue",),
            install_hint="npm install -g @continuedev/cli",
        ),
        _agent(
            "windsurf", "Windsurf / Codeium",
            binaries=("windsurf", "codeium"),
            config_rel=".codeium/windsurf/mcp_config.json",
            config_format="mcpServers",
            detect_dirs=(".codeium",),
            install_hint="Install Windsurf / Codeium CLI.",
        ),
        _agent(
            "zed", "Zed Agent CLI",
            binaries=("zed-agent", "zed"),
            config_rel=".config/zed/settings.json",
            config_format="zed",
            detect_dirs=(".config/zed",),
            install_hint="Install Zed and enable its agent CLI.",
        ),
        _agent(
            "openhands", "OpenHands",
            binaries=("openhands",),
            config_rel=".openhands/mcp.json",
            config_format="mcpServers",
            detect_dirs=(".openhands",),
            install_hint="Install OpenHands CLI.",
        ),
    ]
}

ALL_AGENT_NAMES = list(AGENTS.keys())

AGENT_ALIASES: dict[str, str] = {
    "claude-code": "claude",
    "openai-codex": "codex",
    "open-code": "opencode",
    "kimi-code": "kimi",
    "kimi-cli": "kimi",
    "chat-gpt": "codex",
    "chatgpt": "codex",
    "minimax-code": "minimax",
    "oh-my-pi": "omp",
    "ohmy-pi": "omp",
    "oh-my-pi-cli": "omp",
    "omp": "omp",
    "pi-code": "pi",
    "pi-coding-agent": "pi",
    "minimax": "minimax",
    "mcode": "minimax",
    "agy": "antigravity",
    "hermes-agent": "hermes",
    "open-claw": "openclaw",
    "clawdbot": "openclaw",
    "moltbot": "openclaw",
    "github-copilot": "copilot",
    "copilot-cli": "copilot",
    "cursor-cli": "cursor",
    "cursor-agent": "cursor",
    "anti-gravity": "antigravity",
    "agy": "antigravity",
    "gemini-cli": "gemini",
    "qwen-code": "qwen",
    "factory": "droid",
    "factory-droid": "droid",
    "cline-cli": "cline",
    "continue-cli": "continue",
    "codeium": "windsurf",
    "windsurf-cli": "windsurf",
    "zed-agent": "zed",
}


def canonical_agent_name(raw: str) -> str:
    key = str(raw or "").strip().lower()
    return AGENT_ALIASES.get(key, key)


def _copy_file_retry(src: Path, dest: Path) -> None:
    """Overwrite `dest` from `src`, retrying brief Windows file locks."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err: Exception | None = None
    for attempt in range(6):
        try:
            shutil.copy2(src, dest)
            return
        except OSError as exc:
            last_err = exc
            time.sleep(0.1 * (attempt + 1))
    raise RuntimeError(f"Could not write {dest}: {last_err}")


def _overlay_dir(src_dir: Path, dest_dir: Path, written: list[str]) -> None:
    """Copy directory contents over an existing tree without deleting it.

    Running Antigravity sidecars hold a working-directory lock on
    ``sidecars/board`` on Windows, so deleting and recreating the tree fails.
    Overlaying files works while the sidecar keeps running, and ``state/`` is
    never touched.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    wanted: set[str] = set()
    for entry in src_dir.iterdir():
        if entry.name in EXCLUDES or entry.name in ("__pycache__", "node_modules", ".git"):
            continue
        if entry.is_dir():
            _overlay_dir(entry, dest_dir / entry.name, written)
            wanted.add(entry.name)
        elif entry.suffix in EXCLUDE_SUFFIXES:
            continue
        else:
            _copy_file_retry(entry, dest_dir / entry.name)
            written.append(str(dest_dir / entry.name))
            wanted.add(entry.name)
    # Best-effort removal of stale files (skip anything locked by a running host).
    for existing in list(dest_dir.iterdir()):
        if existing.name in EXCLUDES or existing.name in wanted:
            continue
        try:
            if existing.is_dir():
                shutil.rmtree(existing)
            else:
                existing.unlink()
        except OSError:
            pass


def _copy_tree(src: Path, dest: Path, dry_run: bool = False) -> list[str]:
    """Install the plugin tree in place, skipping caches and preserving state/."""
    written: list[str] = []
    if dry_run:
        return [str(dest)]
    dest.mkdir(parents=True, exist_ok=True)
    wanted: set[str] = set()
    for entry in src.iterdir():
        if entry.name in EXCLUDES:
            continue
        target = dest / entry.name
        if entry.is_dir():
            _overlay_dir(entry, target, written)
            wanted.add(entry.name)
        elif entry.suffix in EXCLUDE_SUFFIXES:
            continue
        else:
            _copy_file_retry(entry, target)
            written.append(str(target))
            wanted.add(entry.name)
    for existing in list(dest.iterdir()):
        if existing.name in EXCLUDES or existing.name in wanted:
            continue
        try:
            if existing.is_dir():
                shutil.rmtree(existing)
            else:
                existing.unlink()
        except OSError:
            pass
    return written


def _write_provider_catalog(dest: Path, dry_run: bool = False) -> None:
    """Seed state/providers.json so the board/legend knows all providers before first daemon start."""
    if dry_run:
        return
    try:
        server_dir = str(REPO_ROOT / "server")
        if server_dir not in sys.path:
            sys.path.insert(0, server_dir)
        import providers  # type: ignore

        payload = {
            "providers": providers.provider_catalog(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _write_text(dest / "state" / "providers.json", json.dumps(payload, indent=2, ensure_ascii=False) + "\n", dry_run)
    except Exception:
        pass


def _write_text(path: Path, text: str, dry_run: bool = False) -> None:
    if dry_run:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _mcp_entry(python_exe: str, script_path: str, director: str | None = None) -> dict[str, Any]:
    env = {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    if director:
        env["BABYSITTER_DIRECTOR"] = director
    return {
        "command": python_exe,
        "args": [script_path],
        "env": env,
    }


def _write_json_mcp(
    path: Path,
    python_exe: str,
    script_path: str,
    dry_run: bool,
    director: str | None = None,
) -> None:
    data = _read_json(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    servers["agent-babysitter"] = _mcp_entry(python_exe, script_path, director)
    data["mcpServers"] = servers
    _write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", dry_run)


def _write_opencode_config(
    path: Path,
    python_exe: str,
    script_path: str,
    dry_run: bool,
    director: str | None = None,
) -> None:
    data = _read_json(path)
    mcp = data.get("mcp")
    if not isinstance(mcp, dict):
        mcp = {}
    env = {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    if director:
        env["BABYSITTER_DIRECTOR"] = director
    mcp["agent-babysitter"] = {
        "type": "local",
        "command": [python_exe, script_path],
        "enabled": True,
        "environment": env,
    }
    data["mcp"] = mcp
    _write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", dry_run)


def _write_zed_config(path: Path, python_exe: str, script_path: str, dry_run: bool) -> None:
    data = _read_json(path)
    servers = data.get("context_servers")
    if not isinstance(servers, dict):
        servers = {}
    servers["agent-babysitter"] = {
        "command": {"path": python_exe, "args": [script_path]},
        "settings": {},
    }
    data["context_servers"] = servers
    _write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", dry_run)


def _write_codex_toml(path: Path, python_exe: str, script_path: str, dry_run: bool) -> None:
    start = "# agent-babysitter:start"
    end = "# agent-babysitter:end"
    win_py = python_exe.replace("\\", "\\\\")
    win_srv = script_path.replace("\\", "\\\\")
    block = (
        f"{start}\n"
        "[mcp_servers.agent-babysitter]\n"
        f'command = "{win_py}"\n'
        f'args = ["{win_srv}"]\n'
        "[mcp_servers.agent-babysitter.env]\n"
        'PYTHONIOENCODING = "utf-8"\n'
        'PYTHONUNBUFFERED = "1"\n'
        'BABYSITTER_DIRECTOR = "codex"\n'
        f"{end}\n"
    )
    existing = ""
    try:
        existing = path.read_text(encoding="utf-8")
    except OSError:
        pass
    if start in existing and end in existing:
        pre = existing.split(start, 1)[0]
        post = existing.split(end, 1)[1].lstrip("\n")
        new_text = pre + block + post
    else:
        new_text = existing.rstrip() + "\n\n" + block if existing.strip() else block
    _write_text(path, new_text, dry_run)


def _write_claude_plugin_config(path: Path, python_exe: str, dry_run: bool) -> None:
    cfg = {
        "mcpServers": {
            "agent-babysitter": {
                "command": python_exe,
                "args": ["${CLAUDE_PLUGIN_ROOT}/server/babysitter_mcp.py"],
                "env": {
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONUNBUFFERED": "1",
                    "BABYSITTER_DIRECTOR": "claude",
                },
            }
        }
    }
    _write_text(path, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", dry_run)


def detect_installed(home: Path) -> list[str]:
    """Agents whose CLI is on PATH or whose config directory already exists."""
    found: list[str] = []
    for name, spec in AGENTS.items():
        hit = any(shutil.which(b) for b in spec["binaries"])
        if not hit:
            hit = any((home / rel).exists() for rel in spec["detect_dirs"])
        if hit:
            found.append(name)
    return found


def select_agents(args: argparse.Namespace, home: Path) -> list[str]:
    chosen: list[str] = []
    if args.all:
        chosen = list(ALL_AGENT_NAMES)
    elif args.agent:
        chosen = []
        for raw in args.agent:
            for name in str(raw).split(","):
                name = canonical_agent_name(name)
                if not name:
                    continue
                if name not in AGENTS:
                    raise SystemExit(
                        f"Unknown agent '{name}'. Known: {', '.join(ALL_AGENT_NAMES)}"
                    )
                if name not in chosen:
                    chosen.append(name)
    elif args.claude:
        chosen = ["antigravity", "claude"]
    else:
        chosen = detect_installed(home)
        if not chosen:
            chosen = ["antigravity"]
    # Legacy --claude can be combined with --agent.
    if args.claude and not args.all:
        for name in ("antigravity", "claude"):
            if name not in chosen:
                chosen.append(name)
    return [name for name in ALL_AGENT_NAMES if name in chosen] or chosen


def _master_dir(home: Path) -> Path:
    return home / MASTER_DIR_NAME


def install(selected: list[str], home: Path, python_exe: str, dry_run: bool = False) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    master = _master_dir(home)
    master_script = str(master / "server" / "babysitter_mcp.py")
    need_master = any(AGENTS[name]["uses_master"] for name in selected)
    if need_master:
        _copy_tree(REPO_ROOT, master, dry_run=dry_run)
        _write_provider_catalog(master, dry_run=dry_run)
        results.append({"agent": "master", "action": "copied", "path": str(master), "dry_run": dry_run})

    mcp_rel = (REPO_ROOT / "skills" / "babysitter" / "SKILL.md").read_text(encoding="utf-8")
    root_skill = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")

    for name in selected:
        spec = AGENTS[name]
        actions: list[dict[str, Any]] = []
        # 1. Full tree copy for agents that host the plugin directly.
        if spec["tree_rel"]:
            dest = _rel_home(home, spec["tree_rel"])
            _copy_tree(REPO_ROOT, dest, dry_run=dry_run)
            _write_provider_catalog(dest, dry_run=dry_run)
            script_path = str(dest / "server" / "babysitter_mcp.py")
            actions.append({"action": "copied tree", "path": str(dest)})
            if name == "claude":
                _write_claude_plugin_config(dest / ".mcp.json", python_exe, dry_run)
                actions.append({"action": "wrote MCP config", "path": str(dest / ".mcp.json")})
            elif name == "antigravity":
                _write_json_mcp(dest / "mcp_config.json", python_exe, script_path, dry_run, director="antigravity")
                actions.append({"action": "wrote MCP config", "path": str(dest / "mcp_config.json")})
        else:
            script_path = master_script

        # 2. Skill file for agents that load skills from a directory.
        if spec["skill_rel"]:
            skill_path = _rel_home(home, spec["skill_rel"])
            skill_text = root_skill if name in ("claude", "codex") else mcp_rel
            _write_text(skill_path, skill_text, dry_run)
            actions.append({"action": "wrote skill", "path": str(skill_path)})

        # 3. MCP configuration (format depends on the agent).
        cfg_rel = spec["config_rel"]
        if cfg_rel and not (spec["tree_rel"] and name in ("claude", "antigravity")):
            cfg_path = _rel_home(home, cfg_rel)
            fmt = spec["config_format"]
            if fmt == "mcpServers":
                _write_json_mcp(cfg_path, python_exe, script_path, dry_run, director=name)
            elif fmt == "toml":
                _write_codex_toml(cfg_path, python_exe, script_path, dry_run)
            elif fmt == "opencode":
                _write_opencode_config(cfg_path, python_exe, script_path, dry_run, director=name)
            elif fmt == "zed":
                _write_zed_config(cfg_path, python_exe, script_path, dry_run)
            actions.append({"action": f"wrote {fmt} MCP config", "path": str(cfg_path)})
        elif not cfg_rel:
            actions.append({"action": "manual MCP setup needed", "path": str(master), "hint": spec["install_hint"]})

        results.append({"agent": name, "display": spec["display"], "actions": actions, "dry_run": dry_run})
    return results


def verify_mcp(python_exe: str, test_script: str, timeout: float = 15.0) -> tuple[bool, str]:
    """Run a minimal MCP stdio handshake against the installed server script."""
    if not Path(test_script).is_file():
        return False, f"server script missing: {test_script}"
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    try:
        proc = subprocess.Popen(
            [python_exe, test_script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        assert proc.stdin and proc.stdout
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "doctor", "version": "1"}},
        }
        list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        proc.stdin.write(json.dumps(init) + "\n" + json.dumps(list_req) + "\n")
        proc.stdin.flush()
        line1 = proc.stdout.readline()
        line2 = proc.stdout.readline()
        proc.stdin.close()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
        if not line1 or not line2:
            return False, "MCP server returned no response"
        info = json.loads(line1)["result"]["serverInfo"]
        tools = {t["name"] for t in json.loads(line2)["result"]["tools"]}
        needed = {"babysitter_spawn", "babysitter_inbox", "babysitter_providers", "babysitter_update", "babysitter_model"}
        missing = needed - tools
        if missing:
            return False, f"MCP server missing tools: {sorted(missing)}"
        return True, f"MCP ok: {info.get('name')} v{info.get('version')} with {len(tools)} tools"
    except Exception as exc:
        return False, f"MCP handshake failed: {exc}"


def doctor(selected: list[str], home: Path, python_exe: str) -> int:
    ok = True
    print(f"Python: {python_exe}")
    print(f"Repo:   {REPO_ROOT}")
    master = _master_dir(home)
    check_script = str(master / "server" / "babysitter_mcp.py")
    if master.is_dir():
        passed, msg = verify_mcp(python_exe, check_script)
        print(f"[{'OK' if passed else 'FAIL'}] master {master}: {msg}")
        ok = ok and passed
    else:
        print(f"[info] master install not present at {master}")

    for name in selected:
        spec = AGENTS[name]
        dest = _rel_home(home, spec["tree_rel"]) if spec["tree_rel"] else master
        script_path = str(dest / "server" / "babysitter_mcp.py")
        cfg_path = _rel_home(home, spec["config_rel"]) if spec["config_rel"] else None
        problems: list[str] = []
        if not Path(script_path).is_file():
            problems.append(f"server script missing: {script_path}")
        if cfg_path:
            if not cfg_path.is_file():
                problems.append(f"config missing: {cfg_path}")
            elif spec["config_format"] == "mcpServers" or spec["config_format"] in ("opencode", "zed"):
                data = _read_json(cfg_path)
                if spec["config_format"] == "mcpServers" and "agent-babysitter" not in (data.get("mcpServers") or {}):
                    problems.append("agent-babysitter entry missing in mcpServers")
                if spec["config_format"] == "opencode" and "agent-babysitter" not in (data.get("mcp") or {}):
                    problems.append("agent-babysitter entry missing in mcp")
            elif spec["config_format"] == "toml":
                if "mcp_servers.agent-babysitter" not in cfg_path.read_text(encoding="utf-8", errors="replace"):
                    problems.append("agent-babysitter entry missing in config.toml")
            elif spec["config_format"] == "claude-plugin":
                if "agent-babysitter" not in _read_json(cfg_path).get("mcpServers", {}):
                    problems.append("agent-babysitter entry missing in .mcp.json")
        if spec["skill_rel"] and not _rel_home(home, spec["skill_rel"]).is_file():
            problems.append(f"skill missing: {_rel_home(home, spec['skill_rel'])}")
        if problems:
            ok = False
            print(f"[FAIL] {name}: " + "; ".join(problems))
        else:
            note = " (skill + manual MCP)" if not cfg_path else ""
            print(f"[OK] {name}: configured at {dest}{note}")
    if ok and master.is_dir():
        passed, msg = verify_mcp(python_exe, check_script)
        if not passed:
            ok = False
            print(f"[FAIL] {msg}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install Agent Babysitter for one or many coding agents")
    parser.add_argument("--agent", action="append", default=[], help="Agent name (repeatable / comma-separated)")
    parser.add_argument("--all", action="store_true", help="Install for every supported agent")
    parser.add_argument("--claude", action="store_true", help="Legacy: install for Antigravity + Claude Code")
    parser.add_argument("--home", default=None, help="Override home directory (for tests)")
    parser.add_argument("--python", dest="python_exe", default=sys.executable)
    parser.add_argument("--doctor", action="store_true", help="Verify installed configurations")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--list", action="store_true", help="List known agents")
    args = parser.parse_args(argv)

    if args.list:
        for name in ALL_AGENT_NAMES:
            spec = AGENTS[name]
            print(f"{name:12s} {spec['display']}")
        return 0

    home = Path(args.home) if args.home else Path.home()
    if args.doctor:
        selected = select_agents(args, home)
        return doctor(selected, home, args.python_exe)

    selected = select_agents(args, home)
    results = install(selected, home, args.python_exe, dry_run=args.dry_run)
    mode = "DRY RUN — " if args.dry_run else ""
    print(f"{mode}Agent Babysitter installer ({len(selected)} agent(s): {', '.join(selected)})")
    for res in results:
        if res.get("agent") == "master":
            print(f"  [master] {res['path']}")
            continue
        print(f"  [{res['agent']}] {res.get('display', '')}")
        for act in res.get("actions", []):
            hint = f" — {act['hint']}" if act.get("hint") else ""
            print(f"    - {act['action']}: {act['path']}{hint}")
    if not args.dry_run:
        print("\nVerify with: python scripts/install_agents.py --doctor --all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
