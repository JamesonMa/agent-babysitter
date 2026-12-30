"""Model detection and cost-aware routing policy for agent-babysitter.

Agents can be redirected behind the scenes (CC Switch, proxy base URLs, custom
settings). This module resolves what backend/model an agent is *actually*
using, then picks the cheapest model that fits the requested task tier:

1. DeepSeek backend -> ``deepseek-flash`` (DeepSeek V4.1 Flash).
2. MiniMax backend -> the cheapest Flash tier (``MiniMax-M3.1-Flash``).
3. Frontier intelligence -> handled by the director itself. If delegation is
   explicitly enabled (``frontier_delegate``), the worker uses its own
   backend's frontier model: MiniMax -> ``MiniMax-M4``, Anthropic ->
   ``claude-fable-5-2``, OpenAI -> ``gpt-6.3-astra``, DeepSeek ->
   ``deepseek-v4-pro``, etc. An explicit ``frontier_model`` policy value
   overrides that choice.

Verified against the installed CLIs and vendor docs (Dec 22, 2026):
- Claude Code 2.1.355: ``--model`` accepts the tier aliases ``haiku``, ``sonnet``,
  ``opus``, ``fable``, ``mythos`` or a full model id; aliases resolve through
  ``ANTHROPIC_DEFAULT_<ALIAS>_MODEL`` (settings.json env or shell). Current ids:
  ``claude-haiku-5-5``, ``claude-sonnet-5-6``, ``claude-opus-5-6``,
  ``claude-fable-5-2``, ``claude-mythos-5-2`` (same underlying model as Fable,
  fewer safety layers), plus the previous 5.5 ids. Opus/Sonnet 5.6 shipped
  Dec 21, 2026 at unchanged prices. ``ANTHROPIC_MODEL`` overrides the default.
- Codex: ``codex debug models`` renders the live model catalog. Codex 0.171
  visible slugs: gpt-6.2-sol, gpt-6.2-astra, gpt-6.1-terra, gpt-6.1-sol,
  gpt-6-astra, gpt-6-sol, gpt-6-luna, gpt-5.6-sol, gpt-5.6-terra, gpt-5.6-luna,
  gpt-5.5. GPT-6.3 Astra (``gpt-6.3-astra``, released Dec 11, 2026) is the
  current OpenAI frontier model and is available in Codex and the API.
  Models are selected via ``-m/--model``, config.toml ``model`` or profiles, and
  reasoning effort via ``-c model_reasoning_effort="<level>"``.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping

BACKENDS = (
    "anthropic",
    "openai",
    "deepseek",
    "minimax",
    "moonshot",
    "zhipu",
    "qwen",
    "google",
    "mimo",
    "xai",
    "openrouter",
    "local",
    "unknown",
)

TIERS = ("cheap", "standard", "frontier")

# Current model ids (December 2026). Keep these real: every id below is the
# exact string the vendor's API expects.
DEFAULT_CATALOG: dict[str, dict[str, str | None]] = {
    "anthropic": {"cheap": "claude-haiku-5-5", "standard": "claude-sonnet-5-6", "frontier": "claude-fable-5-2"},
    "openai": {"cheap": "gpt-6-luna", "standard": "gpt-6.2-sol", "frontier": "gpt-6.3-astra"},
    "deepseek": {"cheap": "deepseek-flash", "standard": "deepseek-flash", "frontier": "deepseek-v4-pro"},
    "minimax": {"cheap": "MiniMax-M3.1-Flash", "standard": "MiniMax-M3.1-Flash", "frontier": "MiniMax-M4"},
    "moonshot": {"cheap": "kimi-k3.1-pro", "standard": "kimi-k3.1-pro", "frontier": "kimi-k3.1-pro"},
    "zhipu": {"cheap": "glm-5.3-flash", "standard": "glm-5.3", "frontier": "glm-5.4"},
    "qwen": {"cheap": "qwen3.8-flash", "standard": "qwen3.7-plus", "frontier": "qwen4-max"},
    "google": {"cheap": "gemini-helium", "standard": "gemini-4-neon", "frontier": "gemini-4-carbon"},
    "mimo": {"cheap": "mimo-v2.6-flash", "standard": "mimo-v2.6-pro", "frontier": "mimo-v2.6-pro-ultraspeed"},
    "xai": {"cheap": "grok-4.3", "standard": "grok-4.6", "frontier": "grok-4.7"},
    "openrouter": {"cheap": None, "standard": None, "frontier": None},
    "local": {"cheap": None, "standard": None, "frontier": None},
    "unknown": {"cheap": None, "standard": None, "frontier": None},
}

DEFAULT_POLICY: dict[str, Any] = {
    "auto_route": True,
    "default_tier": "cheap",
    "frontier_delegate": False,
    # None = use the backend's own frontier model (MiniMax -> MiniMax-M4,
    # Anthropic -> claude-fable-5-2, OpenAI -> gpt-6.3-astra, ...).
    "frontier_model": None,
    "deepseek_model": "deepseek-flash",
    "minimax_model": "MiniMax-M3.1-Flash",
    "catalog": {},
}

# Known model ids per backend (the tier catalog above plus siblings currently
# served). Exposed on every provider in `babysitter_providers` and the board.
KNOWN_MODELS: dict[str, tuple[str, ...]] = {
    "anthropic": (
        "claude-opus-5-6", "claude-sonnet-5-6",
        "claude-mythos-5-2", "claude-fable-5-2", "claude-opus-5-5",
        "claude-sonnet-5-5", "claude-haiku-5-5",
        "claude-mythos-5-1", "claude-fable-5-1", "claude-mythos-5", "claude-fable-5",
        "claude-opus-5", "claude-sonnet-5", "claude-opus-4-8", "claude-opus-4-7",
        "claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5",
    ),
    "openai": (
        "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-sol",
        "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-sol",
        "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5",
    ),
    "deepseek": ("deepseek-flash", "deepseek-v4-pro"),
    "minimax": ("MiniMax-M4", "MiniMax-M4-Highspeed", "MiniMax-M3.1-Flash", "MiniMax-M3"),
    "moonshot": ("kimi-k3.2-flash", "kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3"),
    "zhipu": ("glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx", "glm-5v-turbo", "glm-5-turbo"),
    "qwen": ("qwen4-max", "qwen3.8-max", "qwen3.8-flash", "qwen3.7-plus", "qwen3.7-flash", "qwen3-coder-flash"),
    "google": ("gemini-helium", "gemini-4-neon", "gemini-4-carbon"),
    "mimo": ("mimo-v2.6-flash", "mimo-v2.6-pro", "mimo-v2.6-pro-ultraspeed", "mimo-auto"),
    "xai": (
        "grok-4.7", "grok-4.6", "grok-4.5", "grok-4.3",
        "grok-4.20-multi-agent-0309", "grok-4.20-0309-reasoning",
        "grok-4.20-0309-non-reasoning",
    ),
    "openrouter": ("openrouter/auto",),
    "local": ("local",),
    "unknown": (),
}

# Ordered: the most specific/authoritative fingerprints first.
_BACKEND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("deepseek", re.compile(r"deepseek", re.IGNORECASE)),
    ("minimax", re.compile(r"minimax|minimaxi", re.IGNORECASE)),
    ("moonshot", re.compile(r"moonshot|kimi", re.IGNORECASE)),
    ("zhipu", re.compile(r"zhipu|bigmodel|glm-|z\.ai", re.IGNORECASE)),
    ("qwen", re.compile(r"dashscope|qwen", re.IGNORECASE)),
    ("google", re.compile(r"generativelanguage|gemini", re.IGNORECASE)),
    ("mimo", re.compile(r"xiaomi|mimo-", re.IGNORECASE)),
    ("xai", re.compile(r"x\.ai|xai|grok-", re.IGNORECASE)),
    ("openrouter", re.compile(r"openrouter", re.IGNORECASE)),
    ("anthropic", re.compile(r"anthropic|claude", re.IGNORECASE)),
    ("openai", re.compile(r"openai|chatgpt|gpt-|o[134]-|codex", re.IGNORECASE)),
    ("local", re.compile(r"localhost|127\.0\.0\.1|ollama|lmstudio", re.IGNORECASE)),
)

_NATIVE_BACKEND: dict[str, str] = {
    "claude": "anthropic",
    "codex": "openai",
    "chatgpt": "openai",
    "kimi": "moonshot",
    "minimax": "minimax",
    "gemini": "google",
    "agy": "google",
    "qwen": "qwen",
    "copilot": "openai",
    "mimo": "mimo",
    "grok": "xai",
}

# Claude Code built-in tier aliases (current as of Claude Code 2.1.355).
CLAUDE_CODE_ALIASES: dict[str, str] = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-6",
    "opus": "claude-opus-5-6",
    "fable": "claude-fable-5-2",
    "mythos": "claude-mythos-5-2",
}

def fingerprint_backend(*hints: str | None) -> str:
    """Classify a collection of config strings/URLs/models into a backend name."""
    blob = " ".join(str(h) for h in hints if h)
    if not blob.strip():
        return "unknown"
    for backend, pattern in _BACKEND_PATTERNS:
        if pattern.search(blob):
            return backend
    return "unknown"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _extract_toml_values(text: str) -> dict[str, str]:
    """Small tolerant TOML-ish reader for the handful of keys we care about."""
    out: dict[str, str] = {}
    for key in ("model", "model_provider", "base_url", "env_key", "wire_api"):
        m = re.search(rf"(?m)^\s*{key}\s*=\s*[\"']([^\"']+)[\"']", text)
        if m:
            out[key] = m.group(1)
    # Also nested [model_providers.*] base_url entries.
    for m in re.finditer(r"(?m)^\s*base_url\s*=\s*[\"']([^\"']+)[\"']", text):
        out.setdefault("base_url", m.group(1))
    return out


def _iter_strings(value: Any, depth: int = 0) -> list[str]:
    if depth > 8:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        out: list[str] = []
        for k, v in value.items():
            if any(tok in str(k).lower() for tok in _SECRET_KEY_HINTS):
                continue
            out.extend(_iter_strings(v, depth + 1))
        return out
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(_iter_strings(item, depth + 1))
        return out
    return []


def _cc_switch_hints(provider: str, home: Path) -> list[str]:
    """Pull hints from a CC Switch config, preferring the active provider."""
    path = home / ".cc-switch" / "config.json"
    raw = _read_text(path)
    if not raw:
        return []
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(obj, dict):
        return _iter_strings(obj)[:30]

    app_names = {
        "claude": ("claude", "claude_code"),
        "claude-code": ("claude", "claude_code"),
        "codex": ("codex",),
        "chatgpt": ("codex", "openai", "chatgpt"),
        "kimi": ("kimi", "moonshot"),
        "minimax": ("minimax",),
        "gemini": ("gemini",),
    }.get(provider, (provider,))

    def _section_hints(section: Any) -> list[str]:
        hints: list[str] = []
        if not isinstance(section, dict):
            return _iter_strings(section)
        providers = section.get("providers")
        current = None
        for key in ("current", "currentProvider", "active", "selected"):
            val = section.get(key)
            if isinstance(val, str):
                current = val
                break
        selected: Any = None
        if isinstance(providers, dict):
            if current and current in providers:
                selected = providers[current]
            else:
                for val in providers.values():
                    if isinstance(val, dict) and (val.get("isCurrent") or val.get("current") or val.get("selected")):
                        selected = val
                        break
            if selected is None and current:
                selected = providers.get(current)
        elif isinstance(providers, list):
            for val in providers:
                if isinstance(val, dict) and (val.get("isCurrent") or val.get("current") or val.get("selected")):
                    selected = val
                    break
            if selected is None and current:
                for val in providers:
                    if isinstance(val, dict) and current in (val.get("id"), val.get("name")):
                        selected = val
                        break
        if selected is not None:
            hints.extend(_iter_strings(selected))
        else:
            hints.extend(_iter_strings(section))
        return hints

    hints: list[str] = []
    # Top-level current-provider keys, e.g. currentProviderClaude.
    for k, v in obj.items():
        if "current" in str(k).lower() and isinstance(v, str):
            hints.append(v)
    for app in app_names:
        if app in obj:
            hints.extend(_section_hints(obj[app]))
    if not hints:
        hints.extend(_iter_strings(obj))
    # Deduplicate, preserve order, keep it bounded.
    seen: set[str] = set()
    unique: list[str] = []
    for h in hints:
        if h and h not in seen:
            seen.add(h)
            unique.append(h)
    return unique[:40]


# CC Switch v4 stores providers in SQLite instead of config.json.
_CC_SWITCH_APP_TYPES: dict[str, tuple[str, ...]] = {
    "claude": ("claude",),
    "claude-code": ("claude",),
    "claude-desktop": ("claude-desktop",),
    "codex": ("codex",),
    "chatgpt": ("codex",),
    "kimi": ("kimi",),
    "kimi-code": ("kimi",),
    "minimax": ("minimax",),
    "gemini": ("gemini",),
    "agy": ("agy",),
    "antigravity": ("agy",),
    "grok": ("grokbuild",),
    "opencode": ("opencode",),
    "hermes": ("hermes",),
    "openclaw": ("openclaw",),
}

_SECRET_KEY_HINTS = ("key", "token", "secret", "password", "auth", "oauth", "credential")


def _looks_like_model_id(value: Any) -> bool:
    """True for plausible model ids; rejects URLs, env-var names, and prose."""
    if not isinstance(value, str):
        return False
    text = re.sub(r"\[[^\]]{1,12}\]$", "", value.strip()).strip()
    if not text or len(text) > 120:
        return False
    if "://" in text or text.startswith(("http:", "https:", "api.", "www.")):
        return False
    if re.fullmatch(r"[A-Z][A-Z0-9_]*", text):
        return False
    lower = text.lower()
    if any(tok in lower for tok in ("base_url", "api_key", "token", "secret", "password", "bearer")):
        return False
    if " " in text or not re.search(r"[a-zA-Z]", text):
        return False
    if lower.startswith("managed:") or lower in {
        "kimi", "kimi-code", "deepseek", "openai", "anthropic", "gemini", "google",
        "minimax", "moonshot", "zhipu", "qwen", "xai", "openrouter", "grok", "claude",
        "codex", "hermes", "openclaw", "opencode", "zai",
    }:
        return False
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", text):
        return False
    model_tokens = (
        "deepseek", "mini", "kimi", "glm", "qwen", "gpt", "codex", "claude", "gemini",
        "grok", "mimo", "sonnet", "opus", "haiku", "fable", "mythos", "llama", "mistral",
        "mixtral", "command-r", "o1", "o3", "o4",
    )
    if any(tok in lower for tok in model_tokens):
        return True
    if "_" in text:
        return False
    if "/" in text:
        return True
    # Short ids like k3.1-pro / k3 / phi-3: require a digit/dot/hyphen and
    # reject protocol phrases such as openai-completions.
    if re.search(r"[0-9.-]", text):
        return not any(junk in lower for junk in ("completions", "responses", "base-url", "baseurl"))
    return False


def _provider_config_hints(settings_config: Any) -> list[str]:
    """Model/URL strings from one CC Switch provider entry, skipping secrets."""
    if not isinstance(settings_config, dict):
        return []
    out: list[str] = []

    def visit(value: Any, depth: int = 0, models_ctx: bool = False) -> None:
        if depth > 5:
            return
        if isinstance(value, str):
            if "\n" in value:
                out.extend(_extract_toml_values(value).values())
                out.extend(_extract_yaml_hints(value)[1])
            elif value.strip() and len(value) < 300 and not re.fullmatch(r"[A-Z][A-Z0-9_]*", value.strip()):
                out.append(value.strip())
        elif isinstance(value, dict):
            for k2, v2 in value.items():
                if any(tok in str(k2).lower() for tok in _SECRET_KEY_HINTS):
                    continue
                key_lower = str(k2).lower()
                child_models = models_ctx or "model" in key_lower
                if child_models and isinstance(k2, str) and _looks_like_model_id(k2):
                    out.append(k2.strip())
                visit(v2, depth + 1, child_models)
        elif isinstance(value, list):
            for item in value[:25]:
                visit(item, depth + 1, models_ctx)

    for k, v in settings_config.items():
        if any(tok in str(k).lower() for tok in _SECRET_KEY_HINTS):
            continue
        visit(v, 0, "model" in str(k).lower())
    seen: set[str] = set()
    uniq: list[str] = []
    for h in out:
        if h and h not in seen:
            seen.add(h)
            uniq.append(h)
    return uniq[:60]


def _cc_switch_db_hints(provider: str, home: Path) -> list[str]:
    """Hints from CC Switch v4's database (~/.cc-switch/cc-switch.db)."""
    db_path = home / ".cc-switch" / "cc-switch.db"
    if not db_path.is_file():
        return []
    app_types = _CC_SWITCH_APP_TYPES.get(provider, (provider,))
    current_id: str | None = None
    settings_raw = _read_text(home / ".cc-switch" / "settings.json")
    if settings_raw:
        try:
            settings = json.loads(settings_raw)
            if isinstance(settings, dict):
                for app_type in app_types:
                    parts = app_type.replace("_", "-").split("-")
                    key = "currentProvider" + "".join(p.capitalize() for p in parts)
                    val = settings.get(key)
                    if isinstance(val, str) and val:
                        current_id = val
                        break
        except json.JSONDecodeError:
            pass
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.5)
    except sqlite3.Error:
        return []
    try:
        conn.row_factory = sqlite3.Row
        placeholders = ",".join("?" for _ in app_types)
        rows = conn.execute(
            f"SELECT id, settings_config, is_current, category FROM providers "
            f"WHERE app_type IN ({placeholders})",
            app_types,
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    if not rows:
        return []
    chosen = None
    if current_id:
        chosen = next((r for r in rows if r["id"] == current_id), None)
    if chosen is None:
        chosen = next((r for r in rows if r["is_current"]), None)
    if chosen is None:
        chosen = next((r for r in rows if r["category"] == "official"), None)
    if chosen is None and len(rows) == 1:
        chosen = rows[0]
    if chosen is None:
        return []
    try:
        settings_config = json.loads(chosen["settings_config"] or "{}")
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(settings_config, dict):
        return []
    model, _, models = _extract_config_fields(provider, settings_config)
    ordered: list[str] = []
    for candidate in (model, *models, *_provider_config_hints(settings_config)):
        if isinstance(candidate, str) and candidate and candidate not in ordered:
            ordered.append(candidate)
    return ordered[:60]


def _cc_switch(provider: str, home: Path) -> tuple[list[str], str | None]:
    """Hints + source label from CC Switch (legacy config.json, else v4 DB)."""
    hints = _cc_switch_hints(provider, home)
    if hints:
        return hints, "~/.cc-switch/config.json"
    hints = _cc_switch_db_hints(provider, home)
    if hints:
        return hints, "~/.cc-switch/cc-switch.db"
    return [], None


def _env_hints(provider: str, env: Mapping[str, str]) -> list[str]:
    keys: list[str] = []
    prefix = provider.upper().replace("-", "_")
    if provider in ("claude", "claude-code"):
        keys = [
            "ANTHROPIC_BASE_URL",
            "ANTHROPIC_MODEL",
            "ANTHROPIC_SMALL_FAST_MODEL",
            "ANTHROPIC_DEFAULT_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
            "ANTHROPIC_DEFAULT_FABLE_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME",
            "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME",
            "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME",
            "ANTHROPIC_DEFAULT_FABLE_MODEL_NAME",
            "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME",
            "CLAUDE_CODE_MODEL",
        ]
    elif provider in ("codex", "chatgpt"):
        keys = ["OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_API_BASE", "CODEX_MODEL"]
    else:
        keys = [f"{prefix}_BASE_URL", f"{prefix}_MODEL", f"{prefix}_API_BASE", f"{prefix}_MODEL_NAME"]
    hints: list[str] = []
    for key in keys:
        val = env.get(key)
        if val:
            hints.append(val)
    return hints


def _parse_codex_toml(raw: str) -> tuple[str | None, list[str]]:
    """Read Codex config.toml (top-level or active profile model/provider)."""
    try:
        import tomllib  # type: ignore

        cfg = tomllib.loads(raw)
    except Exception:
        return None, []
    if not isinstance(cfg, dict):
        return None, []
    hints: list[str] = []
    profile_name = cfg.get("profile") or cfg.get("profile_name")
    profile: dict[str, Any] = {}
    profiles = cfg.get("profiles")
    if isinstance(profile_name, str) and isinstance(profiles, dict):
        candidate = profiles.get(profile_name)
        if isinstance(candidate, dict):
            profile = candidate
    model = profile.get("model") or cfg.get("model")
    detected_model = str(model) if isinstance(model, str) and model.strip() else None
    provider_name = profile.get("model_provider") or cfg.get("model_provider")
    providers_cfg = cfg.get("model_providers")
    base_url = None
    if isinstance(provider_name, str) and isinstance(providers_cfg, dict):
        pcfg = providers_cfg.get(provider_name)
        if isinstance(pcfg, dict) and isinstance(pcfg.get("base_url"), str):
            base_url = pcfg["base_url"]
    if isinstance(cfg.get("base_url"), str):
        base_url = base_url or cfg["base_url"]
    for val in (detected_model, str(profile_name or ""), str(provider_name or ""), base_url):
        if val:
            hints.append(val)
    # Keep any top-level model-ish strings that affect backend fingerprinting.
    for key in ("model_reasoning_effort", "wire_api", "env_key"):
        val = profile.get(key) or cfg.get(key)
        if isinstance(val, str) and val:
            hints.append(val)
    return detected_model, hints


# Live per-agent config files read by each CLI. Adding an agent here makes its
# configured model/provider visible to detection, model metadata, and routing.
PROVIDER_CONFIG_FILES: dict[str, tuple[str, ...]] = {
    "opencode": (".config/opencode/opencode.json", ".opencode/opencode.json"),
    "kimi": (".kimi/config.toml", ".kimi/config.json", ".config/kimi/config.toml"),
    "minimax": (".minimax/config.json", ".minimax/config.toml", ".config/minimax/config.json"),
    "pi": (".pi/agent/settings.json", ".pi/agent/models.json", ".pi/settings.json"),
    "omp": (".omp/agent/settings.json", ".omp/config.yml", ".omp/agent/config.yml"),
    "hermes": (".hermes/config.yaml", ".hermes/config.yml", ".hermes/config.json"),
    "openclaw": (".openclaw/openclaw.json", ".openclaw/config.json"),
    "copilot": (".copilot/settings.json", ".copilot/config.json"),
    "cursor": (".cursor/cli-config.json", ".cursor/config.json", ".cursor/settings.json"),
    "agy": (".config/antigravity/config.json", ".antigravity/config.json"),
    "antigravity": (".config/antigravity/config.json",),
    "gemini": (".gemini/settings.json",),
    "qwen": (".qwen/settings.json",),
    "qoder": (".qoder/config.json", ".qoder/settings.json"),
    "codebuddy": (".codebuddy/settings.json", ".codebuddy/config.json"),
    "kilo": (".kilo/config.json", ".config/kilo/config.json"),
    "cline": (".cline/config.json", ".config/cline/config.json"),
    "continue": (".continue/config.yaml", ".continue/config.json"),
    "crush": (".config/crush/crush.json", ".crush/config.json"),
    "aider": (".aider.conf.yml", ".aider.conf.yaml", ".aider.conf.json"),
    "goose": (".config/goose/config.yaml", ".config/goose/config.yml"),
    "amp": (".config/amp/settings.json", ".amp/settings.json"),
    "droid": (".droid/config.json", ".config/droid/config.json"),
    "openhands": (".openhands/config.json", ".openhands/settings.json"),
    "grok": (".grok/config.toml",),
    "mimo": (".config/mimocode/mimocode.jsonc", ".config/mimocode/mimocode.json", ".mimocode/mimocode.json"),
}


def _strip_jsonc_text(text: str) -> str:
    """Remove // and /* */ comments and trailing commas outside strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    escape = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        if c == ",":
            # Drop a trailing comma only outside strings, even when a comment
            # sits between the comma and the closing bracket.
            j = i + 1
            while j < n:
                while j < n and text[j] in " \t\r\n":
                    j += 1
                if text.startswith("//", j):
                    while j < n and text[j] not in "\r\n":
                        j += 1
                    continue
                if text.startswith("/*", j):
                    j += 2
                    while j + 1 < n and not (text[j] == "*" and text[j + 1] == "/"):
                        j += 1
                    j = min(n, j + 2)
                    continue
                break
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _extract_yaml_hints(text: str) -> tuple[str | None, list[str], list[str]]:
    """Lightweight YAML scan for model/provider/base_url keys and model maps."""
    model: str | None = None
    hints: list[str] = []
    models: list[str] = []
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        m = re.match(r"^\s*(?:-\s*)?([^:#]+?):\s*(.*)$", line)
        if not m:
            continue
        key = m.group(1).strip().strip("'\"")
        val = m.group(2).strip().strip("'\"")
        kl = key.lower()
        if any(tok in kl for tok in ("api_key", "apikey", "token", "secret", "password", "authorization")):
            continue
        if kl in ("base_url", "baseurl", "api_base", "api_base_url", "endpoint") and val.startswith(("http://", "https://")):
            hints.append(val)
            continue
        if kl in ("provider", "model_provider", "api_provider") and val:
            hints.append(val)
            continue
        if kl.endswith("model") or kl in ("model", "default", "default_model", "model_name"):
            if val and not val.startswith(("{", "[", "-")):
                if _looks_like_model_id(val):
                    hints.append(val)
                    if model is None or kl == "model":
                        model = val
            continue
        if not val and indent >= 4 and _looks_like_model_id(key):
            if key not in models:
                models.append(key)
    return model, hints, models


def _extract_config_fields(provider: str, obj: Any) -> tuple[str | None, list[str], list[str]]:
    """Extract effective model, backend hints, and configured model ids from structured config."""
    model: str | None = None
    hints: list[str] = []
    models: list[str] = []

    def add_model(value: str) -> None:
        nonlocal model
        value = value.strip()
        if not _looks_like_model_id(value):
            return
        if value not in hints:
            hints.append(value)
        if model is None:
            model = value

    def add_known(value: str, provider_ctx: str | None = None) -> None:
        value = value.strip()
        if not _looks_like_model_id(value):
            return
        qualified = f"{provider_ctx}/{value}" if provider_ctx and "/" not in value else value
        for candidate in (qualified, value):
            if candidate not in models:
                models.append(candidate)

    def visit(value: Any, provider_ctx: str | None = None, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                kl = str(k).lower()
                if any(tok in kl for tok in ("api_key", "apikey", "token", "secret", "password", "bearer", "credential", "authorization")):
                    continue
                if (
                    kl in ("baseurl", "base_url", "apibase", "api_base", "api_base_url", "endpoint")
                    or kl.endswith(("_base_url", "_baseurl", "_api_base", "_api_base_url"))
                ):
                    if isinstance(v, str) and v.startswith(("http://", "https://")):
                        hints.append(v)
                    visit(v, provider_ctx, depth + 1)
                    continue
                if kl in ("provider", "provider_name", "model_provider", "api_provider"):
                    if isinstance(v, str) and v.strip():
                        hints.append(v.strip())
                    elif isinstance(v, dict):
                        for pname, pv in v.items():
                            visit(pv, str(pname), depth + 1)
                    continue
                if kl == "providers" and isinstance(v, dict):
                    for pname, pv in v.items():
                        visit(pv, str(pname), depth + 1)
                    continue
                if kl == "custom_providers" and isinstance(v, list):
                    for item in v:
                        if isinstance(item, dict):
                            pname = item.get("name") or item.get("id") or item.get("provider")
                            visit(item, str(pname) if pname else provider_ctx, depth + 1)
                    continue
                if (
                    kl in ("model", "default_model", "defaultmodel", "modelid", "model_id", "selectedmodel", "currentmodel")
                    or (kl.endswith("_model") and not kl.endswith("_model_name"))
                ):
                    if isinstance(v, str):
                        add_model(v)
                    elif isinstance(v, dict):
                        for pk in ("primary", "default", "id", "model", "name"):
                            pv = v.get(pk)
                            if isinstance(pv, str):
                                add_model(pv)
                        visit(v, provider_ctx, depth + 1)
                    continue
                if kl in ("models", "model_list", "model_catalog") or kl.endswith("models"):
                    if isinstance(v, dict):
                        if "providers" in v and isinstance(v.get("providers"), dict):
                            visit(v, provider_ctx, depth + 1)
                            continue
                        for mk, mv in v.items():
                            explicit = mv.get("model") if isinstance(mv, dict) else None
                            if isinstance(explicit, str) and _looks_like_model_id(explicit):
                                add_known(explicit, provider_ctx)
                            else:
                                add_known(str(mk), provider_ctx)
                            visit(mv, provider_ctx, depth + 1)
                        continue
                    if isinstance(v, list):
                        for item in v:
                            if isinstance(item, str):
                                add_known(item, provider_ctx)
                            elif isinstance(item, dict):
                                for ik in ("id", "model", "slug", "name"):
                                    iv = item.get(ik)
                                    if isinstance(iv, str):
                                        add_known(iv, provider_ctx)
                                visit(item, provider_ctx, depth + 1)
                        continue
                if "model" in kl and isinstance(v, str) and _looks_like_model_id(v):
                    add_known(v, provider_ctx)
                    visit(v, provider_ctx, depth + 1)
                    continue
                visit(v, provider_ctx, depth + 1)
        elif isinstance(value, list):
            for item in value[:50]:
                visit(item, provider_ctx, depth + 1)

    visit(obj)
    return model, hints, models


def _parse_config_file(provider: str, path: Path) -> tuple[str | None, list[str], list[str]] | None:
    """Parse one agent config file (JSON/JSONC/TOML/YAML) into model metadata."""
    raw = _read_text(path)
    if not raw.strip():
        return None
    suffix = path.suffix.lower()
    if suffix in (".json", ".jsonc"):
        try:
            obj = json.loads(_strip_jsonc_text(raw))
        except json.JSONDecodeError:
            return None
        if isinstance(obj, dict):
            return _extract_config_fields(provider, obj)
        return None
    if suffix == ".toml":
        try:
            import tomllib  # type: ignore

            obj = tomllib.loads(raw)
        except Exception:
            vals = _extract_toml_values(raw)
            return vals.get("model"), list(vals.values()), []
        if not isinstance(obj, dict):
            return None
        if provider == "grok":
            models_cfg = obj.get("models") if isinstance(obj.get("models"), dict) else {}
            default_alias = models_cfg.get("default")
            model_map = obj.get("model") if isinstance(obj.get("model"), dict) else {}
            entry = (
                model_map.get(default_alias)
                if isinstance(model_map, dict) and isinstance(default_alias, str)
                else None
            )
            entry = entry if isinstance(entry, dict) else {}
            effective = entry.get("model") or default_alias
            base_url = entry.get("base_url")
            hints: list[str] = []
            if isinstance(effective, str):
                hints.append(effective)
            if isinstance(base_url, str) and base_url.startswith(("http://", "https://")):
                hints.append(base_url)
            configured: list[str] = []
            for candidate in (default_alias, effective):
                if isinstance(candidate, str) and candidate and candidate not in configured:
                    configured.append(candidate)
            for alias, item in model_map.items():
                if isinstance(item, dict) and isinstance(item.get("model"), str):
                    if item["model"] not in configured:
                        configured.append(item["model"])
                if isinstance(alias, str) and alias not in configured:
                    configured.append(alias)
            return (effective if isinstance(effective, str) else None), hints, configured
        return _extract_config_fields(provider, obj)
    if suffix in (".yaml", ".yml"):
        return _extract_yaml_hints(raw)
    return None


def detect_for_provider(
    provider: str,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """Detect the effective backend and model an agent is configured to use."""
    env = os.environ if env is None else env
    home_path = Path.home() if home is None else Path(home)
    provider = (provider or "unknown").strip().lower()

    hints: list[str] = []
    sources: list[str] = []

    env_hints = _env_hints(provider, env)
    if env_hints:
        hints.extend(env_hints)
        sources.append("env")

    detected_model: str | None = None
    configured_models: list[str] = []
    config_hints: list[str] = []
    cc_hints: list[str] = []
    cc_sources: list[str] = []
    settings: dict[str, Any] = {}
    env_block: dict[str, Any] = {}

    def add_configured(value: Any) -> None:
        if not isinstance(value, str):
            return
        cleaned = re.sub(r"\[[^\]]{1,12}\]$", "", value).strip()
        if cleaned and _looks_like_model_id(cleaned) and cleaned not in configured_models:
            configured_models.append(cleaned)

    if provider in ("claude", "claude-code"):
        settings_path = home_path / ".claude" / "settings.json"
        raw = _read_text(settings_path)
        if raw:
            try:
                loaded = json.loads(_strip_jsonc_text(raw))
                if isinstance(loaded, dict):
                    settings = loaded
                    env_block = settings.get("env") if isinstance(settings.get("env"), dict) else {}
                    for key, val in env_block.items():
                        if any(sec in key.lower() for sec in _SECRET_KEY_HINTS):
                            continue
                        if isinstance(val, str) and any(
                            token in key.upper() for token in ("MODEL", "BASE_URL", "ANTHROPIC")
                        ):
                            config_hints.append(val)
                    for key in ("model", "defaultModel"):
                        if isinstance(settings.get(key), str):
                            detected_model = settings[key]
                    if isinstance(env_block.get("ANTHROPIC_MODEL"), str):
                        detected_model = env_block["ANTHROPIC_MODEL"]
            except json.JSONDecodeError:
                config_hints.append(raw[:2000])
            if config_hints or detected_model:
                sources.append("~/.claude/settings.json")
            for key, val in env_block.items():
                if isinstance(val, str) and (
                    key.upper().endswith("_MODEL") or key.upper() in ("ANTHROPIC_MODEL", "CLAUDE_CODE_MODEL", "ANTHROPIC_SMALL_FAST_MODEL")
                ):
                    add_configured(val)
            model_settings = settings.get("modelSettings")
            if isinstance(model_settings, dict):
                for key in model_settings.keys():
                    add_configured(str(key))
            add_configured(detected_model)
        cc, cc_source = _cc_switch(provider, home_path)
        if cc:
            cc_hints.extend(cc)
            cc_sources.append(cc_source)
    elif provider in ("codex", "chatgpt"):
        codex_cfg = home_path / ".codex" / "config.toml"
        raw = _read_text(codex_cfg)
        if raw:
            parsed_model, parsed_hints = _parse_codex_toml(raw)
            if parsed_model or parsed_hints:
                config_hints.extend(parsed_hints)
                detected_model = parsed_model or detected_model
                sources.append("~/.codex/config.toml")
            else:
                vals = _extract_toml_values(raw)
                config_hints.extend(vals.values())
                detected_model = vals.get("model") or detected_model
                if vals:
                    sources.append("~/.codex/config.toml")
            for match in re.findall(r'(?m)^\s*model\s*=\s*["\']([^"\']+)["\']', raw):
                add_configured(match)
            add_configured(detected_model)
        cc, cc_source = _cc_switch(provider, home_path)
        if cc:
            cc_hints.extend(cc)
            cc_sources.append(cc_source)
    else:
        # Uniform live-config reading for every agent: known config paths
        # (JSON/JSONC/TOML/YAML), then legacy ~/.<provider>/config.* fallbacks.
        rel_paths = list(PROVIDER_CONFIG_FILES.get(provider, ()))
        for rel in (f".{provider}/config.json", f".{provider}/config.toml", f".{provider}/settings.json"):
            if rel not in rel_paths:
                rel_paths.append(rel)
        for rel in rel_paths:
            path = home_path / rel
            if not path.is_file():
                continue
            parsed = _parse_config_file(provider, path)
            if parsed is None:
                continue
            model, file_hints, file_models = parsed
            config_hints.extend(file_hints)
            if model and not detected_model:
                detected_model = model
            add_configured(model)
            for m in file_models:
                add_configured(m)
            sources.append(f"~/{rel}")
        cc, cc_source = _cc_switch(provider, home_path)
        if cc:
            cc_hints.extend(cc)
            cc_sources.append(cc_source)

    # Env var model wins as the detected model when set (provider's own keys only).
    prefix = provider.upper().replace("-", "_")
    if provider in ("claude", "claude-code"):
        model_env_keys = ("ANTHROPIC_MODEL", "CLAUDE_CODE_MODEL", "ANTHROPIC_DEFAULT_MODEL")
    elif provider in ("codex", "chatgpt"):
        model_env_keys = ("OPENAI_MODEL", "CODEX_MODEL")
    else:
        model_env_keys = (f"{prefix}_MODEL", f"{prefix}_MODEL_NAME")
    for key in model_env_keys:
        if env.get(key):
            detected_model = env[key]
            break

    # Claude Code model aliases: haiku/sonnet/opus/fable/mythos resolve through
    # ANTHROPIC_DEFAULT_<ALIAS>_MODEL (settings.json env or shell env), then the
    # built-in current mapping.
    if provider in ("claude", "claude-code") and isinstance(detected_model, str):
        alias = detected_model.strip().lower()
        if alias in CLAUDE_CODE_ALIASES:
            alias_key = f"ANTHROPIC_DEFAULT_{alias.upper()}_MODEL"
            mapped = env.get(alias_key) or (env_block.get(alias_key) if isinstance(env_block, dict) else None)
            if isinstance(mapped, str) and mapped.strip():
                detected_model = mapped.strip()
            else:
                detected_model = CLAUDE_CODE_ALIASES[alias]

    # The live config files are the source of truth for what the CLI will read.
    # CC Switch hints fill in when the files say nothing — or when the files
    # point at the CC Switch local proxy (backend "local"), whose database
    # knows the real upstream.
    all_hints = hints + config_hints
    backend = fingerprint_backend(*all_hints)
    cc_used = False
    if cc_hints and backend in ("unknown", "local"):
        cc_backend = fingerprint_backend(*cc_hints)
        if cc_backend != "unknown":
            backend = cc_backend
            all_hints = all_hints + cc_hints
            sources.extend(cc_sources)
            cc_used = True
    if backend == "unknown":
        backend = _NATIVE_BACKEND.get(provider) or (
            provider if provider in BACKENDS and provider != "unknown" else "unknown"
        )
    if cc_hints and (cc_used or not config_hints):
        added = 0
        for hint in cc_hints:
            # CC Switch namespaced keys (group/model) duplicate the plain
            # model value already extracted; skip them without hardcoding
            # any particular gateway or provider name.
            if "/" in hint and hint.rsplit("/", 1)[-1] in configured_models:
                continue
            if _looks_like_model_id(hint):
                add_configured(hint)
                added += 1
                if added >= 16:
                    break

    def pick_model(candidate_hints: list[str]) -> str | None:
        for hint in candidate_hints:
            if not _looks_like_model_id(hint):
                continue
            lower = hint.lower()
            if "://" in hint or lower.startswith(("http:", "https:", "api.", "www.")):
                continue
            if any(pat in lower for pat in ("deepseek", "minimax", "kimi", "glm-", "qwen", "gpt-", "claude", "gemini", "mimo-", "grok-")):
                return hint.strip()
        return None

    if detected_model is None and cc_hints and (cc_used or not config_hints):
        detected_model = pick_model(cc_hints)
    if detected_model is None:
        detected_model = pick_model(all_hints)

    # Claude Code writes extended-context suffixes like "deepseek-flash[1M]";
    # the API model id itself is the bare name.
    if isinstance(detected_model, str):
        detected_model = re.sub(r"\[[^\]]{1,12}\]$", "", detected_model).strip() or detected_model
    add_configured(detected_model)

    return {
        "provider": provider,
        "backend": backend,
        "detected_model": detected_model,
        "configured_models": configured_models,
        "source": ", ".join(dict.fromkeys(sources)) or "default",
        "hints": all_hints[:20],
    }


def merged_policy(policy: Mapping[str, Any] | None) -> dict[str, Any]:
    merged = dict(DEFAULT_POLICY)
    if policy:
        merged.update(policy)
    # Merge nested catalog without mutating defaults.
    catalog = dict(DEFAULT_CATALOG)
    custom_catalog = merged.get("catalog") or {}
    if isinstance(custom_catalog, dict):
        for backend, entries in custom_catalog.items():
            base = dict(catalog.get(backend) or {})
            if isinstance(entries, dict):
                base.update(entries)
            catalog[backend] = base
    merged["catalog"] = catalog
    return merged


def validate_policy(policy: Mapping[str, Any] | None) -> dict[str, Any]:
    """Type-check a model policy mapping; raise ValueError on bad values."""
    if policy is None:
        return {}
    if not isinstance(policy, Mapping):
        raise ValueError("model_policy must be an object.")
    clean = dict(policy)
    for key in ("auto_route", "frontier_delegate"):
        if key in clean and not isinstance(clean[key], bool):
            raise ValueError(f"model_policy.{key} must be a boolean.")
    for key in ("default_tier", "deepseek_model", "minimax_model"):
        if key in clean and (not isinstance(clean[key], str) or not clean[key].strip()):
            raise ValueError(f"model_policy.{key} must be a non-empty string.")
    if "frontier_model" in clean and clean["frontier_model"] is not None:
        if not isinstance(clean["frontier_model"], str) or not clean["frontier_model"].strip():
            raise ValueError("model_policy.frontier_model must be a non-empty string or null.")
    if "default_tier" in clean and clean["default_tier"] not in TIERS:
        raise ValueError(f"model_policy.default_tier must be one of {', '.join(TIERS)}.")
    catalog = clean.get("catalog")
    if catalog is not None:
        if not isinstance(catalog, dict):
            raise ValueError("model_policy.catalog must be an object.")
        for backend, entries in catalog.items():
            if not isinstance(entries, dict):
                raise ValueError(f"model_policy.catalog.{backend} must be an object.")
            for tier, model_id in entries.items():
                if not isinstance(model_id, str) or not model_id.strip():
                    raise ValueError(
                        f"model_policy.catalog.{backend}.{tier} must be a non-empty string."
                    )
    return clean


def resolve_model(
    provider: str,
    tier: str | None = None,
    explicit_model: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve the concrete model for a task tier, applying the cost rules."""
    pol = merged_policy(policy)
    effective_tier = str(tier or pol.get("default_tier") or "cheap").strip().lower()
    if effective_tier not in TIERS:
        raise ValueError(f"tier must be one of {', '.join(TIERS)}.")
    tier = effective_tier
    detection = detect_for_provider(provider, env=env, home=home)
    backend = detection["backend"]

    if explicit_model:
        return {
            "provider": provider,
            "backend": backend,
            "detected_model": detection["detected_model"],
            "source": detection["source"],
            "tier": tier,
            "model": explicit_model,
            "owner": "worker",
            "rule": "explicit_model",
            "reason": "Explicit model requested by the caller; routing rules bypassed.",
        }

    if tier == "frontier":
        catalog = pol.get("catalog") or DEFAULT_CATALOG
        backend_frontier = (catalog.get(backend) or {}).get("frontier")
        delegate_model = pol.get("frontier_model") or backend_frontier
        if pol.get("frontier_delegate") and delegate_model:
            return {
                "provider": provider,
                "backend": backend,
                "detected_model": detection["detected_model"],
                "source": detection["source"],
                "tier": tier,
                "model": str(delegate_model),
                "owner": "worker",
                "rule": "frontier_delegate",
                "reason": (
                    "Frontier work delegated to the worker's own backend frontier model "
                    f"({delegate_model}); set model_policy.frontier_model to override."
                ),
            }
        if pol.get("frontier_delegate"):
            reason = (
                "Frontier intelligence stays with the director: this backend has no "
                "frontier model in the catalog. Pass an explicit model or set "
                "model_policy.frontier_model."
            )
        else:
            hint = (
                f" (on {backend} that is {backend_frontier})"
                if backend_frontier
                else ""
            )
            reason = (
                "Frontier intelligence should be handled by the director itself. "
                "Set model_policy.frontier_delegate=true to let workers use their own "
                f"backend's frontier model{hint}, or pass an explicit model."
            )
        return {
            "provider": provider,
            "backend": backend,
            "detected_model": detection["detected_model"],
            "source": detection["source"],
            "tier": tier,
            "model": None,
            "owner": "director",
            "rule": "frontier_director",
            "reason": reason,
        }

    if backend == "deepseek":
        model = str(pol.get("deepseek_model") or "deepseek-flash")
        return {
            "provider": provider,
            "backend": backend,
            "detected_model": detection["detected_model"],
            "source": detection["source"],
            "tier": tier,
            "model": model,
            "owner": "worker",
            "rule": "deepseek_flash",
            "reason": "DeepSeek backend detected: use DeepSeek Flash for workers.",
        }

    if backend == "minimax":
        model = str(pol.get("minimax_model") or "MiniMax-M3.1-Flash")
        return {
            "provider": provider,
            "backend": backend,
            "detected_model": detection["detected_model"],
            "source": detection["source"],
            "tier": tier,
            "model": model,
            "owner": "worker",
            "rule": "minimax_cheapest_flash",
            "reason": "MiniMax backend detected: use the cheapest Flash tier (MiniMax-M3.1-Flash).",
        }

    catalog = pol.get("catalog") or DEFAULT_CATALOG
    entries = catalog.get(backend) or {}
    model = entries.get(tier) or entries.get("cheap")
    return {
        "provider": provider,
        "backend": backend,
        "detected_model": detection["detected_model"],
        "source": detection["source"],
        "tier": tier,
        "model": model,
        "owner": "worker",
        "rule": f"catalog_{backend}_{tier}",
        "reason": f"Default {tier} model for the {backend} backend.",
    }


def all_known_models(policy: Mapping[str, Any] | None = None) -> list[str]:
    """Union of known model ids across every backend (for multi-provider CLIs)."""
    pol = merged_policy(policy)
    catalog = pol.get("catalog") or DEFAULT_CATALOG
    seen: set[str] = set()
    ordered: list[str] = []
    for backend in BACKENDS:
        for model in KNOWN_MODELS.get(backend, ()):
            if model not in seen:
                seen.add(model)
                ordered.append(model)
        for model in (catalog.get(backend) or {}).values():
            if model and model not in seen:
                seen.add(model)
                ordered.append(str(model))
    return ordered


def models_for_backend(
    backend: str,
    policy: Mapping[str, Any] | None = None,
    detected_model: str | None = None,
) -> dict[str, Any]:
    """Tier model map + known model ids for one backend under the active policy."""
    pol = merged_policy(policy)
    catalog = pol.get("catalog") or DEFAULT_CATALOG
    entries = catalog.get(backend) or {}
    tiers: dict[str, str | None] = {}
    for tier in ("cheap", "standard"):
        if backend == "deepseek":
            model: str | None = str(pol.get("deepseek_model") or "deepseek-flash")
        elif backend == "minimax":
            model = str(pol.get("minimax_model") or "MiniMax-M3.1-Flash")
        else:
            model = entries.get(tier) or entries.get("cheap")
        tiers[tier] = model
    delegate = bool(pol.get("frontier_delegate"))
    frontier_model = pol.get("frontier_model") or entries.get("frontier")
    frontier_model = str(frontier_model) if frontier_model else None
    tiers["frontier"] = frontier_model if delegate else None
    known: list[str] = list(KNOWN_MODELS.get(backend, ()))
    if backend in ("deepseek", "minimax"):
        # Policy-selected model first so overrides show up in known.
        preferred = tiers["cheap"]
        if preferred and preferred not in known:
            known.insert(0, preferred)
    for model in entries.values():
        if model and model not in known:
            known.append(str(model))
    return {
        "backend": backend,
        "tiers": tiers,
        "known": known,
        "detected_model": detected_model,
        "frontier": {
            "owner": "worker" if (delegate and frontier_model) else "director",
            "delegate_model": frontier_model,
        },
    }


_CLI_MODEL_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CLI_MODEL_TTL_SECONDS = 300.0


def discover_cli_models(
    provider: str = "codex",
    force: bool = False,
    timeout: float = 8.0,
) -> list[dict[str, Any]]:
    """Ask a CLI for its live model catalog (currently Codex: ``debug models``).

    Read-only local command, cached for 5 minutes. Never raises; returns [] when
    the CLI is missing, disabled, or returns unexpected output.
    """
    canonical = (provider or "").strip().lower()
    if canonical == "chatgpt":
        canonical = "codex"
    if canonical != "codex":
        return []
    if os.environ.get("BABYSITTER_DISABLE_MODEL_DISCOVERY", "").strip().lower() in ("1", "true", "yes"):
        return []
    try:
        import providers as _providers  # local import avoids a cycle

        prefix = _providers.resolve_cli_prefix(canonical)
    except Exception:
        return []
    key = "\0".join(prefix)
    now = time.time()
    cached = _CLI_MODEL_CACHE.get(key)
    if cached and not force and now - cached[0] < _CLI_MODEL_TTL_SECONDS:
        return cached[1]
    try:
        import providers as _providers  # local import avoids a cycle

        proc = subprocess.run(
            [*prefix, "debug", "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **(_providers.headless_spawn_kwargs() if hasattr(_providers, "headless_spawn_kwargs") else {}),
        )
    except Exception:
        _CLI_MODEL_CACHE[key] = (now, [])
        return []
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        _CLI_MODEL_CACHE[key] = (now, [])
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        _CLI_MODEL_CACHE[key] = (now, [])
        return []
    rows = parsed.get("models") if isinstance(parsed, dict) else parsed
    models: list[dict[str, Any]] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("slug"), str):
                continue
            levels = row.get("supported_reasoning_levels")
            efforts = [
                lv.get("effort") for lv in levels
                if isinstance(lv, dict) and isinstance(lv.get("effort"), str)
            ] if isinstance(levels, list) else []
            models.append(
                {
                    "slug": row["slug"],
                    "display_name": row.get("display_name") or row["slug"],
                    "description": row.get("description") or "",
                    "priority": row.get("priority"),
                    "visibility": row.get("visibility") or "list",
                    "default_reasoning_level": row.get("default_reasoning_level"),
                    "supported_reasoning_levels": efforts,
                }
            )
    _CLI_MODEL_CACHE[key] = (now, models)
    return models


def models_for_provider(
    provider: str,
    policy: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
    discover: bool = False,
    force_discover: bool = False,
) -> dict[str, Any]:
    """Models metadata for a provider: tier choices, known list, detected model."""
    detection = detect_for_provider(provider, env=env, home=home)
    info = models_for_backend(
        detection["backend"], policy=policy, detected_model=detection["detected_model"]
    )
    info["source"] = detection["source"]
    configured = list(detection.get("configured_models") or [])
    if configured:
        info["configured_models"] = configured
        for model in reversed(configured):
            if model not in info["known"]:
                info["known"] = [model, *info["known"]]
    canonical = (provider or "").strip().lower()
    if canonical in ("claude", "claude-code"):
        info["aliases"] = dict(CLAUDE_CODE_ALIASES)
    # Even when an agent is redirected to another backend (e.g. Claude Code
    # pointing at DeepSeek via settings.json, or Grok mapped to a gateway
    # model), keep the agent's own native model ids in `known` so every model
    # the CLI accepts stays selectable through explicit `model`.
    native_backend = _NATIVE_BACKEND.get("claude" if canonical == "claude-code" else canonical)
    if native_backend and native_backend != detection["backend"]:
        for model in KNOWN_MODELS.get(native_backend, ()):
            if model not in info["known"]:
                info["known"] = [*info["known"], model]
    if discover and canonical in ("codex", "chatgpt") and detection["backend"] == "openai":
        live = discover_cli_models("codex", force=force_discover)
        if live:
            visible = sorted(
                [
                    m for m in live
                    if m.get("slug") and m.get("visibility", "list") == "list"
                ],
                key=lambda m: (
                    m.get("priority") if isinstance(m.get("priority"), int) else 9999,
                    str(m.get("slug")),
                ),
            )
            if visible:
                slugs = [str(m["slug"]) for m in visible]
                for model in configured:
                    if model not in slugs:
                        slugs.append(model)
                info["known"] = slugs
                explicit = None
                if isinstance(policy, Mapping):
                    cat = policy.get("catalog")
                    if isinstance(cat, Mapping):
                        explicit = cat.get("openai")
                if not isinstance(explicit, Mapping):
                    cheap = info["tiers"].get("cheap")
                    if not cheap or cheap not in slugs:
                        cheap = next((s for s in slugs if "luna" in s.lower()), info["tiers"].get("cheap"))
                    standard = info["tiers"].get("standard")
                    if not standard or standard not in slugs:
                        standard = slugs[0] if slugs else None
                    frontier = info["tiers"].get("frontier")
                    if not frontier or frontier not in slugs:
                        frontier = next((s for s in slugs if "astra" in s.lower()), None)
                    info["tiers"] = {"cheap": cheap, "standard": standard, "frontier": frontier}
                    info["tier_source"] = "live_catalog"
                info["discovered"] = {
                    "source": "codex debug models",
                    "models": [
                        {
                            "slug": m["slug"],
                            "display_name": m.get("display_name"),
                            "priority": m.get("priority"),
                            "visibility": m.get("visibility"),
                            "description": m.get("description"),
                            "default_reasoning_level": m.get("default_reasoning_level"),
                            "supported_reasoning_levels": m.get("supported_reasoning_levels", []),
                        }
                        for m in sorted(
                            live,
                            key=lambda m: (
                                m.get("priority") if isinstance(m.get("priority"), int) else 9999,
                                str(m.get("slug")),
                            ),
                        )
                    ],
                }
    if detection["backend"] == "unknown":
        # Multi-provider CLIs (OpenCode, Qoder, Kilo, ...) pick models from
        # their own config; show the union catalogue so the user still sees
        # what the router can target.
        info["configured"] = True
        if not info["known"]:
            info["known"] = all_known_models(policy)
    return info


def detect_all(
    providers: list[str] | tuple[str, ...] | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> dict[str, dict[str, Any]]:
    names = list(providers or ("claude", "codex", "opencode", "kimi", "minimax", "pi", "hermes", "openclaw", "copilot", "cursor", "antigravity", "gemini", "qwen", "aider"))
    return {name: detect_for_provider(name, env=env, home=home) for name in names}
