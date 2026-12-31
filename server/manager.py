"""SessionManager: async session pool, persistence, and turn execution.

Operations are grouped into mixins:
- swarm_ops.py       swarm members, board, DMs, wakeups, lifecycle
- approval_ops.py    approval queue
- config_ops.py      configuration, model reports, updater
- session_ops.py     status, logs, wait, stop, inbox
- tool_api.py        MCP tool and panel/user action dispatch
- records.py         shared compact record helpers
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import models
import paths
import policy
import providers
import swarm as swarm_mod

from approval_ops import ApprovalMixin
from config_ops import ConfigMixin
from records import (
    USAGE_KEYS,
    _compact_approval,
    _compact_session,
    _counts_line,
    _session_line,
    _usage_values,
    _utc_now,
)
from session_ops import SessionOpsMixin
from swarm_ops import SwarmMixin
from tool_api import ToolApiMixin


def _default_state_dir() -> Path:
    return paths.default_state_dir()


# Modes the agent may not switch to on its own: asking for one pauses for the
# user's approval. Empty while no mode turns approvals or sandboxing off.
GATED_MODES: tuple[str, ...] = ("auto",)


class SessionManager(SwarmMixin, ApprovalMixin, ConfigMixin, SessionOpsMixin, ToolApiMixin):
    """Manages headless coding-agent sessions and their background turns."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.state_dir = state_dir or _default_state_dir()
        self.logs_dir = self.state_dir / "logs"
        self.sessions_file = self.state_dir / "sessions.json"
        self.approvals_file = self.state_dir / "approvals.json"
        self.config_file = self.state_dir / "config.json"

        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self.providers_file = self.state_dir / "providers.json"
        self.update_status_file = self.state_dir / "update_status.json"
        self.swarm_store = swarm_mod.SwarmStore(self.state_dir)

        self.config: dict[str, Any] = self._load_json(
            self.config_file,
            default={
                "max_concurrent": 16,
                "permission_mode": "acceptEdits",
                "default_models": {},
                "default_modes": {},
                "extra_allow_patterns": [],
                "extra_deny_patterns": [],
                "model_policy": {},
                "notify_webhook_url": "",
                "custom_providers": [],
            },
        )
        self.config.setdefault("model_policy", {})
        self.config.setdefault("notify_webhook_url", "")
        self.config.setdefault("custom_providers", [])
        self.config.setdefault("update_repo", "")
        self.config.setdefault("update_channel", "stable")
        self.config.setdefault("update_auto_check", True)
        self.config.setdefault("update_check_interval", 86400)
        self.config.setdefault("max_turns", 0)
        self.config.setdefault("director_defaults", {})
        self.config.setdefault("swarm_turn_budget", swarm_mod.DEFAULT_TURN_BUDGET)
        self.config.setdefault("swarm_idle_timeout", swarm_mod.DEFAULT_IDLE_TIMEOUT)
        self.config.setdefault("session_token_cap", 0)
        self.config.setdefault("daily_token_cap", 0)
        self.config.setdefault("session_cost_cap", 0.0)
        self.config.setdefault("daily_cost_cap", 0.0)
        self._load_custom_providers()
        self._write_provider_catalog()
        self.sessions: dict[str, dict[str, Any]] = self._load_json(self.sessions_file, default={})
        self.approvals: dict[str, dict[str, Any]] = self._load_json(self.approvals_file, default={})
        # Drop corrupt rows so one non-object entry cannot crash startup or
        # later status/approval listing calls.
        self.sessions = {k: v for k, v in self.sessions.items() if isinstance(v, dict)}
        self.approvals = {k: v for k, v in self.approvals.items() if isinstance(v, dict)}

        # Mark sessions that were mid-flight during a previous server exit as stopped.
        changed = False
        for sess in self.sessions.values():
            if sess.get("status") in ("queued", "running"):
                sess["status"] = "stopped"
                sess["updated_at"] = _utc_now()
                sess["error"] = "Server restarted while session was active."
                changed = True
        if changed:
            self._save_sessions()

        self._slot_cond = asyncio.Condition()
        self._active_slots = 0
        self._active_by_director: dict[str, int] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    def _load_custom_providers(self) -> None:
        """Register user-defined provider adapters from config."""
        providers.clear_custom_providers()
        entries = self.config.get("custom_providers") or []
        if not isinstance(entries, list):
            return
        for entry in entries:
            try:
                providers.register_custom_provider(entry)
            except (ValueError, TypeError):
                continue

    def _write_provider_catalog(self) -> None:
        """Write provider capability metadata for the sidecar board."""
        try:
            self._atomic_write_json(
                self.providers_file,
                {
                    "providers": providers.provider_catalog(
                        policy=models.merged_policy(self.config.get("model_policy"))
                    ),
                    "updated_at": _utc_now(),
                },
            )
        except OSError:
            pass

    def _write_update_status(self, status: dict[str, Any]) -> None:
        try:
            self._atomic_write_json(self.update_status_file, status)
        except OSError:
            pass

    def _load_json(self, path: Path, default: Any) -> Any:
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
        # Keep a copy of corrupt state (bad JSON or a non-object top level)
        # instead of silently overwriting it later.
        try:
            if path.is_file():
                path.replace(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass
        return default

    def _atomic_write_json(self, path: Path, data: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)

    def _save_sessions(self) -> None:
        self._atomic_write_json(self.sessions_file, self.sessions)

    def _save_approvals(self) -> None:
        self._atomic_write_json(self.approvals_file, self.approvals)

    def _save_config(self) -> None:
        self._atomic_write_json(self.config_file, self.config)

    def _append_log(self, session_id: str, event: dict[str, Any]) -> None:
        log_file = self.logs_dir / f"{session_id}.jsonl"
        record = {"ts": _utc_now(), **event}
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _evaluate_prompt(self, prompt: str, cwd: str) -> policy.PolicyDecision:
        return policy.evaluate(
            prompt=prompt,
            cwd=cwd,
            extra_allow_patterns=self.config.get("extra_allow_patterns"),
            extra_deny_patterns=self.config.get("extra_deny_patterns"),
        )

    def _resolve_model_for(
        self,
        provider: str,
        explicit_model: str | None = None,
        tier: str | None = None,
    ) -> dict[str, Any]:
        """Pick the concrete model for a worker, enforcing the cost rules."""
        if tier is not None and tier not in models.TIERS:
            raise ValueError(f"tier must be one of {', '.join(models.TIERS)}.")
        if provider == "mock":
            return {
                "provider": provider,
                "backend": "mock",
                "detected_model": None,
                "source": "mock",
                "tier": tier or "cheap",
                "model": explicit_model,
                "owner": "worker",
                "rule": "mock",
                "reason": "Mock provider; no routing rules applied.",
            }
        policy = models.merged_policy(self.config.get("model_policy"))
        default_tier = str(policy.get("default_tier") or "cheap")
        chosen_tier = tier or default_tier
        if explicit_model:
            decision = models.resolve_model(
                provider, tier=chosen_tier, explicit_model=explicit_model, policy=policy
            )
        elif tier is not None or policy.get("auto_route", True):
            decision = models.resolve_model(provider, tier=chosen_tier, policy=policy)
            if decision["owner"] == "director":
                raise ValueError(
                    f"Task is frontier tier for provider '{provider}': {decision['reason']}"
                )
        else:
            backend = models.detect_for_provider(provider)["backend"]
            decision = {
                "provider": provider,
                "backend": backend,
                "detected_model": None,
                "source": "default",
                "tier": chosen_tier,
                "model": None,
                "owner": "worker",
                "rule": "auto_route_disabled",
                "reason": "Auto-routing disabled; using the CLI's default model.",
            }
        return decision

    def _notify_completion(self, session: dict[str, Any]) -> None:
        """Best-effort webhook push when a session reaches a terminal state."""
        url = str(self.config.get("notify_webhook_url") or "").strip()
        if not url:
            return
        payload = {
            "event": "session_finished" if session.get("status") != "waiting_approval" else "approval_required",
            "id": session.get("id"),
            "name": session.get("name"),
            "provider": session.get("provider"),
            "model": session.get("model"),
            "backend": session.get("backend"),
            "status": session.get("status"),
            "exit_code": session.get("exit_code"),
            "turns": session.get("turns"),
            "cwd": session.get("cwd"),
            "last_message": (session.get("last_message") or "")[:500],
            "error": session.get("error"),
            "updated_at": session.get("updated_at"),
            "finished_at": session.get("finished_at"),
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        def _post() -> None:
            try:
                req = urllib.request.Request(
                    url,
                    data=data,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    resp.read(1)
            except Exception:
                pass

        threading.Thread(target=_post, name="babysitter-notify", daemon=True).start()

    def _record_usage(self, session: dict[str, Any], usage: dict[str, Any]) -> None:
        """Accumulate reported worker token/cost usage on the session (per UTC day)."""
        if not isinstance(usage, dict):
            return
        day = _utc_now()[:10]
        existing = session.get("usage") if isinstance(session.get("usage"), dict) else {}
        totals = _usage_values(existing)
        by_day = existing.get("by_day") if isinstance(existing.get("by_day"), dict) else {}
        day_totals = _usage_values(by_day.get(day))
        for key in USAGE_KEYS:
            value = max(0, int(usage.get(key) or 0))
            totals[key] = int(totals.get(key, 0)) + value
            day_totals[key] = int(day_totals.get(key, 0)) + value
        cost = usage.get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0:
            totals["cost_usd"] = float(totals.get("cost_usd") or 0.0) + float(cost)
            day_totals["cost_usd"] = float(day_totals.get("cost_usd") or 0.0) + float(cost)
        for bucket in (totals, day_totals):
            bucket["total_tokens"] = sum(int(bucket.get(key) or 0) for key in USAGE_KEYS)
        by_day[day] = day_totals
        session["usage"] = {**totals, "by_day": by_day}
        session["updated_at"] = _utc_now()
        self._save_sessions()

    def _daily_usage(self, day: str | None = None) -> dict[str, Any]:
        day = day or _utc_now()[:10]
        totals: dict[str, Any] = {key: 0 for key in USAGE_KEYS}
        totals["total_tokens"] = 0
        totals["cost_usd"] = 0.0
        for sess in self.sessions.values():
            usage = sess.get("usage") if isinstance(sess.get("usage"), dict) else {}
            by_day = usage.get("by_day") if isinstance(usage.get("by_day"), dict) else {}
            vals = _usage_values(by_day.get(day))
            for key in USAGE_KEYS:
                totals[key] = int(totals.get(key, 0)) + int(vals.get(key, 0))
            totals["total_tokens"] += int(vals.get("total_tokens", 0))
            totals["cost_usd"] = float(totals.get("cost_usd", 0.0)) + float(vals.get("cost_usd", 0.0))
        return totals

    def _check_usage_caps(self, session: dict[str, Any] | None = None) -> None:
        """Refuse a new turn once a configured token/cost cap is reached."""
        cfg = self.config
        if session is not None:
            usage = _usage_values(session.get("usage"))
            session_token_cap = int(cfg.get("session_token_cap") or 0)
            if session_token_cap > 0 and usage["total_tokens"] >= session_token_cap:
                raise RuntimeError(
                    f"Session {session.get('id')} reached session_token_cap={session_token_cap} "
                    f"({usage['total_tokens']} tokens); raise it via babysitter_config or start a new session."
                )
            session_cost_cap = float(cfg.get("session_cost_cap") or 0)
            if session_cost_cap > 0 and usage["cost_usd"] >= session_cost_cap:
                raise RuntimeError(
                    f"Session {session.get('id')} reached session_cost_cap=${session_cost_cap:.4f} "
                    f"(${usage['cost_usd']:.4f}); raise it via babysitter_config or start a new session."
                )
        daily = self._daily_usage()
        daily_token_cap = int(cfg.get("daily_token_cap") or 0)
        if daily_token_cap > 0 and daily["total_tokens"] >= daily_token_cap:
            raise RuntimeError(
                f"Daily token cap reached ({daily['total_tokens']} >= {daily_token_cap}); "
                "raise daily_token_cap via babysitter_config."
            )
        daily_cost_cap = float(cfg.get("daily_cost_cap") or 0)
        if daily_cost_cap > 0 and daily["cost_usd"] >= daily_cost_cap:
            raise RuntimeError(
                f"Daily cost cap reached (${daily['cost_usd']:.4f} >= ${daily_cost_cap:.4f}); "
                "raise daily_cost_cap via babysitter_config."
            )

    @staticmethod
    def _norm_director(director: str | None) -> str | None:
        value = str(director or "").strip().lower()
        return value or None

    @staticmethod
    def _scope_all(scope: str | None) -> bool:
        return str(scope or "").strip().lower() in ("all", "*")

    @staticmethod
    def _session_director(session: dict[str, Any]) -> str | None:
        value = str(session.get("director") or "").strip().lower()
        return value or None

    def _director_defaults(self, director: str | None) -> dict[str, Any]:
        norm = self._norm_director(director)
        if not norm:
            return {}
        table = self.config.get("director_defaults") or {}
        if not isinstance(table, dict):
            return {}
        entry = table.get(norm)
        return entry if isinstance(entry, dict) else {}

    def _can_access(
        self,
        session: dict[str, Any],
        director: str | None,
        scope: str | None = None,
    ) -> bool:
        """A director sees its own sessions (and legacy unowned ones) by default.

        A client with no director env only sees unowned sessions; scope='all'
        widens to every director.
        """
        if self._scope_all(scope):
            return True
        norm = self._norm_director(director)
        owner = self._session_director(session)
        if norm is None:
            return owner is None
        return owner is None or owner == norm

    def _require_access(
        self,
        session: dict[str, Any],
        session_id: str,
        director: str | None,
        scope: str | None = None,
    ) -> None:
        if not self._can_access(session, director, scope):
            raise KeyError(f"Unknown session_id: {session_id}")

    async def spawn(
        self,
        tasks: list[dict[str, Any]],
        director: str | None = None,
    ) -> dict[str, Any]:
        """Spawn one or many headless agent sessions (returns immediately)."""
        created: list[dict[str, Any]] = []
        owner_director = self._norm_director(director)
        d_defaults = self._director_defaults(owner_director)
        tasks = list(tasks)
        # Validate every task before creating any session: a bad later task
        # must not leave earlier sessions running after this call raises.
        for idx, spec in enumerate(tasks):
            raw_provider = str(spec.get("provider", "claude")).strip().lower()
            provider = providers.normalize_provider(raw_provider)
            if not providers.is_supported(provider):
                raise ValueError(
                    f"Task {idx}: unsupported provider '{raw_provider}'. "
                    f"Expected one of {providers.list_provider_names()}."
                )
            if not str(spec.get("prompt", "")).strip():
                raise ValueError(f"Task {idx}: 'prompt' is required.")
            requested_mode = str(
                spec.get("mode")
                or d_defaults.get("default_mode")
                or self._default_mode(provider)
            )
            providers.mode_flags(provider, requested_mode)
        self._check_usage_caps(None)
        for idx, spec in enumerate(tasks):
            raw_provider = str(spec.get("provider", "claude")).strip().lower()
            provider = providers.normalize_provider(raw_provider)
            if not providers.is_supported(provider):
                raise ValueError(
                    f"Task {idx}: unsupported provider '{raw_provider}'. "
                    f"Expected one of {providers.list_provider_names()}."
                )
            prompt = str(spec.get("prompt", "")).strip()
            if not prompt:
                raise ValueError(f"Task {idx}: 'prompt' is required.")

            cwd = str(
                spec.get("cwd")
                or d_defaults.get("cwd")
                or d_defaults.get("default_cwd")
                or os.getcwd()
            )
            effort = spec.get("effort")
            name = spec.get("name") or f"{provider}-{uuid.uuid4().hex[:6]}"
            external_session_id = spec.get("external_session_id")
            mode = str(
                spec.get("mode")
                or d_defaults.get("default_mode")
                or self._default_mode(provider)
            )
            # Refuse a mode this provider cannot express before anything starts.
            providers.mode_flags(provider, mode)
            tier = spec.get("tier") or d_defaults.get("tier") or d_defaults.get("default_tier")
            explicit_model = spec.get("model") or self.config.get("default_models", {}).get(provider)
            decision = self._resolve_model_for(
                provider, explicit_model=explicit_model, tier=str(tier) if tier else None
            )
            model = decision.get("model")
            session_id = f"ses_{uuid.uuid4().hex[:10]}"
            now = _utc_now()

            session = {
                "id": session_id,
                "name": name,
                "provider": provider,
                "cwd": cwd,
                "mode": mode,
                "model": model,
                "tier": decision.get("tier"),
                "backend": decision.get("backend"),
                "director": owner_director,
                "routing_rule": decision.get("rule"),
                "effort": effort,
                "external_session_id": external_session_id,
                "status": "queued",
                "created_at": now,
                "updated_at": now,
                "finished_at": None,
                "acknowledged": True,
                "last_message": "",
                "exit_code": None,
                "error": None,
                "pending_approval_id": None,
                "turns": 0,
            }
            # A swarm member is tagged before its first turn is scheduled, so
            # the worker process starts with its token already in its env.
            if spec.get("swarm_id"):
                session["swarm_id"] = str(spec["swarm_id"])
                session["swarm_member"] = str(spec.get("swarm_member") or "")
            self.sessions[session_id] = session
            self._append_log(
                session_id,
                {
                    "kind": "prompt",
                    "category": "prompt",
                    "turn": 1,
                    "text": prompt,
                    "model": model,
                    "tier": decision.get("tier"),
                    "backend": decision.get("backend"),
                    "director": owner_director,
                    "rule": decision.get("rule"),
                    "routing": (
                        f"{decision.get('rule')}: backend={decision.get('backend')} "
                        f"tier={decision.get('tier')} -> {model or 'provider default'}"
                    ),
                },
            )

            decision_policy = self._evaluate_prompt(prompt, cwd)
            if decision_policy.action == "pause":
                approval = self._create_approval(
                    session_id=session_id,
                    action_type="spawn_prompt",
                    reason=decision_policy.reason,
                    payload={
                        "provider": provider,
                        "director": owner_director,
                        "cwd": cwd,
                        "prompt": prompt,
                        "model": model,
                        "effort": effort,
                    },
                )
                session["status"] = "waiting_approval"
                session["pending_approval_id"] = approval["approval_id"]
                session["error"] = decision_policy.reason
                session["acknowledged"] = False
                session["finished_at"] = now
                self._append_log(
                    session_id,
                    {
                        "kind": "approval_paused",
                        "approval_id": approval["approval_id"],
                        "reason": decision_policy.reason,
                        "rule": decision_policy.matched_rule,
                    },
                )
                self._notify_completion(session)
            else:
                self._schedule_turn(session_id, prompt, save=False)

            created.append(dict(session))

        self._save_sessions()
        paused = [s for s in created if s.get("status") == "waiting_approval"]
        summary = f"Spawned {len(created)} session(s)"
        if paused:
            summary += (
                f"; {len(paused)} need approval"
                f" (first: {paused[0].get('pending_approval_id')})"
            )
        summary += f" | {_counts_line(self._status_counts(scope='all'), self._active_slots, int(self.config.get('max_concurrent', 16)))}"
        summary += ". Non-blocking: return control now; check babysitter_inbox later instead of waiting."
        return {
            "spawned": len(created),
            "non_blocking": True,
            "summary": summary,
            "sessions": [_compact_session(s) for s in created],
        }

    def _default_mode(self, provider: str) -> str:
        """The mode a new session gets: the configured one, else the provider's default."""
        configured = (self.config.get("default_modes") or {}).get(provider)
        if configured:
            return str(configured)
        return providers.default_mode(provider)

    def _schedule_turn(self, session_id: str, prompt: str, save: bool = True) -> None:
        session = self.sessions[session_id]
        session["status"] = "queued"
        session["error"] = None
        session["pending_approval_id"] = None
        session["acknowledged"] = True
        session["finished_at"] = None
        token = uuid.uuid4().hex
        session["turn_token"] = token
        session["updated_at"] = _utc_now()
        if save:
            self._save_sessions()

        task = asyncio.create_task(self._run_turn_with_pool(session_id, prompt, token))
        self._tasks[session_id] = task

    def _director_slot_limit(self, director: str | None) -> int | None:
        entry = self._director_defaults(director)
        val = entry.get("max_concurrent")
        if val is None:
            return None
        try:
            limit = int(val)
        except (TypeError, ValueError):
            return None
        return limit if limit > 0 else None

    async def _acquire_slot(self, director: str | None = None) -> None:
        norm = self._norm_director(director)
        limit = self._director_slot_limit(norm)
        async with self._slot_cond:
            while (
                self._active_slots >= int(self.config.get("max_concurrent", 16))
                or (
                    norm is not None
                    and limit is not None
                    and self._active_by_director.get(norm, 0) >= limit
                )
            ):
                await self._slot_cond.wait()
            self._active_slots += 1
            if norm is not None:
                self._active_by_director[norm] = self._active_by_director.get(norm, 0) + 1

    async def _release_slot(self, director: str | None = None) -> None:
        norm = self._norm_director(director)
        async with self._slot_cond:
            self._active_slots = max(0, self._active_slots - 1)
            if norm is not None:
                left = max(0, self._active_by_director.get(norm, 0) - 1)
                if left:
                    self._active_by_director[norm] = left
                else:
                    self._active_by_director.pop(norm, None)
            self._slot_cond.notify_all()

    async def _run_turn_with_pool(
        self, session_id: str, prompt: str, token: str | None = None
    ) -> None:
        director = self._session_director(self.sessions.get(session_id, {}))
        current = asyncio.current_task()
        try:
            await self._acquire_slot(director)
            try:
                await self._execute_turn(session_id, prompt, token=token)
            finally:
                await self._release_slot(director)
        except asyncio.CancelledError:
            session = self.sessions.get(session_id)
            if (
                session
                and (token is None or session.get("turn_token") == token)
                and session.get("status") in ("queued", "running")
            ):
                session["status"] = "stopped"
                session["updated_at"] = _utc_now()
                self._save_sessions()
            raise
        finally:
            if current is not None and self._tasks.get(session_id) is current:
                self._tasks.pop(session_id, None)

    async def _execute_turn(
        self, session_id: str, prompt: str, token: str | None = None
    ) -> None:
        session = self.sessions[session_id]
        if token is not None and session.get("turn_token") != token:
            return
        session["status"] = "running"
        session["updated_at"] = _utc_now()
        session["turns"] = int(session.get("turns", 0)) + 1
        # A turn that prints nothing must not re-post the previous turn's reply.
        session["last_message"] = ""
        self._save_sessions()

        cwd = session["cwd"]
        if not os.path.isdir(cwd):
            session["status"] = "failed"
            session["error"] = f"Working directory does not exist: {cwd}"
            session["updated_at"] = _utc_now()
            session["finished_at"] = session["updated_at"]
            session["acknowledged"] = False
            self._append_log(session_id, {"kind": "error", "text": session["error"]})
            self._save_sessions()
            self._notify_completion(session)
            return

        if session.get("provider") == "mock":
            await self._execute_mock_turn(session_id, prompt, token=token)
            return

        proc: asyncio.subprocess.Process | None = None
        try:
            cmd_spec = providers.build_command(
                provider=session["provider"],
                prompt=prompt,
                cwd=cwd,
                model=session.get("model"),
                effort=session.get("effort"),
                external_session_id=session.get("external_session_id"),
                mode=str(session.get("mode") or "default"),
                env=self._swarm_env_for(session),
            )
            spawn_env = None
            if cmd_spec.env:
                spawn_env = {**os.environ, **cmd_spec.env}
            proc = await asyncio.create_subprocess_exec(
                *cmd_spec.argv,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE if cmd_spec.stdin_text else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=spawn_env,
                **providers.headless_spawn_kwargs(),
            )
            self._procs[session_id] = proc
            if cmd_spec.stdin_text and proc.stdin:
                proc.stdin.write(cmd_spec.stdin_text.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()

            async def _read_stdout() -> None:
                assert proc.stdout is not None
                while True:
                    raw_bytes = await proc.stdout.readline()
                    if not raw_bytes:
                        break
                    line = raw_bytes.decode("utf-8", errors="replace")
                    event = providers.parse_stream_line(session["provider"], line)
                    if event["kind"] == "empty":
                        continue
                    if event.get("session_id") and not session.get("external_session_id"):
                        session["external_session_id"] = event["session_id"]
                    if event.get("text"):
                        session["last_message"] = event["text"][:1000]
                    if event.get("usage"):
                        self._record_usage(session, event["usage"])
                    session["updated_at"] = _utc_now()
                    entry: dict[str, Any] = {
                        "kind": event["kind"],
                        "category": event.get("category") or "system",
                        "turn": int(session.get("turns", 0)),
                        "text": event.get("text", ""),
                        "session_id": event.get("session_id"),
                    }
                    if event.get("tool"):
                        entry["tool"] = event["tool"]
                    if event.get("usage"):
                        entry["usage"] = event["usage"]
                    self._append_log(session_id, entry)
                self._save_sessions()

            stderr_chunks: list[str] = []

            async def _read_stderr() -> None:
                assert proc.stderr is not None
                while True:
                    raw_bytes = await proc.stderr.readline()
                    if not raw_bytes:
                        break
                    txt = raw_bytes.decode("utf-8", errors="replace").rstrip()
                    if txt:
                        stderr_chunks.append(txt)
                        self._append_log(
                            session_id,
                            {
                                "kind": "stderr",
                                "category": "stderr",
                                "turn": int(session.get("turns", 0)),
                                "text": txt,
                            },
                        )

            await asyncio.gather(_read_stdout(), _read_stderr())
            rc = await proc.wait()
            if token is not None and session.get("turn_token") != token:
                return
            session["exit_code"] = rc
            session["updated_at"] = _utc_now()

            if session.get("status") == "stopped":
                pass
            elif rc == 0:
                if session.get("swarm_id"):
                    # A swarm member stays resumable: idle, but ready for the next DM.
                    session["status"] = "live"
                    session["error"] = None
                    session["finished_at"] = None
                    session["acknowledged"] = True
                    await self._swarm_after_turn(session, rc)
                else:
                    session["status"] = "completed"
                    session["error"] = None
                    session["finished_at"] = session["updated_at"]
                    session["acknowledged"] = False
                    self._notify_completion(session)
            else:
                session["status"] = "failed"
                tail_err = "\n".join(stderr_chunks[-5:]) if stderr_chunks else f"Process exited with code {rc}."
                session["error"] = tail_err[:1000]
                session["finished_at"] = session["updated_at"]
                session["acknowledged"] = False
                self._notify_completion(session)
        except Exception as exc:
            if proc is not None and proc.returncode is None:
                await self._terminate_proc(proc)
            session["status"] = "failed"
            session["error"] = str(exc)
            session["updated_at"] = _utc_now()
            session["finished_at"] = session["updated_at"]
            session["acknowledged"] = False
            self._append_log(session_id, {"kind": "error", "text": str(exc)})
            self._notify_completion(session)
        finally:
            if proc is not None and self._procs.get(session_id) is proc:
                self._procs.pop(session_id, None)
            self._save_sessions()

    async def _terminate_proc(self, proc: asyncio.subprocess.Process) -> None:
        """Terminate a child process, killing its whole tree on Windows."""
        if proc.returncode is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=5,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass
        else:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                pass
        except ProcessLookupError:
            pass

    async def _execute_mock_turn(
        self, session_id: str, prompt: str, token: str | None = None
    ) -> None:
        """In-process mock turn: deterministic, fast, and cross-platform."""
        session = self.sessions[session_id]
        try:
            await asyncio.sleep(0.05)
            if token is not None and session.get("turn_token") != token:
                return
            sid = session.get("external_session_id") or f"mock-{session_id}"
            session["external_session_id"] = sid
            model = session.get("model")
            session["updated_at"] = _utc_now()
            self._append_log(
                session_id,
                {
                    "kind": "system",
                    "category": "system",
                    "turn": int(session.get("turns", 0)),
                    "text": "",
                    "session_id": sid,
                    "model": model,
                },
            )
            text = f"mock[{model or 'default'}]: {prompt}"
            session["last_message"] = text[:1000]
            session["updated_at"] = _utc_now()
            self._append_log(
                session_id,
                {
                    "kind": "assistant",
                    "category": "assistant",
                    "turn": int(session.get("turns", 0)),
                    "text": text,
                    "session_id": sid,
                },
            )
            session["exit_code"] = 0
            if session.get("swarm_id"):
                session["status"] = "live"
                session["error"] = None
                session["finished_at"] = None
                session["updated_at"] = _utc_now()
                session["acknowledged"] = True
                await self._swarm_after_turn(session, 0)
            else:
                session["status"] = "completed"
                session["error"] = None
                session["finished_at"] = _utc_now()
                session["updated_at"] = session["finished_at"]
                session["acknowledged"] = False
                self._notify_completion(session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            session["status"] = "failed"
            session["error"] = str(exc)
            session["updated_at"] = _utc_now()
            session["finished_at"] = session["updated_at"]
            session["acknowledged"] = False
            self._append_log(session_id, {"kind": "error", "text": str(exc)})
            self._notify_completion(session)
        finally:
            self._save_sessions()

    async def send(
        self,
        prompt: str,
        session_id: str | None = None,
        provider: str | None = None,
        external_session_id: str | None = None,
        cwd: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        mode: str | None = None,
        trusted: bool = False,
        tier: str | None = None,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Send a follow-up prompt/answer to a managed or external session.

        `trusted` marks the user's own call (the panel): it skips the risky
        prompt gate, because the user has already decided.
        """
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("'prompt' must not be empty.")

        if session_id:
            if session_id not in self.sessions:
                raise KeyError(f"Unknown session_id: {session_id}")
            session = self.sessions[session_id]
            if not trusted:
                self._require_access(session, session_id, director, scope)
            if session.get("swarm_id"):
                swarm = self.swarm_store.find(str(session.get("swarm_id")))
                if not swarm or swarm.get("closed"):
                    raise RuntimeError("This swarm is closed; start a new swarm to continue.")
            self._check_usage_caps(session)
            if session.get("status") in ("queued", "running"):
                raise RuntimeError(
                    f"Session {session_id} is currently {session['status']}; "
                    "stop or wait before sending."
                )
            if session.get("status") == "waiting_approval":
                pending = session.get("pending_approval_id")
                if not trusted:
                    raise RuntimeError(
                        f"Session {session_id} is waiting for approval ({pending}); "
                        "decide that approval before sending another prompt."
                    )
                # The user is overriding the pending question with a new prompt.
                approval = self.approvals.get(str(pending))
                if approval and approval.get("status") == "pending":
                    approval["status"] = "denied"
                    approval["decided_at"] = _utc_now()
                    approval["note"] = "Superseded by a prompt sent by the user."
                    self._save_approvals()
                session["status"] = "completed"
                session["pending_approval_id"] = None
                session["error"] = None
                session["updated_at"] = _utc_now()
            max_turns = int(self.config.get("max_turns") or 0)
            if max_turns > 0 and int(session.get("turns", 0)) >= max_turns:
                raise RuntimeError(
                    f"Session {session_id} reached max_turns={max_turns}; "
                    "raise the limit via babysitter_config or start a new session."
                )
        else:
            if not provider or not external_session_id:
                raise ValueError(
                    "Provide either 'session_id' or both 'provider' and 'external_session_id'."
                )
            provider = providers.normalize_provider(provider)
            if not providers.is_supported(provider):
                raise ValueError(f"Unsupported provider: {provider}")
            self._check_usage_caps(None)
            session_mode = mode or self._default_mode(provider)
            providers.mode_flags(provider, session_mode)
            explicit_model = model or self.config.get("default_models", {}).get(provider)
            decision = self._resolve_model_for(
                provider, explicit_model=explicit_model, tier=str(tier) if tier else None
            )
            session_id = f"ses_{uuid.uuid4().hex[:10]}"
            now = _utc_now()
            session = {
                "id": session_id,
                "name": f"{provider}-{external_session_id[:8]}",
                "provider": provider,
                "cwd": cwd or os.getcwd(),
                "mode": session_mode,
                "model": decision.get("model"),
                "tier": decision.get("tier"),
                "backend": decision.get("backend"),
                "director": self._norm_director(director),
                "routing_rule": decision.get("rule"),
                "effort": effort,
                "external_session_id": external_session_id,
                "status": "queued",
                "created_at": now,
                "updated_at": now,
                "finished_at": None,
                "acknowledged": True,
                "last_message": "",
                "exit_code": None,
                "error": None,
                "pending_approval_id": None,
                "turns": 0,
            }
            self.sessions[session_id] = session

        session_provider = str(session.get("provider", "mock"))
        if tier is not None:
            decision = self._resolve_model_for(
                session_provider, explicit_model=model, tier=str(tier)
            )
            session["model"] = decision.get("model")
            session["tier"] = decision.get("tier")
            session["backend"] = decision.get("backend")
            session["routing_rule"] = decision.get("rule")
        elif model is not None:
            session["model"] = model
            if not session.get("backend"):
                session["backend"] = models.detect_for_provider(session_provider)["backend"]
        if effort is not None:
            session["effort"] = effort
        if cwd is not None:
            session["cwd"] = cwd
        if mode is not None and mode in GATED_MODES and not trusted:
            providers.mode_flags(session_provider, mode)
            old_mode = str(session.get("mode") or "default")
            approval = self._create_approval(
                session_id=session_id,
                action_type="mode_change",
                reason=(
                    f"Switching session {session_id} from '{old_mode}' to '{mode}' mode "
                    "changes what the agent may do without asking."
                ),
                payload={
                    "provider": session_provider,
                    "director": session.get("director"),
                    "cwd": session.get("cwd"),
                    "prompt": prompt,
                    "model": session.get("model"),
                    "effort": session.get("effort"),
                    "mode": mode,
                    "old_mode": old_mode,
                    "session_id": session_id,
                },
            )
            now = _utc_now()
            session["status"] = "waiting_approval"
            session["pending_approval_id"] = approval["approval_id"]
            session["error"] = approval["reason"]
            session["acknowledged"] = False
            session["finished_at"] = now
            session["updated_at"] = now
            self._append_log(
                session_id,
                {
                    "kind": "mode_change_paused",
                    "approval_id": approval["approval_id"],
                    "mode": mode,
                    "old_mode": old_mode,
                },
            )
            self._save_sessions()
            self._notify_completion(session)
            return {
                "session": _compact_session(session),
                "approval": _compact_approval(approval),
                "summary": (
                    f"Session {session_id} needs approval to switch "
                    f"'{old_mode}' -> '{mode}': {approval['reason']}"
                ),
            }
        if mode is not None:
            providers.mode_flags(session_provider, mode)
            session["mode"] = mode
            session["updated_at"] = _utc_now()

        self._append_log(
            session_id,
            {
                "kind": "prompt",
                "category": "prompt",
                "turn": int(session.get("turns", 0)) + 1,
                "text": prompt,
                "model": session.get("model"),
            },
        )

        decision = self._evaluate_prompt(prompt, session["cwd"])
        if decision.action == "pause" and not trusted:
            approval = self._create_approval(
                session_id=session_id,
                action_type="send_prompt",
                reason=decision.reason,
                payload={
                    "provider": session["provider"],
                    "director": session.get("director"),
                    "cwd": session["cwd"],
                    "prompt": prompt,
                    "model": session.get("model"),
                    "effort": session.get("effort"),
                },
            )
            now = _utc_now()
            session["status"] = "waiting_approval"
            session["pending_approval_id"] = approval["approval_id"]
            session["error"] = decision.reason
            session["acknowledged"] = False
            session["finished_at"] = now
            session["updated_at"] = now
            self._save_sessions()
            self._notify_completion(session)
            return {
                "session": _compact_session(session),
                "approval": _compact_approval(approval),
                "summary": (
                    f"Session {session_id} is waiting for approval "
                    f"({approval['approval_id']}): {decision.reason}"
                ),
            }

        await self._charge_swarm_turn(session)
        self._schedule_turn(session_id, prompt)
        return {
            "session": _compact_session(self.sessions[session_id]),
            "approval": None,
            "summary": f"Session {session_id} queued: {_session_line(self.sessions[session_id])}",
        }

    async def set_mode(
        self,
        session_id: str,
        mode: str,
        prompt: str | None = None,
        trusted: bool = False,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Put a session in `mode`, from its next turn.

        A gated mode asked for by the agent pauses for the user's approval;
        `trusted` (the user's own call from the panel) applies at once.
        """
        if session_id not in self.sessions:
            raise KeyError(f"Unknown session_id: {session_id}")
        session = self.sessions[session_id]
        if not trusted:
            self._require_access(session, session_id, director, scope)
        provider = str(session.get("provider", "mock"))
        providers.mode_flags(provider, mode)

        old_mode = str(session.get("mode") or "default")
        if old_mode == mode and not prompt:
            return {
                "applied": True,
                "approval": None,
                "session": _compact_session(session),
                "summary": f"Session {session_id} is already in '{mode}' mode.",
            }

        session_status = str(session.get("status") or "")
        if session_status in ("queued", "running"):
            raise RuntimeError(
                f"Session {session_id} is currently {session_status}; "
                "stop or wait before changing its mode."
            )
        if session_status == "waiting_approval" and not trusted:
            raise RuntimeError(
                f"Session {session_id} is waiting for approval "
                f"({session.get('pending_approval_id')}); decide that approval before changing its mode."
            )

        if mode in GATED_MODES and not trusted:
            approval = self._create_approval(
                session_id=session_id,
                action_type="mode_change",
                reason=(
                    f"Switching session {session_id} from '{old_mode}' to '{mode}' mode "
                    f"changes what the agent may do without asking."
                ),
                payload={
                    "provider": provider,
                    "director": session.get("director"),
                    "cwd": session.get("cwd"),
                    "prompt": prompt or "",
                    "model": session.get("model"),
                    "effort": session.get("effort"),
                    "mode": mode,
                    "old_mode": old_mode,
                    "session_id": session_id,
                },
            )
            now = _utc_now()
            session["status"] = "waiting_approval"
            session["pending_approval_id"] = approval["approval_id"]
            session["error"] = approval["reason"]
            session["acknowledged"] = False
            session["finished_at"] = now
            session["updated_at"] = now
            self._append_log(
                session_id,
                {
                    "kind": "mode_change_paused",
                    "approval_id": approval["approval_id"],
                    "mode": mode,
                    "old_mode": old_mode,
                },
            )
            self._save_sessions()
            self._notify_completion(session)
            return {
                "applied": False,
                "approval": _compact_approval(approval),
                "session": _compact_session(session),
                "summary": (
                    f"Session {session_id} needs approval to switch "
                    f"'{old_mode}' -> '{mode}': {approval['reason']}"
                ),
            }

        session["mode"] = mode
        session["updated_at"] = _utc_now()
        self._append_log(
            session_id,
            {"kind": "mode_changed", "from": old_mode, "to": mode, "trusted": trusted},
        )
        self._save_sessions()

        if prompt and prompt.strip():
            return await self.send(
                prompt=prompt,
                session_id=session_id,
                mode=mode,
                trusted=trusted,
                director=director,
                scope=scope,
            )

        return {
            "applied": True,
            "approval": None,
            "session": _compact_session(self.sessions[session_id]),
            "summary": (
                f"Session {session_id} mode {old_mode} -> {mode}"
                " (applies from the next turn)."
            ),
        }

    async def switch_model(
        self,
        session_id: str,
        model: str,
        effort: str | None = None,
        prompt: str | None = None,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Update a session's model/effort and optionally trigger a continuation turn."""
        if session_id not in self.sessions:
            raise KeyError(f"Unknown session_id: {session_id}")
        session = self.sessions[session_id]
        self._require_access(session, session_id, director, scope)
        old_model = session.get("model")
        session["model"] = model
        if effort is not None:
            session["effort"] = effort
        session["updated_at"] = _utc_now()
        self._append_log(
            session_id,
            {"kind": "model_switched", "from": old_model, "to": model, "effort": effort},
        )
        self._save_sessions()

        if prompt and prompt.strip():
            return await self.send(
                prompt=prompt,
                session_id=session_id,
                model=model,
                effort=effort,
                director=director,
                scope=scope,
            )
        return {
            "session": _compact_session(session),
            "switched_from": old_model,
            "switched_to": model,
            "summary": f"Session {session_id} model: {old_model} -> {model}",
        }

    async def shutdown(self) -> None:
        """Terminate any active child processes cleanly on server exit."""
        await self.stop(stop_all=True, scope="all")
