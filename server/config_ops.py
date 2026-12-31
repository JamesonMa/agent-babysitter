"""Configuration, model reports, and updater operations for SessionManager."""

from __future__ import annotations

import asyncio
import copy
import threading
from typing import Any

import models
import policy
import providers
import updater
from records import _utc_now


class ConfigMixin:
    """Configuration, model reports, and updater operations for SessionManager."""

    async def update_config(
        self,
        max_concurrent: int | None = None,
        permission_mode: str | None = None,
        default_models: dict[str, str] | None = None,
        default_modes: dict[str, str] | None = None,
        extra_allow_patterns: list[str] | None = None,
        extra_deny_patterns: list[str] | None = None,
        model_policy: dict[str, Any] | None = None,
        notify_webhook_url: str | None = None,
        custom_providers: list[dict[str, Any]] | None = None,
        update_repo: str | None = None,
        update_channel: str | None = None,
        update_auto_check: bool | None = None,
        update_check_interval: int | None = None,
        max_turns: int | None = None,
        director_defaults: dict[str, Any] | None = None,
        swarm_turn_budget: int | None = None,
        swarm_idle_timeout: int | None = None,
        session_token_cap: int | None = None,
        daily_token_cap: int | None = None,
        session_cost_cap: float | None = None,
        daily_cost_cap: float | None = None,
        trusted: bool = True,
    ) -> dict[str, Any]:
        """Get or update manager configuration atomically (validate first)."""
        protected = {
            "permission_mode": permission_mode,
            "default_models": default_models,
            "default_modes": default_modes,
            "extra_allow_patterns": extra_allow_patterns,
            "extra_deny_patterns": extra_deny_patterns,
            "notify_webhook_url": notify_webhook_url,
            "custom_providers": custom_providers,
            "update_repo": update_repo,
            "update_channel": update_channel,
            "update_auto_check": update_auto_check,
            "update_check_interval": update_check_interval,
            "director_defaults": director_defaults,
        }
        if not trusted:
            denied = sorted(k for k, v in protected.items() if v is not None)
            if denied:
                raise PermissionError(
                    "Changing " + ", ".join(denied) + " requires user confirmation "
                    "(use the Background Agents panel or edit state/config.json)."
                )

        new_config = copy.deepcopy(self.config)
        if max_concurrent is not None:
            if max_concurrent < 1 or max_concurrent > 256:
                raise ValueError("max_concurrent must be between 1 and 256.")
            new_config["max_concurrent"] = int(max_concurrent)
        if permission_mode is not None:
            new_config["permission_mode"] = str(permission_mode)
        if default_models is not None:
            if not isinstance(default_models, dict):
                raise ValueError("default_models must be an object.")
            merged = dict(new_config.get("default_models", {}))
            merged.update({str(k): str(v) for k, v in default_models.items()})
            new_config["default_models"] = merged
        if default_modes is not None:
            if not isinstance(default_modes, dict):
                raise ValueError("default_modes must be an object.")
            merged_modes = dict(new_config.get("default_modes", {}))
            merged_modes.update({str(k): str(v) for k, v in default_modes.items()})
            new_config["default_modes"] = merged_modes
        if extra_allow_patterns is not None:
            new_config["extra_allow_patterns"] = [str(x) for x in extra_allow_patterns]
        if extra_deny_patterns is not None:
            new_config["extra_deny_patterns"] = [str(x) for x in extra_deny_patterns]
        if model_policy is not None:
            validated = models.validate_policy(model_policy)
            merged_policy = dict(new_config.get("model_policy") or {})
            merged_policy.update(validated)
            models.validate_policy(merged_policy)
            new_config["model_policy"] = merged_policy
        if notify_webhook_url is not None:
            new_config["notify_webhook_url"] = str(notify_webhook_url)
        if custom_providers is not None:
            if not isinstance(custom_providers, list) or not all(isinstance(x, dict) for x in custom_providers):
                raise ValueError("custom_providers must be an array of objects.")
            new_config["custom_providers"] = list(custom_providers)
        if update_repo is not None:
            new_config["update_repo"] = str(update_repo)
        if update_channel is not None:
            channel = str(update_channel)
            if channel not in ("stable", "beta"):
                raise ValueError("update_channel must be 'stable' or 'beta'.")
            new_config["update_channel"] = channel
        if update_auto_check is not None:
            if not isinstance(update_auto_check, bool):
                raise ValueError("update_auto_check must be a boolean.")
            new_config["update_auto_check"] = update_auto_check
        if update_check_interval is not None:
            interval = int(update_check_interval)
            if interval < 0:
                raise ValueError("update_check_interval must be >= 0 seconds.")
            new_config["update_check_interval"] = interval
        if max_turns is not None:
            limit = int(max_turns)
            if limit < 0:
                raise ValueError("max_turns must be >= 0 (0 means unlimited).")
            new_config["max_turns"] = limit
        if swarm_turn_budget is not None:
            budget = int(swarm_turn_budget)
            if budget < 1:
                raise ValueError("swarm_turn_budget must be >= 1.")
            new_config["swarm_turn_budget"] = budget
        if swarm_idle_timeout is not None:
            idle = int(swarm_idle_timeout)
            if idle < 0:
                raise ValueError("swarm_idle_timeout must be >= 0 seconds.")
            new_config["swarm_idle_timeout"] = idle
        for name, value in (("session_token_cap", session_token_cap), ("daily_token_cap", daily_token_cap)):
            if value is not None:
                cap = int(value)
                if isinstance(value, bool) or cap < 0:
                    raise ValueError(f"{name} must be >= 0 (0 means unlimited).")
                new_config[name] = cap
        for name, value in (("session_cost_cap", session_cost_cap), ("daily_cost_cap", daily_cost_cap)):
            if value is not None:
                if isinstance(value, bool):
                    raise ValueError(f"{name} must be a number >= 0 (0 means unlimited).")
                try:
                    cap = float(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{name} must be a number >= 0 (0 means unlimited).") from exc
                if cap < 0 or cap != cap or cap == float("inf"):
                    raise ValueError(f"{name} must be a number >= 0 (0 means unlimited).")
                new_config[name] = cap
        if director_defaults is not None:
            if not isinstance(director_defaults, dict):
                raise ValueError("director_defaults must be an object.")
            merged_directors = dict(new_config.get("director_defaults") or {})
            for name, spec in director_defaults.items():
                key = str(name).strip().lower()
                if spec is None:
                    merged_directors.pop(key, None)
                    continue
                if not isinstance(spec, dict):
                    raise ValueError(f"director_defaults.{key} must be an object or null.")
                clean_spec = dict(spec)
                if "max_concurrent" in clean_spec:
                    mc = int(clean_spec["max_concurrent"])
                    if mc < 1:
                        raise ValueError(f"director_defaults.{key}.max_concurrent must be >= 1.")
                    clean_spec["max_concurrent"] = mc
                for tier_key in ("tier", "default_tier"):
                    if tier_key in clean_spec and clean_spec[tier_key] not in models.TIERS:
                        raise ValueError(
                            f"director_defaults.{key}.{tier_key} must be one of {', '.join(models.TIERS)}."
                        )
                merged_directors[key] = clean_spec
            new_config["director_defaults"] = merged_directors

        # Commit only after every field validated.
        self.config = new_config
        if custom_providers is not None:
            self._load_custom_providers()
        self._save_config()
        self._write_provider_catalog()
        async with self._slot_cond:
            self._slot_cond.notify_all()
        merged = models.merged_policy(self.config.get("model_policy"))
        return {
            **self.config,
            "effective_model_policy": merged,
            "summary": (
                f"Config: max_concurrent={self.config.get('max_concurrent')}, "
                f"permission_mode={self.config.get('permission_mode')}, "
                f"default_models={self.config.get('default_models') or '{}'}, "
                f"auto_route={merged.get('auto_route')}, default_tier={merged.get('default_tier')}, "
                f"frontier_delegate={merged.get('frontier_delegate')}, "
                f"custom rules: {len(self.config.get('extra_allow_patterns') or [])} allow / "
                f"{len(self.config.get('extra_deny_patterns') or [])} deny"
            ),
        }

    def provider_report(self, provider: str | None = None, probe: bool = False) -> dict[str, Any]:
        """Installed providers, capabilities, models, and detected backend/model."""
        return providers.list_providers(
            probe=probe,
            provider=provider,
            policy=models.merged_policy(self.config.get("model_policy")),
        )

    def resolve_model_report(
        self,
        provider: str | None = None,
        tier: str | None = None,
        model: str | None = None,
        action: str = "resolve",
    ) -> dict[str, Any]:
        """Explain model detection, policy, or a resolved routing decision."""
        policy = models.merged_policy(self.config.get("model_policy"))
        if action == "policy":
            return {
                "summary": f"Model policy: auto_route={policy.get('auto_route')}, default_tier={policy.get('default_tier')}, frontier_delegate={policy.get('frontier_delegate')}, deepseek={policy.get('deepseek_model')}, minimax={policy.get('minimax_model')}",
                "policy": policy,
            }
        if action == "detect":
            if provider:
                detection = models.detect_for_provider(providers.normalize_provider(provider))
                return {
                    "summary": f"{provider}: backend={detection['backend']}, model={detection['detected_model'] or 'unknown'} (source: {detection['source']})",
                    "detected": detection,
                }
            names = [n for n in providers.list_provider_names() if n != "mock"]
            detected = models.detect_all(names)
            parts = [f"{name}->{info['backend']}" for name, info in detected.items()]
            return {
                "summary": "Detected backends: " + ", ".join(parts),
                "detected": detected,
            }
        if action == "resolve":
            if not provider:
                raise ValueError("provider is required for action='resolve'.")
            canonical = providers.normalize_provider(provider)
            decision = models.resolve_model(
                canonical,
                tier=tier or str(policy.get("default_tier") or "cheap"),
                explicit_model=model,
                policy=policy,
            )
            model_text = decision["model"] or "director (no worker model)"
            return {
                "summary": (
                    f"{canonical} [{decision['backend']}] tier={decision['tier']} -> "
                    f"{model_text} ({decision['rule']}): {decision['reason']}"
                ),
                "decision": decision,
                "policy": policy,
            }
        raise ValueError("action must be 'resolve', 'detect', or 'policy'.")

    async def handle_update(self, args: dict[str, Any], trusted: bool = False) -> dict[str, Any]:
        """Check, apply, or report the GitHub auto-updater."""
        import updater

        action = str(args.get("action") or "check")
        configured_repo = str(self.config.get("update_repo") or updater.DEFAULT_REPO)
        requested_repo = args.get("repo")
        if not trusted and requested_repo and str(requested_repo) != configured_repo:
            raise PermissionError(
                "Overriding the update repository requires user confirmation."
            )
        repo = str(requested_repo) if (trusted and requested_repo) else configured_repo
        channel = str(args.get("channel") or self.config.get("update_channel") or updater.DEFAULT_CHANNEL)
        if action == "apply" and not trusted and not bool(self.config.get("allow_model_updates", False)):
            raise PermissionError(
                "babysitter_update apply requires user confirmation (Background Agents panel or "
                "`python server/updater.py apply`)."
            )
        root = updater.repo_root()
        if action == "status":
            res = updater.status(root=root, state_dir=self.state_dir)
            return {"summary": res["summary"], "status": res}
        if action == "check":
            res = await asyncio.to_thread(
                updater.check_for_update,
                root=root,
                repo=repo,
                channel=channel,
            )
            self._write_update_status(res)
            if res.get("error") and not res.get("release"):
                summary = f"Update check failed: {res['error']}"
            elif res.get("available"):
                rel = res.get("release") or {}
                summary = (
                    f"Update available: {res['current_version']} -> {res['latest_version']} "
                    f"({channel}). Run babysitter_update action='apply' to install."
                )
            else:
                summary = (
                    f"Already up to date on {res['current_version']} "
                    f"(latest {res.get('latest_version')}, channel {channel})."
                )
            return {"summary": summary, "update": res, **res}
        if action == "apply":
            res = await asyncio.to_thread(
                updater.apply_update,
                root=root,
                repo=repo,
                channel=channel,
                force=bool(args.get("force", False)),
                target_version=args.get("version"),
                state_dir=self.state_dir,
                restart_daemon=False,
            )
            status_payload = {
                "current_version": res.get("current_version"),
                "latest_version": res.get("latest_version"),
                "available": False if res.get("updated") else None,
                "channel": channel,
                "repo": repo,
                "checked_at": _utc_now(),
                "last_apply": res,
            }
            self._write_update_status(status_payload)
            if res.get("updated"):
                # Let this RPC response flush before the daemon exits; the next
                # tool call auto-starts the daemon with the new code.
                threading.Timer(0.8, updater.stop_daemon, args=(self.state_dir,)).start()
                res.setdefault(
                    "note",
                    "Daemon will restart automatically; the next tool call starts the updated version.",
                )
            return res
        raise ValueError("action must be 'check', 'apply', or 'status'.")
