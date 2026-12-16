"""Model detection and cost-aware routing policy for agent-babysitter.

Agents can be redirected behind the scenes (CC Switch, proxy base URLs, custom
settings). This module resolves what backend/model an agent is *actually*
using, then picks the cheapest model that fits the requested task tier:

1. DeepSeek backend -> ``deepseek-flash``.
2. MiniMax backend -> the cheapest Flash tier (``m3.1-flash``).
3. Frontier intelligence -> handled by the director itself; if delegation is
   explicitly allowed, it falls back to ``m4`` instead of burning frontier
   tokens on routine workers.
"""

from __future__ import annotations

import json
import os
import re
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
    "openrouter",
    "local",
    "unknown",
)

TIERS = ("cheap", "standard", "frontier")

DEFAULT_CATALOG: dict[str, dict[str, str | None]] = {
    "anthropic": {"cheap": "haiku", "standard": "sonnet", "frontier": "opus"},
    "openai": {"cheap": "gpt-5-mini", "standard": "gpt-5", "frontier": "o3"},
    "deepseek": {"cheap": "deepseek-flash", "standard": "deepseek-flash", "frontier": "deepseek-reasoner"},
    "minimax": {"cheap": "m3.1-flash", "standard": "m3.1-flash", "frontier": "m4"},
    "moonshot": {"cheap": "kimi-flash", "standard": "kimi-k2", "frontier": "kimi-k2-thinking"},
    "zhipu": {"cheap": "glm-4-flash", "standard": "glm-4.5", "frontier": "glm-4.5"},
    "qwen": {"cheap": "qwen-flash", "standard": "qwen-plus", "frontier": "qwen-max"},
    "google": {"cheap": "gemini-flash", "standard": "gemini-pro", "frontier": "gemini-pro"},
    "openrouter": {"cheap": None, "standard": None, "frontier": None},
    "local": {"cheap": None, "standard": None, "frontier": None},
    "unknown": {"cheap": None, "standard": None, "frontier": None},
}

DEFAULT_POLICY: dict[str, Any] = {
    "auto_route": True,
    "default_tier": "cheap",
    "frontier_delegate": False,
    "frontier_model": "m4",
    "deepseek_model": "deepseek-flash",
    "minimax_model": "m3.1-flash",
    "catalog": {},
}

# Known model ids per backend (the tier catalog above plus commonly accepted
# siblings). Exposed on every provider in `babysitter_providers` and the board.
KNOWN_MODELS: dict[str, tuple[str, ...]] = {
    "anthropic": ("haiku", "sonnet", "opus"),
    "openai": ("gpt-5-mini", "gpt-5", "o3", "gpt-5-codex"),
    "deepseek": ("deepseek-flash", "deepseek-chat", "deepseek-reasoner"),
    "minimax": ("m3.1-flash", "m3.1", "m4"),
    "moonshot": ("kimi-flash", "kimi-k2", "kimi-k2-thinking"),
    "zhipu": ("glm-4-flash", "glm-4.5"),
    "qwen": ("qwen-flash", "qwen-plus", "qwen-max"),
    "google": ("gemini-flash", "gemini-pro"),
    "openrouter": ("openrouter/auto",),
    "local": ("local",),
    "unknown": (),
}

# Ordered: the most specific/authoritative fingerprints first.
_BACKEND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("deepseek", re.compile(r"deepseek", re.IGNORECASE)),
    ("minimax", re.compile(r"minimax|minimaxi", re.IGNORECASE)),
    ("moonshot", re.compile(r"moonshot|kimi", re.IGNORECASE)),
    ("zhipu", re.compile(r"zhipu|bigmodel|glm-", re.IGNORECASE)),
    ("qwen", re.compile(r"dashscope|qwen", re.IGNORECASE)),
    ("google", re.compile(r"generativelanguage|gemini", re.IGNORECASE)),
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
}

_MODEL_KEYS = (
    "model",
    "default_model",
    "ANTHROPIC_MODEL",
    "OPENAI_MODEL",
    "ANTHROPIC_BASE_URL",
    "OPENAI_BASE_URL",
)


def fingerprint_backend(*hints: str | None) -> str:
    """Classify a collection of config strings/URLs/models into a backend name."""
    blob = " ".join(str(h) for h in hints if h)
    if not blob.strip():
        return "unknown"
    for backend, pattern in _BACKEND_PATTERNS:
        if pattern.search(blob):
            return backend
    return "unknown"


def _parse_semver_like(text: str) -> str | None:
    m = re.search(r"\d+(?:\.\d+)+", text or "")
    return m.group(0) if m else None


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
        return [raw]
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


