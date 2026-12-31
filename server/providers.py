"""Declarative CLI adapters, stream parsing, and session discovery.

Every supported coding agent is described by a :class:`ProviderSpec`. Adding a
new agent means adding a spec (or calling :func:`register_custom_provider` from
config), not editing branching code. Verified executors are ``claude``,
``codex``, and ``opencode``; the remaining adapters follow each CLI's
headless/print conventions and are marked ``experimental`` so callers can see
which flags have not been verified against every release.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import models


@dataclass(frozen=True)
class ProviderSpec:
    """How to detect, invoke, parse, and discover one coding-agent CLI."""

    name: str
    display_name: str
    binaries: tuple[str, ...]
    aliases: tuple[str, ...] = ()
    headless_style: str = "generic"  # claude | codex | opencode | generic | mock
    modes: tuple[tuple[str, tuple[str, ...]], ...] = (("default", ()),)
    default_mode: str = "default"
    prompt_flag: tuple[str, ...] = ("-p",)
    model_flag: tuple[str, ...] = ("--model",)
    effort_flag: tuple[str, ...] | None = None
    resume_flag: tuple[str, ...] | None = None
    pre_args: tuple[str, ...] = ()
    output_args: tuple[str, ...] = ()
    post_args: tuple[str, ...] = ()
    mode_flags_first: bool = False
    npm_candidates: tuple[str, ...] = ()
    extra_binary_dirs: tuple[str, ...] = ()
    install_hint: str = ""
    session_dirs: tuple[str, ...] = ()
    experimental: bool = False
    capabilities: tuple[str, ...] = ()


_CORE_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        name="claude",
        display_name="Claude Code",
        binaries=("claude",),
        aliases=("claude-code", "anthropic-claude"),
        headless_style="claude",
        modes=(
            ("default", ()),
            ("plan", ("--permission-mode", "plan")),
            ("manual", ("--permission-mode", "default")),
            ("edits", ("--permission-mode", "acceptEdits")),
            ("auto", ("--permission-mode", "auto")),
        ),
        default_mode="edits",
        effort_flag=("--effort",),
        resume_flag=("--resume",),
        npm_candidates=("@anthropic-ai/claude-code/bin/claude.exe",),
        install_hint="npm install -g @anthropic-ai/claude-code",
        session_dirs=(".claude/projects",),
        capabilities=("headless", "stream-json", "resume", "model", "effort", "discover"),
    ),
    ProviderSpec(
        name="codex",
        display_name="OpenAI Codex",
        binaries=("codex",),
        aliases=("openai-codex", "chatgpt", "chat-gpt"),
        headless_style="codex",
        modes=(
            ("default", ()),
            ("plan", ("-s", "read-only")),
            ("manual", ("-s", "workspace-write", "-c", 'approval_policy="on-request"')),
            ("edits", ("-s", "workspace-write", "-c", 'approval_policy="never"')),
            ("auto", ("--approve-for-me",)),
        ),
        default_mode="auto",
        model_flag=("-m",),
        resume_flag=("resume",),
        npm_candidates=("@openai/codex/bin/codex.js",),
        install_hint="npm install -g @openai/codex  (this is the official OpenAI coding CLI; 'chatgpt' is an alias)",
        session_dirs=(".codex/sessions",),
        capabilities=("headless", "jsonl", "resume", "model", "effort", "discover"),
    ),
    ProviderSpec(
        name="opencode",
        display_name="OpenCode",
        binaries=("opencode",),
        aliases=("open-code",),
        headless_style="opencode",
        modes=(
            ("default", ()),
            ("plan", ("--agent", "plan")),
            ("auto", ("--agent", "build", "--auto")),
        ),
        default_mode="auto",
        resume_flag=("--session",),
        npm_candidates=("@opencode/cli/bin/opencode.exe", "@opencode-ai/cli/bin/opencode.exe"),
        install_hint="npm install -g @opencode/cli",
        capabilities=("headless", "json", "resume", "model"),
    ),
    ProviderSpec(
        name="kimi",
        display_name="Kimi Code",
        binaries=("kimi",),
        aliases=("kimi-code", "kimi-cli", "moonshot-kimi"),
        modes=(
            ("default", ()),
            ("plan", ("--plan",)),
            ("edits", ("--yolo",)),
            ("auto", ("--auto",)),
        ),
        default_mode="auto",
        prompt_flag=("-p",),
        model_flag=("--model",),
        resume_flag=("--session",),
        output_args=("--output-format", "stream-json"),
        install_hint="npm install -g @moonshot-ai/kimi-code  (or: curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash)",
        session_dirs=(".kimi/sessions", ".kimi/projects"),
        capabilities=("headless", "stream-json", "resume", "model", "discover"),
    ),
    ProviderSpec(
        name="minimax",
        display_name="MiniMax Code",
        binaries=("mcode",),
        aliases=("minimax-code", "mcode", "minimax"),
        pre_args=("exec",),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=(),
        model_flag=("--model",),
        effort_flag=("--effort",),
        resume_flag=("--session",),
        output_args=("--output-format", "json"),
        install_hint="npm install -g @minimax-ai/code  (binary: mcode)",
        session_dirs=(".minimax/sessions",),
        capabilities=("headless", "json", "resume", "model", "effort", "discover"),
    ),
    ProviderSpec(
        name="pi",
        display_name="Pi",
        binaries=("pi",),
        aliases=("pi-coding-agent", "pi-code"),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=("--model",),
        resume_flag=("--session",),
        output_args=("--mode", "json"),
        install_hint="npm install -g @mariozechner/pi-coding-agent  (binary: pi)",
        session_dirs=(".pi/agent/sessions",),
        capabilities=("headless", "jsonl", "resume", "model", "discover"),
    ),
    ProviderSpec(
        name="omp",
        display_name="Oh My Pi",
        binaries=("omp",),
        aliases=("oh-my-pi", "ohmy-pi", "ohmy pi", "oh-my-pi-cli"),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=("--model",),
        resume_flag=("--resume",),
        install_hint="npm install -g @oh-my-pi/pi-coding-agent  (binary: omp; a separate project from Pi)",
        session_dirs=(".omp/sessions", ".omp/agent/sessions"),
        capabilities=("headless", "resume", "model", "discover"),
    ),
    ProviderSpec(
        name="hermes",
        display_name="Hermes Agent",
        binaries=("hermes", "hermes-agent"),
        aliases=("hermes-agent",),
        modes=(("default", ()), ("auto", ("--yolo",))),
        default_mode="default",
        prompt_flag=("-z",),
        model_flag=("--model",),
        effort_flag=("--reasoning",),
        resume_flag=("--resume",),
        install_hint="npm install -g hermes-agent",
        session_dirs=(".hermes/sessions", ".hermes/projects"),
        capabilities=("headless", "resume", "model", "effort", "discover"),
    ),
    ProviderSpec(
        name="openclaw",
        display_name="OpenClaw",
        binaries=("openclaw",),
        aliases=("open-claw",),
        pre_args=("agent", "--local"),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=("--message",),
        model_flag=("--model",),
        effort_flag=("--thinking",),
        resume_flag=("--session-id",),
        output_args=("--json",),
        install_hint="npm install -g openclaw",
        session_dirs=(".openclaw/sessions", ".openclaw/agents"),
        capabilities=("headless", "json", "resume", "model", "effort", "discover"),
    ),
    ProviderSpec(
        name="copilot",
        display_name="GitHub Copilot CLI",
        binaries=("copilot",),
        aliases=("github-copilot", "copilot-cli"),
        modes=(
            ("default", ("--allow-all-tools",)),
            ("auto", ("--allow-all",)),
        ),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=("--model",),
        effort_flag=("--reasoning-effort",),
        resume_flag=("--resume",),
        output_args=("--output-format", "json"),
        install_hint="npm install -g @github/copilot",
        session_dirs=(".copilot/sessions",),
        capabilities=("headless", "jsonl", "resume", "model", "effort", "discover"),
    ),
    ProviderSpec(
        name="cursor",
        display_name="Cursor CLI",
        binaries=("cursor-agent",),
        aliases=("cursor-cli", "cursor-agent"),
        modes=(
            ("default", ()),
            ("plan", ("--mode", "plan")),
            ("auto", ("--force",)),
        ),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=("--model",),
        resume_flag=("--resume",),
        output_args=("--output-format", "json"),
        install_hint="Install Cursor CLI (`cursor-agent`) from https://cursor.com/cli",
        session_dirs=(".cursor/chats",),
        experimental=True,
        capabilities=("headless", "json", "resume", "model", "discover"),
    ),
    ProviderSpec(
        name="agy",
        display_name="Antigravity CLI (agy)",
        binaries=("agy",),
        aliases=("antigravity", "anti-gravity"),
        modes=(
            ("default", ()),
            ("plan", ("--mode", "plan")),
            ("edits", ("--mode", "accept-edits")),
            ("auto", ("--mode", "auto")),
        ),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=("--model",),
        effort_flag=("--effort",),
        resume_flag=("--resume",),
        extra_binary_dirs=(".gemini/bin",),
        install_hint="Install Google Antigravity; its CLI binary is `agy` (run `agy install` to add it to PATH).",
        experimental=True,
        capabilities=("headless", "resume", "model", "effort"),
    ),
    ProviderSpec(
        name="gemini",
        display_name="Gemini CLI",
        binaries=("gemini",),
        aliases=("gemini-cli",),
        modes=(
            ("default", ()),
            ("plan", ("--approval-mode", "plan")),
            ("manual", ("--approval-mode", "default")),
            ("edits", ("--approval-mode", "auto_edit")),
            ("auto", ("--approval-mode", "yolo")),
        ),
        default_mode="edits",
        prompt_flag=("-p",),
        model_flag=("--model",),
        output_args=("--output-format", "json"),
        resume_flag=("--resume",),
        install_hint="npm install -g @google/gemini-cli",
        session_dirs=(".gemini/tmp", ".gemini/sessions"),
        capabilities=("headless", "json", "resume", "model", "discover"),
    ),
    ProviderSpec(
        name="qwen",
        display_name="Qwen Code",
        binaries=("qwen",),
        aliases=("qwen-code", "qwen-cli"),
        modes=(
            ("default", ()),
            ("plan", ("--approval-mode", "plan")),
            ("manual", ("--approval-mode", "default")),
            ("edits", ("--approval-mode", "auto_edit")),
            ("auto", ("--approval-mode", "yolo")),
        ),
        default_mode="edits",
        prompt_flag=("-p",),
        model_flag=("--model",),
        output_args=("--output-format", "json"),
        resume_flag=("--resume",),
        install_hint="npm install -g @qwen-code/qwen-code  (Qwen Code is separate from Qoder CLI)",
        session_dirs=(".qwen/tmp", ".qwen/sessions"),
        capabilities=("headless", "json", "resume", "model", "discover"),
    ),
    ProviderSpec(
        name="qoder",
        display_name="Qoder CLI",
        binaries=("qodercli", "qoder"),
        aliases=("qoder-cli",),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=("--model",),
        resume_flag=("--session-id",),
        install_hint="npm install -g @qoder-ai/qodercli",
        session_dirs=(".qoder/sessions",),
        experimental=True,
        capabilities=("headless", "resume", "model"),
    ),
    ProviderSpec(
        name="codebuddy",
        display_name="CodeBuddy Code",
        binaries=("codebuddy", "cbc"),
        aliases=("codebuddy-code", "tencent-codebuddy", "cbc"),
        modes=(
            ("default", ()),
            ("plan", ("--permission-mode", "plan")),
            ("manual", ("--permission-mode", "default")),
            ("edits", ("--permission-mode", "acceptEdits")),
        ),
        default_mode="edits",
        prompt_flag=("-p",),
        model_flag=("--model",),
        effort_flag=("--effort",),
        resume_flag=("--resume",),
        output_args=("--output-format", "json"),
        install_hint="npm install -g @tencent-ai/codebuddy-code",
        experimental=True,
        capabilities=("headless", "json", "resume", "model", "effort"),
    ),
    ProviderSpec(
        name="kilo",
        display_name="Kilo Code CLI",
        binaries=("kilo",),
        aliases=("kilocode", "kilo-code"),
        pre_args=("run",),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=(),
        model_flag=("--model",),
        install_hint="npm install -g @kilocode/cli",
        experimental=True,
        capabilities=("headless", "model"),
    ),
    ProviderSpec(
        name="cline",
        display_name="Cline CLI",
        binaries=("cline",),
        aliases=("cline-cli",),
        modes=(
            ("default", ()),
            ("plan", ("--plan",)),
            ("edits", ("--act", "--auto-approve", "false")),
            ("auto", ("--yolo",)),
        ),
        default_mode="default",
        prompt_flag=(),
        model_flag=("--model",),
        output_args=("--json",),
        install_hint="npm install -g cline",
        capabilities=("headless", "jsonl", "model"),
    ),
    ProviderSpec(
        name="continue",
        display_name="Continue CLI",
        binaries=("cn",),
        aliases=("continue-cli", "continue"),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=(),
        resume_flag=("--resume",),
        output_args=("--format", "json"),
        install_hint="npm install -g @continuedev/cli  (binary: cn)",
        capabilities=("headless", "json", "resume"),
    ),
    ProviderSpec(
        name="crush",
        display_name="Crush",
        binaries=("crush",),
        modes=(("default", ()), ("auto", ("--yolo",))),
        default_mode="default",
        pre_args=("run",),
        mode_flags_first=True,
        prompt_flag=(),
        model_flag=("--model",),
        resume_flag=("--session",),
        install_hint="npm install -g @charmland/crush  (or brew install charmbracelet/tap/crush)",
        capabilities=("headless", "resume", "model"),
    ),
    ProviderSpec(
        name="aider",
        display_name="Aider",
        binaries=("aider",),
        modes=(
            ("default", ()),
            ("plan", ("--chat-mode", "plan")),
            ("edits", ("--yes-always",)),
            ("auto", ("--yes-always",)),
        ),
        default_mode="edits",
        prompt_flag=("--message",),
        model_flag=("--model",),
        install_hint="pip install aider-chat",
        capabilities=("headless", "model"),
    ),
    ProviderSpec(
        name="goose",
        display_name="Goose",
        binaries=("goose",),
        modes=(("default", ()),),
        default_mode="default",
        pre_args=("run",),
        prompt_flag=("--text",),
        model_flag=("--model",),
        resume_flag=("--resume",),
        install_hint="Install Goose CLI from https://block.github.io/goose",
        experimental=True,
        capabilities=("headless", "resume", "model"),
    ),
    ProviderSpec(
        name="amp",
        display_name="Amp",
        binaries=("amp",),
        aliases=("ampcode",),
        modes=(("default", ()), ("auto", ("--dangerously-allow-all",))),
        default_mode="default",
        prompt_flag=("-x",),
        model_flag=("--model",),
        output_args=("--stream-json",),
        install_hint="npm install -g @ampcode/cli",
        experimental=True,
        capabilities=("headless", "jsonl", "model"),
    ),
    ProviderSpec(
        name="droid",
        display_name="Droid (Factory)",
        binaries=("droid",),
        aliases=("factory", "factory-droid"),
        modes=(("default", ()), ("plan", ("--auto", "low")), ("auto", ("--auto", "high"))),
        default_mode="default",
        pre_args=("exec",),
        prompt_flag=(),
        model_flag=("--model",),
        output_args=("--output-format", "json"),
        install_hint="npm install -g droid",
        experimental=True,
        capabilities=("headless", "json", "model"),
    ),
    ProviderSpec(
        name="openhands",
        display_name="OpenHands CLI",
        binaries=("openhands",),
        modes=(("default", ()), ("auto", ("--always-approve",))),
        default_mode="default",
        pre_args=("--headless",),
        prompt_flag=("-t",),
        model_flag=(),
        resume_flag=("--resume",),
        output_args=("--json",),
        install_hint="uv tool install openhands --python 3.12  (or https://install.openhands.dev/install.sh)",
        capabilities=("headless", "json", "resume"),
    ),
    ProviderSpec(
        name="grok",
        display_name="Grok CLI",
        binaries=("grok",),
        modes=(("default", ()),),
        default_mode="default",
        prompt_flag=("-p",),
        model_flag=("--model",),
        output_args=("--output-format", "streaming-json"),
        install_hint="npm install -g @xai-official/grok  (or https://x.ai/cli)",
        experimental=True,
        capabilities=("headless", "jsonl", "model"),
    ),
    ProviderSpec(
        name="mimo",
        display_name="MiMo Code",
        binaries=("mimo", "mimocode"),
        aliases=("mimo-code", "mimocode"),
        modes=(("default", ()), ("auto", ("--dangerously-skip-permissions",))),
        default_mode="default",
        pre_args=("run",),
        prompt_flag=(),
        model_flag=("--model",),
        resume_flag=("--session",),
        install_hint="Install MiMo Code: https://mimo.xiaomi.com/install  (or npm install -g @mimo-ai/cli)",
        experimental=True,
        capabilities=("headless", "resume", "model"),
    ),
    ProviderSpec(
        name="mock",
        display_name="Mock (tests)",
        binaries=(),
        headless_style="mock",
        modes=(
            ("default", ()),
            ("plan", ()),
            ("manual", ()),
            ("edits", ()),
            ("auto", ()),
        ),
        default_mode="default",
        capabilities=("headless", "test"),
    ),
)
PROVIDERS: dict[str, ProviderSpec] = {spec.name: spec for spec in _CORE_SPECS}
SUPPORTED_PROVIDERS: tuple[str, ...] = tuple(spec.name for spec in _CORE_SPECS)
_ALIASES: dict[str, str] = {}
for _spec in _CORE_SPECS:
    _ALIASES[_spec.name] = _spec.name
    for _alias in _spec.aliases:
        _ALIASES[_alias.lower()] = _spec.name

_CUSTOM_SPECS: dict[str, ProviderSpec] = {}
_CUSTOM_ALIASES: dict[str, str] = {}
_VERSION_CACHE: dict[str, str | None] = {}


def normalize_provider(provider: str) -> str:
    """Resolve aliases (``oh-my-pi``, ``kimi-code``, ...) to canonical names."""
    key = str(provider or "").strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    if key in _CUSTOM_ALIASES:
        return _CUSTOM_ALIASES[key]
    if key in _CUSTOM_SPECS:
        return key
    return key


def is_supported(provider: str) -> bool:
    canonical = normalize_provider(provider)
    return canonical in PROVIDERS or canonical in _CUSTOM_SPECS


def _spec(provider: str) -> ProviderSpec:
    canonical = normalize_provider(provider)
    spec = PROVIDERS.get(canonical) or _CUSTOM_SPECS.get(canonical)
    if spec is None:
        raise ValueError(f"Unsupported provider: {provider}")
    return spec


def get_spec(provider: str) -> ProviderSpec:
    return _spec(provider)


def list_provider_names(include_custom: bool = True) -> list[str]:
    names = list(SUPPORTED_PROVIDERS)
    if include_custom:
        names.extend(_CUSTOM_SPECS.keys())
    return names


def register_custom_provider(spec_dict: dict[str, Any]) -> ProviderSpec:
    """Register a user-defined CLI adapter from config (``custom_providers``)."""
    if not isinstance(spec_dict, dict):
        raise ValueError("custom provider must be an object")
    name = str(spec_dict.get("name") or "").strip().lower()
    if not name:
        raise ValueError("custom provider needs a 'name'")
    if name in PROVIDERS or name in _ALIASES or name in _CUSTOM_ALIASES:
        raise ValueError(f"custom provider name '{name}' collides with a built-in provider or alias")
    if name in _CUSTOM_SPECS:
        raise ValueError(f"custom provider '{name}' is already registered")
    def _string_list(value: Any, field: str) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value]
        raise ValueError(f"custom provider '{field}' must be a string or a list")

    raw_aliases = _string_list(spec_dict.get("aliases"), "aliases")
    clean_aliases: list[str] = []
    for raw_alias in raw_aliases:
        alias = str(raw_alias).strip().lower()
        if not alias:
            continue
        if alias in PROVIDERS or alias in _ALIASES or alias in _CUSTOM_ALIASES or alias in _CUSTOM_SPECS:
            raise ValueError(f"custom provider alias '{alias}' collides with an existing provider or alias")
        if alias == name:
            raise ValueError(f"custom provider alias '{alias}' duplicates its own name")
        clean_aliases.append(alias)
    raw_binaries = spec_dict.get("binaries")
    if raw_binaries:
        binaries = _string_list(raw_binaries, "binaries")
    else:
        binaries = [spec_dict["command"]] if spec_dict.get("command") else [name]
    raw_modes = spec_dict.get("modes") or {"default": []}
    modes: list[tuple[str, tuple[str, ...]]] = []
    if isinstance(raw_modes, dict):
        for mode, flags in raw_modes.items():
            if isinstance(flags, str):
                flags = shlex.split(flags, posix=(os.name != "nt"))
                flags = [f[1:-1] if len(f) >= 2 and f[0] == '"' and f[-1] == '"' else f for f in flags]
            else:
                flags = _string_list(flags, f"modes.{mode}")
            modes.append((str(mode), tuple(str(f) for f in flags)))
    elif isinstance(raw_modes, (list, tuple)):
        for mode in raw_modes:
            modes.append((str(mode), ()))
    else:
        raise ValueError("custom provider 'modes' must be an object or a list")
    if not any(mode == "default" for mode, _ in modes):
        modes.insert(0, ("default", ()))
    default_mode = str(spec_dict.get("default_mode") or "default")
    if default_mode not in [mode for mode, _ in modes]:
        default_mode = "default"

    def _tuple(key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
        val = spec_dict.get(key, default)
        if val is None:
            return ()
        if isinstance(val, str):
            return tuple(shlex.split(val)) if val.strip() else ()
        if isinstance(val, (list, tuple)):
            return tuple(str(v) for v in val)
        raise ValueError(f"custom provider '{key}' must be a string or a list")

    raw_session_dirs = spec_dict.get("session_dirs")
    session_dirs = tuple(
        str(d).strip() for d in _string_list(raw_session_dirs, "session_dirs") if str(d).strip()
    )

    spec = ProviderSpec(
        name=name,
        display_name=str(spec_dict.get("display_name") or name),
        binaries=tuple(str(b) for b in binaries),
        aliases=tuple(clean_aliases),
        headless_style="generic",
        modes=tuple(modes),
        default_mode=default_mode,
        prompt_flag=_tuple("prompt_flag", ("-p",)),
        model_flag=_tuple("model_flag", ("--model",)),
        effort_flag=_tuple("effort_flag") if spec_dict.get("effort_flag") is not None else None,
        resume_flag=_tuple("resume_flag") if spec_dict.get("resume_flag") is not None else None,
        pre_args=_tuple("pre_args"),
        output_args=_tuple("output_args"),
        post_args=_tuple("post_args"),
        install_hint=str(spec_dict.get("install_hint") or ""),
        session_dirs=session_dirs,
        experimental=bool(spec_dict.get("experimental", True)),
        capabilities=("headless", "custom"),
    )
    _CUSTOM_SPECS[name] = spec
    for alias in spec.aliases:
        _CUSTOM_ALIASES[alias] = name
    return spec


def clear_custom_providers() -> None:
    _CUSTOM_SPECS.clear()
    _CUSTOM_ALIASES.clear()


# Backwards-compatible module-level maps derived from the registry.
MODES: dict[str, tuple[str, ...]] = {
    name: tuple(mode for mode, _ in spec.modes) for name, spec in PROVIDERS.items()
}
DEFAULT_MODE: dict[str, str] = {
    name: spec.default_mode for name, spec in PROVIDERS.items()
}


def available_modes(provider: str) -> tuple[str, ...]:
    """Modes `provider` can be put in for a turn."""
    try:
        spec = _spec(provider)
    except ValueError:
        return ("default",)
    return tuple(mode for mode, _ in spec.modes)


def mode_flags(provider: str, mode: str) -> list[str]:
    """CLI flags that put `provider` in `mode` for one turn.

    Raises ValueError, naming the modes the provider does have, when it cannot
    express the mode.
    """
    canonical = normalize_provider(provider)
    spec = _spec(canonical)
    modes = tuple(m for m, _ in spec.modes)
    if mode not in modes:
        raise ValueError(
            f"{canonical} has no '{mode}' mode. Available: {', '.join(modes)}."
        )
    for m, flags in spec.modes:
        if m == mode:
            return list(flags)
    return []


def default_mode(provider: str) -> str:
    try:
        return _spec(provider).default_mode
    except ValueError:
        return "default"


def supports_resume(provider: str) -> bool:
    """True when the CLI can continue an earlier conversation.

    A provider without a resume flag starts every turn with a fresh context,
    so a swarm member on it cannot keep a continuous conversation.
    """
    try:
        spec = _spec(normalize_provider(provider))
    except ValueError:
        return False
    return bool(spec.resume_flag)


@dataclass(frozen=True)
class CommandSpec:
    """Resolved executable argv + optional stdin input for a CLI turn."""

    argv: list[str]
    stdin_text: str | None = None
    env: dict[str, str] | None = None


def _npm_bin_dir() -> Path | None:
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidate = Path(appdata) / "npm"
        if candidate.is_dir():
            return candidate
    home_npm = Path.home() / "AppData" / "Roaming" / "npm"
    return home_npm if home_npm.is_dir() else None


def _resolve_batch_shim(cmd_path: Path) -> list[str] | None:
    """Resolve an npm/cmd-shim .cmd/.bat wrapper to its direct node script or .exe.

    Running prompts through ``cmd.exe /c`` lets cmd metacharacters/quotes inject
    commands, so we never execute batch shims through a shell.
    """
    if os.name != "nt":
        return None
    try:
        text = cmd_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rels: list[str] = []
    for match in re.finditer(r"(?:%dp0%|%~dp0)\\([^\"\r\n]+)", text, re.IGNORECASE):
        rel = match.group(1).strip().strip('"')
        rel = re.split(r"\s+%\*", rel)[0].strip()
        if rel:
            rels.append(rel)
    for rel in rels:
        candidate = (cmd_path.parent / rel.replace("\\", "/")).resolve()
        if not candidate.is_file():
            continue
        suffix = candidate.suffix.lower()
        # npm shims often mention node.exe before the JS entry point; node.exe
        # is the interpreter, never the agent itself.
        if candidate.name.lower() == "node.exe":
            continue
        if suffix in (".js", ".mjs", ".cjs"):
            node = cmd_path.parent / "node.exe"
            node_path = str(node) if node.is_file() else shutil.which("node")
            if node_path:
                return [node_path, str(candidate)]
        if suffix in (".exe", ".com"):
            return [str(candidate)]
        try:
            head = candidate.read_bytes()[:160]
        except OSError:
            continue
        first_line = head.splitlines()[0].lower() if head else b""
        if head.startswith(b"#!") and b"node" in first_line:
            node = cmd_path.parent / "node.exe"
            node_path = str(node) if node.is_file() else shutil.which("node")
            if node_path:
                return [node_path, str(candidate)]
    return None


def _resolve_batch_or_raise(canonical: str, path_str: str) -> list[str]:
    resolved = _resolve_batch_shim(Path(path_str))
    if resolved:
        return resolved
    raise FileNotFoundError(
        f"CLI shim for '{canonical}' is a batch file that could not be resolved to a direct "
        f"executable safely: {path_str}. Point BABYSITTER_CLI_{canonical.upper().replace('-', '_')} "
        "at the underlying .exe/.js entry instead."
    )


def _env_cli_override(provider: str) -> list[str] | None:
    key = "BABYSITTER_CLI_" + provider.upper().replace("-", "_")
    val = os.environ.get(key)
    if not val:
        return None
    if os.name == "nt":
        parts = shlex.split(val, posix=False)
        parts = [p[1:-1] if len(p) >= 2 and p[0] == '"' and p[-1] == '"' else p for p in parts]
        if len(parts) == 1 and parts[0].lower().endswith((".cmd", ".bat")):
            return _resolve_batch_or_raise(provider, parts[0])
    else:
        parts = shlex.split(val)
    return parts or None


def _resolve_extra_binary_dir(canonical: str, spec: ProviderSpec) -> list[str] | None:
    """Find a CLI in provider-specific home directories (for example ~/.gemini/bin/agy)."""
    for rel_dir in spec.extra_binary_dirs:
        base = Path.home() / rel_dir
        for binary in spec.binaries:
            suffixes = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)
            for suffix in suffixes:
                candidate = base / (binary + suffix)
                if not candidate.is_file():
                    continue
                if os.name == "nt" and suffix in (".cmd", ".bat"):
                    return _resolve_batch_or_raise(canonical, str(candidate))
                if os.name == "nt" or os.access(candidate, os.X_OK):
                    return [str(candidate)]
    return None


def resolve_cli_prefix(provider: str) -> list[str]:
    """Return the native executable prefix for a provider, avoiding .ps1 issues."""
    canonical = normalize_provider(provider)
    if canonical == "mock":
        return [sys.executable]

    override = _env_cli_override(canonical)
    if override:
        return override

    spec = _spec(canonical)
    npm_dir = _npm_bin_dir()
    if npm_dir:
        for rel in spec.npm_candidates:
            candidate = npm_dir / "node_modules" / rel
            if not candidate.is_file():
                continue
            if candidate.suffix.lower() in (".js", ".mjs", ".cjs"):
                node_exe = npm_dir / "node.exe"
                if not node_exe.is_file():
                    found_node = shutil.which("node")
                    if found_node:
                        node_exe = Path(found_node)
                if node_exe.is_file():
                    return [str(node_exe), str(candidate)]
            else:
                return [str(candidate)]

    candidates = list(spec.binaries)
    if os.name == "nt":
        for binary in candidates:
            for suffix in (".cmd", ".exe", ".bat", ""):
                name = binary + suffix
                found = shutil.which(name)
                if not found and npm_dir:
                    cand = npm_dir / name
                    if cand.is_file():
                        found = str(cand)
                if found:
                    if found.lower().endswith((".cmd", ".bat")):
                        return _resolve_batch_or_raise(canonical, found)
                    return [found]
        extra = _resolve_extra_binary_dir(canonical, spec)
        if extra:
            return extra
        hint = f" Install it with: {spec.install_hint}" if spec.install_hint else ""
        raise FileNotFoundError(
            f"CLI executable for '{canonical}' not found on PATH.{hint}"
        )

    for binary in candidates:
        found = shutil.which(binary)
        if found:
            return [found]
    extra = _resolve_extra_binary_dir(canonical, spec)
    if extra:
        return extra
    hint = f" Install it with: {spec.install_hint}" if spec.install_hint else ""
    raise FileNotFoundError(
        f"CLI executable for '{canonical}' not found on PATH.{hint}"
    )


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
    env: dict[str, str] | None = None,
) -> CommandSpec:
    """Build the headless subprocess command for a provider turn in `mode`.

    `env` holds extra environment variables for the child process (a swarm
    member's token, for instance). They are merged over the daemon's own
    environment when the process is spawned.
    """
    canonical = normalize_provider(provider)
    prefix = resolve_cli_prefix(canonical)
    flags = mode_flags(canonical, mode)

    if canonical == "claude":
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
        return CommandSpec(argv=args, env=env)

    if canonical == "codex":
        # Exec-level options (-s, --approve-for-me, -c) must precede the
        # `resume` subcommand, and -s never goes with --approve-for-me.
        if external_session_id:
            args = [
                *prefix,
                "exec",
                *flags,
            ]
            if effort:
                args.extend(["-c", f'model_reasoning_effort="{effort}"'])
            args.extend([
                "resume",
                external_session_id,
                "--json",
                "--skip-git-repo-check",
            ])
            if model:
                args.extend(["-m", model])
            args.append(prompt)
            return CommandSpec(argv=args, env=env)
        args = [
            *prefix,
            "exec",
            *flags,
        ]
        if effort:
            args.extend(["-c", f'model_reasoning_effort="{effort}"'])
        args.extend([
            "--json",
            "-C",
            cwd,
            "--skip-git-repo-check",
        ])
        if model:
            args.extend(["-m", model])
        args.append(prompt)
        return CommandSpec(argv=args, env=env)

    if canonical == "opencode":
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
        return CommandSpec(argv=args, env=env)

    if canonical == "mock":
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
        return CommandSpec(argv=[*prefix, "-c", script, payload], env=env)

    spec = _spec(canonical)
    args = [*prefix]
    if spec.mode_flags_first:
        args.extend(flags)
    args.extend(spec.pre_args)
    if not spec.mode_flags_first:
        args.extend(flags)
    if model and spec.model_flag:
        args.extend([*spec.model_flag, model])
    if effort and spec.effort_flag:
        args.extend([*spec.effort_flag, effort])
    if external_session_id and spec.resume_flag:
        args.extend([*spec.resume_flag, external_session_id])
    args.extend(spec.output_args)
    args.extend(spec.post_args)
    if spec.prompt_flag:
        args.extend([*spec.prompt_flag, prompt])
    else:
        args.append(prompt)
    return CommandSpec(argv=args, env=env)


def parse_stream_line(provider: str, raw_line: str) -> dict[str, Any]:
    """Parse one stdout line from a headless CLI into a normalized event dict."""
    line = raw_line.strip()
    if not line:
        return {"kind": "empty", "category": "system", "text": "", "raw": raw_line}
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return {"kind": "text", "category": "assistant", "text": line, "raw": line}

    if not isinstance(obj, dict):
        return {"kind": "json", "category": "assistant", "text": line, "data": obj}

    session_id = (
        obj.get("session_id")
        or obj.get("sessionId")
        or obj.get("sessionID")
        or obj.get("thread_id")
        or obj.get("threadId")
        or obj.get("conversation_id")
    )
    if not session_id and isinstance(obj.get("payload"), dict):
        session_id = obj["payload"].get("session_id") or obj["payload"].get("id")
    if not session_id and isinstance(obj.get("message"), dict):
        session_id = obj["message"].get("session_id")
    if not session_id and isinstance(obj.get("session"), dict):
        session_id = obj["session"].get("id")

    text = _extract_text(obj)
    event_type = str(obj.get("type") or obj.get("event") or "json")
    tool = _extract_tool_event(obj)
    usage = _extract_usage_event(obj, event_type)
    return {
        "kind": event_type,
        "session_id": session_id,
        "text": text,
        "category": _category_for_event(event_type, tool, text),
        **({"tool": tool} if tool else {}),
        **({"usage": usage} if usage else {}),
        "data": obj,
    }


def _extract_text(obj: dict[str, Any], _depth: int = 0) -> str:
    """Best-effort extraction of human-readable assistant text from JSON events."""
    for key in ("result", "response", "reply", "text", "message_text", "content", "output"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list):
            parts: list[str] = []
            for block in val:
                if isinstance(block, str) and block.strip():
                    parts.append(block)
                elif isinstance(block, dict) and isinstance(block.get("text"), str):
                    parts.append(block["text"])
            if parts:
                return "\n".join(parts).strip()

    msg = obj.get("message")
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = []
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

    if _depth < 4:
        for key in ("payload", "data", "event"):
            nested_obj = obj.get(key)
            if isinstance(nested_obj, dict):
                nested = _extract_text(nested_obj, _depth + 1)
                if nested:
                    return nested

    return ""


def _tool_text(value: Any, limit: int = 240) -> str:
    """Compact one tool detail for a structured log event."""
    if isinstance(value, dict):
        for key in ("command", "cmd", "file_path", "filePath", "path", "pattern", "query", "url", "description"):
            if isinstance(value.get(key), str) and value[key].strip():
                value = value[key]
                break
        else:
            parts = [f"{k}={v}" for k, v in list(value.items())[:3] if isinstance(v, (str, int, float))]
            value = ", ".join(parts)
    text = str(value or "").strip().replace("\r", "")
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _extract_tool_event(obj: dict[str, Any]) -> dict[str, Any] | None:
    """Best-effort tool call/result metadata from a provider stream event."""
    msg = obj.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        for block in msg["content"]:
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "")
            if btype == "tool_use":
                args = block.get("input") if isinstance(block.get("input"), dict) else {}
                return {
                    "name": str(block.get("name") or "tool"),
                    "detail": _tool_text(args),
                }
            if btype == "tool_result":
                content = block.get("content")
                detail = _extract_text({"content": content}) if isinstance(content, list) else content
                return {
                    "name": str(block.get("tool_name") or block.get("name") or "tool result"),
                    "detail": _tool_text(detail),
                    "status": "error" if block.get("is_error") else "ok",
                }

    item = obj.get("item")
    if isinstance(item, dict):
        itype = str(item.get("type") or "").lower()
        is_tool = any(
            marker in itype
            for marker in ("command", "tool", "mcp", "file_change", "file-change", "web_search", "patch", "exec")
        )
        if is_tool:
            name = str(
                item.get("tool")
                or item.get("name")
                or ("command" if "command" in itype else "file change" if "file" in itype else itype or "tool")
            )
            detail = ""
            for key in ("command", "query", "path", "url"):
                if isinstance(item.get(key), str) and item[key].strip():
                    detail = item[key]
                    break
            if not detail and isinstance(item.get("changes"), list):
                paths = [
                    str(c.get("path") or c.get("file") or "")
                    for c in item["changes"]
                    if isinstance(c, dict)
                ]
                detail = ", ".join(p for p in paths if p)
            status = "ok"
            exit_code = item.get("exit_code")
            raw_status = str(item.get("status") or "").lower()
            if raw_status in ("failed", "error") or (exit_code not in (None, 0)):
                status = "error"
            elif raw_status in ("running", "in_progress", "pending"):
                status = "running"
            elif raw_status in ("", "completed", "success"):
                status = "ok"
            return {"name": name, "detail": _tool_text(detail), "status": status}

    for source in (
        obj.get("payload") if isinstance(obj.get("payload"), dict) else None,
        obj.get("part") if isinstance(obj.get("part"), dict) else None,
    ):
        if not isinstance(source, dict):
            continue
        stype = str(source.get("type") or "").lower()
        if "tool" in stype:
            name = str(source.get("tool") or source.get("name") or "tool")
            state_obj = source.get("state") if isinstance(source.get("state"), dict) else {}
            input_obj = source.get("input") if isinstance(source.get("input"), dict) else {}
            if not input_obj and isinstance(state_obj.get("input"), dict):
                input_obj = state_obj["input"]
            detail = ""
            for candidate in (input_obj, state_obj):
                for key in ("command", "cmd", "filePath", "file_path", "path", "query", "url"):
                    if isinstance(candidate.get(key), str) and candidate[key].strip():
                        detail = candidate[key]
                        break
                if detail:
                    break
            if not detail:
                raw = source.get("output") or state_obj.get("output") or source.get("text") or ""
                detail = raw if isinstance(raw, str) else ""
            raw_status = str(state_obj.get("status") or source.get("status") or "").lower()
            status = "ok"
            if raw_status in ("error", "failed") or source.get("is_error"):
                status = "error"
            elif raw_status in ("running", "pending", "in_progress"):
                status = "running"
            return {"name": name, "detail": _tool_text(detail), "status": status}

    return None


_USAGE_EVENT_HINTS = ("result", "turn.completed", "session.completed", "step_finish", "usage", "final")


def _normalize_usage(raw: Any) -> dict[str, Any] | None:
    """Normalize provider token usage/cost fields into one small dict."""
    if not isinstance(raw, dict):
        return None

    def num(*keys: str) -> int:
        for key in keys:
            val = raw.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return int(val)
        return 0

    cache = raw.get("cache") if isinstance(raw.get("cache"), dict) else {}
    inp = num("input_tokens", "inputTokens", "prompt_tokens", "promptTokens", "input")
    out = num("output_tokens", "outputTokens", "completion_tokens", "completionTokens", "output", "reasoning")
    cached_subset = num("cached_input_tokens", "cachedInputTokens")
    if cached_subset:
        # OpenAI/Codex prompt tokens include cached tokens; keep them separate
        # so the total is not double-counted.
        cr = cached_subset
        inp = max(0, inp - cached_subset)
    else:
        cr = num(
            "cache_read_input_tokens", "cache_read_tokens", "cacheReadInputTokens",
        )
        if not cr and isinstance(cache.get("read"), (int, float)):
            cr = int(cache["read"])
    cw = num("cache_creation_input_tokens", "cache_creation_tokens", "cacheWriteInputTokens")
    if not cw and isinstance(cache.get("write"), (int, float)):
        cw = int(cache["write"])
    total = inp + out + cr + cw
    if total <= 0:
        total = num("total_tokens", "totalTokens")
    if total <= 0:
        return None
    usage: dict[str, Any] = {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_tokens": cr,
        "cache_write_tokens": cw,
        "total_tokens": total,
    }
    for key in ("total_cost_usd", "cost_usd", "cost"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            usage["cost_usd"] = float(val)
            break
    return usage


def _extract_usage_event(obj: dict[str, Any], event_type: str) -> dict[str, Any] | None:
    """Best-effort usage/cost from a terminal provider event (no double counting)."""
    et = str(event_type or "").lower()
    terminal = (
        any(hint in et for hint in _USAGE_EVENT_HINTS)
        or "total_cost_usd" in obj
        or "cost_usd" in obj
    )
    if not terminal:
        return None
    candidates: list[tuple[Any, Any]] = []
    for key in ("usage", "token_usage", "tokens"):
        if isinstance(obj.get(key), dict):
            candidates.append((obj[key], obj.get("cost_usd", obj.get("total_cost_usd"))))
    for nested_key in ("payload", "data", "event", "message"):
        nested = obj.get(nested_key)
        if isinstance(nested, dict):
            for key in ("usage", "token_usage", "tokens"):
                if isinstance(nested.get(key), dict):
                    candidates.append((nested[key], nested.get("cost_usd", nested.get("total_cost_usd"))))
    part = obj.get("part")
    if isinstance(part, dict):
        for key in ("tokens", "usage", "token_usage"):
            if isinstance(part.get(key), dict):
                candidates.append((part[key], part.get("cost", part.get("cost_usd"))))
    top_cost = obj.get("total_cost_usd", obj.get("cost_usd"))
    for raw, local_cost in candidates:
        usage = _normalize_usage(raw)
        if not usage:
            continue
        if "cost_usd" not in usage:
            for source in (top_cost, local_cost):
                if isinstance(source, (int, float)) and not isinstance(source, bool) and source >= 0:
                    usage["cost_usd"] = float(source)
                    break
        return usage
    return None


def _category_for_event(kind: str, tool: dict[str, Any] | None, text: str) -> str:
    """Normalized event category used by the board's process view."""
    if tool:
        return "tool"
    key = str(kind or "").lower()
    if key == "prompt":
        return "prompt"
    if key == "stderr":
        return "stderr"
    if key in ("error", "failed", "failure") or key.endswith(".error") or key.endswith("_error"):
        return "error"
    if key in ("result", "final", "final_result") or key.endswith(".result") or key.endswith("_result"):
        return "result"
    if key in (
        "approval_paused", "approval_granted", "approval_denied",
        "approval_granted_no_resume", "mode_change_paused", "mode_changed",
        "mode_change_denied", "model_switched", "routing",
    ):
        return "gate"
    if key == "item.completed":
        return "assistant" if text else "system"
    if key in ("assistant", "text", "message", "agent_message", "assistant.message", "response", "reply"):
        return "assistant" if text else "system"
    if (
        key in ("system", "status", "thread.started", "turn.started", "turn.completed")
        or key.endswith(".started")
        or key.endswith(".completed")
        or key.endswith(".delta")
    ):
        return "system"
    return "assistant" if text else "system"


def _read_jsonl_summary(path: Path, max_head_lines: int = 8, tail_bytes: int = 16384) -> dict[str, Any]:
    """Read session metadata and preview from head and tail of a JSONL file."""
    session_id = path.stem
    session_id_found = False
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
                    payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                    explicit_id = (
                        obj.get("sessionId")
                        or obj.get("session_id")
                        or payload.get("session_id")
                    )
                    if explicit_id:
                        session_id = explicit_id
                        session_id_found = True
                    elif not session_id_found and payload.get("id"):
                        # Some stores (Codex) put the real session id in
                        # payload.id, but message ids must not overwrite it later.
                        session_id = payload.get("id")
                        session_id_found = True
                    cwd = obj.get("cwd") or payload.get("cwd") or cwd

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
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                if not cwd:
                    cwd = obj.get("cwd") or payload.get("cwd")
                txt = _extract_text(obj)
                if not txt and payload:
                    txt = _extract_text(payload)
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


def _discover_jsonl_dir(provider: str, root: Path, limit: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if not root.is_dir():
        return results
    candidates: list[tuple[float, Path]] = []
    try:
        for path in root.rglob("*.jsonl"):
            try:
                candidates.append((path.stat().st_mtime, path))
            except OSError:
                # A file that vanished mid-scan must not hide its siblings.
                continue
    except OSError:
        pass
    candidates.sort(key=lambda item: item[0], reverse=True)
    files = [path for _, path in candidates[:limit]]
    for fpath in files:
        info = _read_jsonl_summary(fpath)
        info["provider"] = provider
        results.append(info)
    return results


def discover_existing_sessions(
    provider_filter: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Discover existing agent sessions on this machine across providers."""
    results: list[dict[str, Any]] = []
    home = Path.home()
    filt = normalize_provider(provider_filter) if provider_filter and provider_filter != "all" else provider_filter

    specs = list(_CORE_SPECS) + list(_CUSTOM_SPECS.values())
    for spec in specs:
        if not spec.session_dirs or spec.name == "mock":
            continue
        if filt in (None, "", "all", spec.name):
            for rel in spec.session_dirs:
                rows = _discover_jsonl_dir(spec.name, home / rel, limit)
                if spec.name == "claude":
                    for row in rows:
                        if not row.get("cwd"):
                            row["cwd"] = Path(str(row["log_path"])).parent.name
                results.extend(rows)

    if filt in (None, "", "all", "opencode"):
        results.extend(_discover_opencode_sessions(limit=limit))

    # Deduplicate by provider+path (some providers share a directory).
    seen: set[tuple[str, str]] = set()
    unique: list[dict[str, Any]] = []
    for row in results:
        key = (
            str(row.get("provider")),
            str(row.get("log_path") or row.get("external_session_id") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)

    unique.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return unique[:limit]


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
        time_obj = row.get("time") if isinstance(row.get("time"), dict) else {}
        updated = row.get("updated") or time_obj.get("updated")
        if isinstance(updated, (int, float)):
            # OpenCode may report epoch milliseconds; normalize to ISO so it
            # sorts alongside the other providers' timestamps.
            seconds = updated / 1000.0 if updated > 1e11 else float(updated)
            try:
                updated = datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
            except (OverflowError, OSError, ValueError):
                updated = ""
        items.append(
            {
                "provider": "opencode",
                "external_session_id": row.get("id") or row.get("sessionID") or "",
                "cwd": row.get("directory") or row.get("cwd"),
                "updated_at": str(updated or ""),
                "preview": str(row.get("title") or "")[:200],
                "log_path": None,
            }
        )
    return items


def is_allowed_external_log_path(log_path: str) -> bool:
    """True when `log_path` resolves inside a known agent session store."""
    try:
        resolved = Path(log_path).expanduser().resolve()
        home = Path.home().resolve()
        roots: list[Path] = []
        for spec in [*_CORE_SPECS, *_CUSTOM_SPECS.values()]:
            for rel in spec.session_dirs:
                roots.append((home / rel).resolve())
        roots.extend(
            [
                (home / ".claude" / "projects").resolve(),
                (home / ".codex" / "sessions").resolve(),
            ]
        )
        for root in roots:
            try:
                resolved.relative_to(root)
                return resolved.is_file()
            except ValueError:
                continue
    except OSError:
        return False
    return False


def read_external_log_tail(log_path: str, tail: int = 40) -> list[dict[str, Any]]:
    """Read and parse the last `tail` JSONL records of an external session file."""
    path = Path(log_path)
    if not path.is_file():
        raise FileNotFoundError(f"External log file not found: {log_path}")
    if not is_allowed_external_log_path(str(path)):
        raise ValueError(
            "external_log_path must be inside a known agent session store (see babysitter_discover)."
        )
    try:
        size = path.stat().st_size
        with path.open("rb") as bfh:
            if size > 256 * 1024:
                bfh.seek(size - 256 * 1024)
                chunk = bfh.read().decode("utf-8", errors="replace")
                lines = chunk.splitlines()[1:]  # drop partial first line
            else:
                lines = bfh.read().decode("utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise FileNotFoundError(f"External log file could not be read: {log_path}") from exc
    count = max(1, min(int(tail), 5000))
    events: list[dict[str, Any]] = []
    for raw in lines[-count:]:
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


def provider_catalog(policy: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Fast, probe-free capability metadata for every provider (UI + tools)."""
    rows: list[dict[str, Any]] = []
    for spec in [*_CORE_SPECS, *_CUSTOM_SPECS.values()]:
        rows.append(
            {
                "name": spec.name,
                "display_name": spec.display_name,
                "aliases": list(spec.aliases),
                "modes": [mode for mode, _ in spec.modes],
                "default_mode": spec.default_mode,
                "mode_flags": {mode: list(flags) for mode, flags in spec.modes},
                "install_hint": spec.install_hint,
                "experimental": spec.experimental,
                "capabilities": list(spec.capabilities),
                "models": models.models_for_provider(spec.name, policy=policy),
            }
        )
    return rows


def _probe_version(prefix: list[str]) -> str | None:
    key = "\0".join(prefix)
    if key in _VERSION_CACHE:
        return _VERSION_CACHE[key]
    version: str | None = None
    try:
        proc = subprocess.run(
            [*prefix, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.5,
            check=False,
            **headless_spawn_kwargs(),
        )
        out = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        if proc.returncode == 0 and out:
            version = out.splitlines()[0][:120]
    except (OSError, subprocess.TimeoutExpired):
        version = None
    _VERSION_CACHE[key] = version
    return version


def provider_info(
    provider: str,
    probe: bool = True,
    policy: dict[str, Any] | None = None,
    discover: bool = False,
) -> dict[str, Any]:
    """Installed status, version, capabilities, modes, models, and detected backend."""
    canonical = normalize_provider(provider)
    try:
        spec = _spec(canonical)
    except ValueError:
        return {"provider": provider, "supported": False, "error": f"Unsupported provider: {provider}"}

    cli_path: list[str] | None = None
    error: str | None = None
    if canonical == "mock":
        cli_path = [sys.executable]
    else:
        try:
            cli_path = resolve_cli_prefix(canonical)
        except FileNotFoundError as exc:
            error = str(exc)

    version = _probe_version(cli_path) if (probe and cli_path) else None
    detection = models.detect_for_provider(canonical)
    return {
        "provider": canonical,
        "display_name": spec.display_name,
        "supported": True,
        "installed": cli_path is not None,
        "cli": cli_path[0] if cli_path else None,
        "version": version,
        "modes": [mode for mode, _ in spec.modes],
        "default_mode": spec.default_mode,
        "mode_flags": {mode: list(flags) for mode, flags in spec.modes},
        "capabilities": list(spec.capabilities),
        "install_hint": spec.install_hint,
        "experimental": spec.experimental,
        "detected_backend": detection["backend"],
        "detected_model": detection["detected_model"],
        "detection_source": detection["source"],
        "models": models.models_for_provider(canonical, policy=policy, discover=discover),
        "error": error,
    }


def _slim_provider_row(info: dict[str, Any]) -> dict[str, Any]:
    """Token-light provider row for the all-providers list."""
    models = info.get("models") if isinstance(info.get("models"), dict) else {}
    return {
        "provider": info.get("provider"),
        "display_name": info.get("display_name"),
        "installed": bool(info.get("installed")),
        "version": info.get("version"),
        "detected_backend": info.get("detected_backend"),
        "detected_model": info.get("detected_model"),
        "models": {"tiers": models.get("tiers") or {}},
    }


def list_providers(
    probe: bool = True,
    provider: str | None = None,
    policy: dict[str, Any] | None = None,
    discover: bool | None = None,
    detailed: bool | None = None,
) -> dict[str, Any]:
    """Summary of all supported providers, or one provider in detail.

    The all-providers list is slim by default; pass ``detailed=True`` (or
    ``probe=True``) for full metadata. With ``probe``/``discover`` enabled,
    Codex's live model catalog (``codex debug models``) is included in its
    models metadata. Passing ``provider`` always returns full details.
    """
    if discover is None:
        discover = probe
    if provider:
        info = provider_info(provider, probe=probe, policy=policy, discover=discover)
        return {
            "summary": f"{info.get('provider')}: {'installed' if info.get('installed') else 'not installed'}"
            + (f" ({info.get('version')})" if info.get("version") else ""),
            "provider": info,
        }
    infos = [provider_info(name, probe=probe, policy=policy, discover=discover) for name in list_provider_names()]
    installed = [i for i in infos if i.get("installed")]
    missing = [i for i in infos if not i.get("installed") and i.get("provider") != "mock"]
    summary = f"{len(infos)} provider(s) supported, {len(installed)} installed"
    if missing:
        summary += f"; missing: {', '.join(i['provider'] for i in missing[:8])}"
        if len(missing) > 8:
            summary += f" (+{len(missing) - 8} more)"
        summary += "; pass provider= for details"
    full = bool(probe) if detailed is None else bool(detailed)
    rows = infos if full else [_slim_provider_row(i) for i in infos]
    return {
        "summary": summary,
        "count": len(infos),
        "installed_count": len(installed),
        "providers": rows,
    }