def _env_hints(provider: str, env: Mapping[str, str]) -> list[str]:
    keys: list[str] = []
    prefix = provider.upper().replace("-", "_")
    if provider in ("claude", "claude-code"):
        keys = [
            "ANTHROPIC_BASE_URL",
            "ANTHROPIC_MODEL",
            "ANTHROPIC_SMALL_FAST_MODEL",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL",
            "ANTHROPIC_DEFAULT_SONNET_MODEL",
            "ANTHROPIC_DEFAULT_OPUS_MODEL",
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
    config_hints: list[str] = []

    if provider in ("claude", "claude-code"):
        settings_path = home_path / ".claude" / "settings.json"
        raw = _read_text(settings_path)
        if raw:
            try:
                settings = json.loads(raw)
                if isinstance(settings, dict):
                    env_block = settings.get("env") if isinstance(settings.get("env"), dict) else {}
                    for key, val in env_block.items():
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
        cc = _cc_switch_hints(provider, home_path)
        if cc:
            config_hints.extend(cc)
            sources.append("~/.cc-switch/config.json")
    elif provider in ("codex", "chatgpt"):
        codex_cfg = home_path / ".codex" / "config.toml"
        raw = _read_text(codex_cfg)
        if raw:
            vals = _extract_toml_values(raw)
            config_hints.extend(vals.values())
            detected_model = vals.get("model") or detected_model
            if vals:
                sources.append("~/.codex/config.toml")
        cc = _cc_switch_hints(provider, home_path)
        if cc:
            config_hints.extend(cc)
            sources.append("~/.cc-switch/config.json")
    else:
        # Generic provider config directory: ~/.<provider>/config.{json,toml}
        pdir = home_path / f".{provider}"
        for name in ("config.json", "config.toml", "settings.json"):
            raw = _read_text(pdir / name)
            if not raw:
                continue
            if name.endswith(".json"):
                try:
                    obj = json.loads(raw)
                    if isinstance(obj, dict):
                        for key in ("model", "baseUrl", "base_url", "apiBase", "url"):
                            val = obj.get(key)
                            if isinstance(val, str):
                                config_hints.append(val)
                                if key == "model" and detected_model is None:
                                    detected_model = val
                        env_block = obj.get("env")
                        if isinstance(env_block, dict):
                            for val in env_block.values():
                                if isinstance(val, str):
                                    config_hints.append(val)
                except json.JSONDecodeError:
                    config_hints.append(raw[:2000])
            else:
                vals = _extract_toml_values(raw)
                config_hints.extend(vals.values())
                detected_model = vals.get("model") or detected_model
            sources.append(f"~/.{provider}/{name}")
        cc = _cc_switch_hints(provider, home_path)
        if cc:
            config_hints.extend(cc)
            sources.append("~/.cc-switch/config.json")

    # Env var model wins as the detected model when set (provider's own keys only).
    prefix = provider.upper().replace("-", "_")
    if provider in ("claude", "claude-code"):
        model_env_keys = ("ANTHROPIC_MODEL", "CLAUDE_CODE_MODEL")
    elif provider in ("codex", "chatgpt"):
        model_env_keys = ("OPENAI_MODEL", "CODEX_MODEL")
    else:
        model_env_keys = (f"{prefix}_MODEL", f"{prefix}_MODEL_NAME")
    for key in model_env_keys:
        if env.get(key):
            detected_model = env[key]
            break

    all_hints = hints + config_hints
    backend = fingerprint_backend(*all_hints)
    if backend == "unknown":
        backend = _NATIVE_BACKEND.get(provider, "unknown")

    if detected_model is None:
        # Look for a model-looking hint in config strings (never URLs/endpoints).
        for hint in all_hints:
            lower = hint.lower()
            if "://" in hint or lower.startswith(("http:", "https:", "api.", "www.")):
                continue
            if any(pat in lower for pat in ("deepseek", "minimax", "kimi", "glm-", "qwen", "gpt-", "claude", "gemini")):
                if "/" in hint and not any(p in lower for p in ("deepseek/", "minimax/", "moonshot/", "zhipu/", "qwen/", "openai/", "anthropic/", "google/", "openrouter/")):
                    continue
                detected_model = hint.strip()
                break

    return {
        "provider": provider,
        "backend": backend,
        "detected_model": detected_model,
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
    for key in ("default_tier", "deepseek_model", "minimax_model", "frontier_model"):
        if key in clean and (not isinstance(clean[key], str) or not clean[key].strip()):
            raise ValueError(f"model_policy.{key} must be a non-empty string.")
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
    tier: str = "cheap",
    explicit_model: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve the concrete model for a task tier, applying the cost rules."""
    tier = (tier or "cheap").strip().lower()
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {', '.join(TIERS)}.")
    pol = merged_policy(policy)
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
        if pol.get("frontier_delegate"):
            model = str(pol.get("frontier_model") or "m4")
            return {
                "provider": provider,
                "backend": backend,
                "detected_model": detection["detected_model"],
                "source": detection["source"],
                "tier": tier,
                "model": model,
                "owner": "worker",
                "rule": "frontier_m4_fallback",
                "reason": (
                    "Frontier intelligence is delegated only because "
                    "model_policy.frontier_delegate is enabled; using M4 to keep tokens cheap."
                ),
            }
        return {
            "provider": provider,
            "backend": backend,
            "detected_model": detection["detected_model"],
            "source": detection["source"],
            "tier": tier,
            "model": None,
            "owner": "director",
            "rule": "frontier_director",
            "reason": (
                "Frontier intelligence should be handled by the director itself. "
                "Enable model_policy.frontier_delegate to delegate on M4 instead."
            ),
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
        model = str(pol.get("minimax_model") or "m3.1-flash")
        return {
            "provider": provider,
            "backend": backend,
            "detected_model": detection["detected_model"],
            "source": detection["source"],
            "tier": tier,
            "model": model,
            "owner": "worker",
            "rule": "minimax_cheapest_flash",
            "reason": "MiniMax backend detected: use the cheapest Flash tier (m3.1-flash).",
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
            model = str(pol.get("minimax_model") or "m3.1-flash")
        else:
            model = entries.get(tier) or entries.get("cheap")
        tiers[tier] = model
    delegate = bool(pol.get("frontier_delegate"))
    frontier_model = str(pol.get("frontier_model") or "m4")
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
            "owner": "worker" if delegate else "director",
            "delegate_model": frontier_model,
        },
    }


def models_for_provider(
    provider: str,
    policy: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """Models metadata for a provider: tier choices, known list, detected model."""
    detection = detect_for_provider(provider, env=env, home=home)
    info = models_for_backend(
        detection["backend"], policy=policy, detected_model=detection["detected_model"]
    )
    info["source"] = detection["source"]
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
