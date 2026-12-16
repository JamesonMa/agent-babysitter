"""Async session pool, state persistence, and approval queue for agent-babysitter."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import models
import paths
import policy
import providers


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_state_dir() -> Path:
    return paths.default_state_dir()


_STATUS_ORDER = ("running", "waiting_approval", "queued", "completed", "failed", "stopped")

# Modes the agent may not switch to on its own: asking for one pauses for the
# user's approval. Empty while no mode turns approvals or sandboxing off.
GATED_MODES: tuple[str, ...] = ("auto",)


def _compact_session(session: dict[str, Any]) -> dict[str, Any]:
    """Trim a session record down to the fields a caller acts on."""
    return {
        "id": session.get("id"),
        "name": session.get("name"),
        "provider": session.get("provider"),
        "status": session.get("status"),
        "mode": session.get("mode"),
        "model": session.get("model"),
        "cwd": session.get("cwd"),
        "updated_at": session.get("updated_at"),
        "turns": session.get("turns"),
        "exit_code": session.get("exit_code"),
        "tier": session.get("tier"),
        "backend": session.get("backend"),
        "director": session.get("director"),
        "acknowledged": bool(session.get("acknowledged", True)),
        "finished_at": session.get("finished_at"),
        "pending_approval_id": session.get("pending_approval_id"),
        "last_message": (session.get("last_message") or "")[:200],
        "error": (session.get("error") or "")[:300] or None,
    }


def _compact_approval(approval: dict[str, Any]) -> dict[str, Any]:
    """Trim an approval record, keeping the exact reason and a readable action summary."""
    payload = approval.get("payload") or {}
    return {
        "approval_id": approval.get("approval_id"),
        "session_id": approval.get("session_id"),
        "action_type": approval.get("action_type"),
        "status": approval.get("status"),
        "reason": approval.get("reason"),
        "summary": approval.get("summary"),
        "provider": payload.get("provider"),
        "director": payload.get("director"),
        "cwd": payload.get("cwd"),
        "prompt": str(payload.get("prompt", ""))[:400],
        "created_at": approval.get("created_at"),
        "decided_at": approval.get("decided_at"),
        "note": approval.get("note"),
        "auto_denied": bool(approval.get("auto_denied")),
    }


def _session_line(session: dict[str, Any]) -> str:
    """One-line human/agent readable summary of a session."""
    status = str(session.get("status", "unknown"))
    parts = [
        f"{session.get('id')}",
        f"{session.get('provider')}",
        status,
    ]
    if session.get("model"):
        parts.append(f"model={session['model']}")
    if session.get("name"):
        parts.append(f"name={session['name']}")
    if status == "waiting_approval" and session.get("pending_approval_id"):
        parts.append(f"approval={session['pending_approval_id']}")
    if session.get("error"):
        parts.append(f"error={str(session['error'])[:120]}")
    elif session.get("last_message"):
        parts.append(f"last={str(session['last_message'])[:120]}")
    return " | ".join(parts)


def _counts_line(counts: dict[str, int], active_slots: int, max_concurrent: int) -> str:
    """One-line status summary, most urgent first."""
    ordered = [f"{n} {st}" for st in _STATUS_ORDER for n in [counts.get(st, 0)] if n]
    extra = [f"{n} {st}" for st, n in counts.items() if st not in _STATUS_ORDER and n]
    parts = ordered + extra
    head = ", ".join(parts) if parts else "no sessions"
    return f"{head} | slots {active_slots}/{max_concurrent}"


class SessionManager:
    """Manages headless Claude Code, Codex, and OpenCode sessions."""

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
        self._load_custom_providers()
        self._write_provider_catalog()
        self.sessions: dict[str, dict[str, Any]] = self._load_json(self.sessions_file, default={})
        self.approvals: dict[str, dict[str, Any]] = self._load_json(self.approvals_file, default={})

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
            except ValueError:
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
        if not path.is_file():
            return default
        try:
            with path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            # Keep a copy of corrupt state instead of silently overwriting it later.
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

    def _create_approval(
        self,
        session_id: str,
        action_type: str,
        reason: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        approval_id = f"apr_{uuid.uuid4().hex[:10]}"
        prompt_preview = str(payload.get("prompt", ""))[:160]
        approval = {
            "approval_id": approval_id,
            "session_id": session_id,
            "action_type": action_type,
            "summary": f"{payload.get('provider')}@{payload.get('cwd')}: {prompt_preview}",
            "reason": reason,
            "payload": payload,
            "status": "pending",
            "created_at": _utc_now(),
            "decided_at": None,
            "note": None,
        }
        self.approvals[approval_id] = approval
        self._save_approvals()
        return approval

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
                    f"Task is frontier tier for provider '{provider}': {decision['reason']} "
                    "Pass an explicit model (for example 'm4') or set "
                    "model_policy.frontier_delegate=true to delegate on M4."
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
            self.sessions[session_id] = session
            self._append_log(
                session_id,
                {
                    "kind": "prompt",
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
            )
            proc = await asyncio.create_subprocess_exec(
                *cmd_spec.argv,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE if cmd_spec.stdin_text else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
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
                    session["updated_at"] = _utc_now()
                    self._append_log(
                        session_id,
                        {
                            "kind": event["kind"],
                            "text": event.get("text", ""),
                            "session_id": event.get("session_id"),
                        },
                    )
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
                        self._append_log(session_id, {"kind": "stderr", "text": txt})

            await asyncio.gather(_read_stdout(), _read_stderr())
            rc = await proc.wait()
            if token is not None and session.get("turn_token") != token:
                return
            session["exit_code"] = rc
            session["updated_at"] = _utc_now()

            if session.get("status") == "stopped":
                pass
            elif rc == 0:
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
                {"kind": "system", "text": "", "session_id": sid, "model": model},
            )
            text = f"mock[{model or 'default'}]: {prompt}"
            session["last_message"] = text[:1000]
            session["updated_at"] = _utc_now()
            self._append_log(
                session_id,
                {"kind": "assistant", "text": text, "session_id": sid},
            )
            session["exit_code"] = 0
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
            {"kind": "prompt", "text": prompt, "model": session.get("model")},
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

    def status(
        self,
        session_id: str | None = None,
        provider: str | None = None,
        status_filter: str | None = None,
        limit: int = 100,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Return session list and summary counts, scoped to the calling director."""
        if session_id:
            if session_id not in self.sessions:
                raise KeyError(f"Unknown session_id: {session_id}")
            session = dict(self.sessions[session_id])
            self._require_access(session, session_id, director, scope)
            return {"session": session, "summary": _session_line(session)}

        source = list(self.sessions.values())
        if not self._scope_all(scope):
            source = [s for s in source if self._can_access(s, director, scope)]
        items = source
        if provider:
            canonical_provider = providers.normalize_provider(provider)
            items = [s for s in items if s.get("provider") == canonical_provider]
        if status_filter:
            items = [s for s in items if s.get("status") == status_filter]
        items.sort(key=lambda s: s.get("updated_at") or "", reverse=True)

        counts = self._status_counts(director, scope)
        if self._scope_all(scope):
            active_by_director = dict(self._active_by_director)
        elif self._norm_director(director):
            norm = self._norm_director(director)
            active_by_director = (
                {norm: self._active_by_director[norm]} if norm in self._active_by_director else {}
            )
        else:
            active_by_director = {}

        return {
            "total": len(source),
            "active_slots": self._active_slots,
            "active_by_director": active_by_director,
            "max_concurrent": int(self.config.get("max_concurrent", 16)),
            "counts": counts,
            "summary": _counts_line(counts, self._active_slots, int(self.config.get("max_concurrent", 16))),
            "sessions": [_compact_session(s) for s in items[:limit]],
        }

    def logs(
        self,
        session_id: str | None = None,
        external_log_path: str | None = None,
        tail: int = 40,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Read the last `tail` events for a managed session or external log file."""
        if external_log_path:
            if not providers.is_allowed_external_log_path(str(external_log_path)):
                raise ValueError(
                    "external_log_path must point inside a known agent session store "
                    "(use babysitter_discover to find log paths)."
                )
            events = providers.read_external_log_tail(external_log_path, tail=tail)
            return {
                "external_log_path": external_log_path,
                "summary": f"Read {len(events)} event(s) from {external_log_path}",
                "events": events,
            }

        if not session_id:
            raise ValueError("Provide either 'session_id' or 'external_log_path'.")
        if session_id not in self.sessions:
            raise KeyError(f"Unknown session_id: {session_id}")
        self._require_access(self.sessions[session_id], session_id, director, scope)

        log_file = self.logs_dir / f"{session_id}.jsonl"
        if not log_file.is_file():
            return {
                "session_id": session_id,
                "summary": f"No log events yet for session {session_id}",
                "events": [],
            }
        try:
            size = log_file.stat().st_size
            with log_file.open("rb") as bfh:
                if size > 256 * 1024:
                    bfh.seek(size - 256 * 1024)
                    lines = bfh.read().decode("utf-8", errors="replace").splitlines()[1:]
                else:
                    lines = bfh.read().decode("utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        count = max(1, min(int(tail), 5000))
        events: list[dict[str, Any]] = []
        for raw in lines[-count:]:
            raw = raw.strip()
            if not raw:
                continue
            try:
                events.append(json.loads(raw))
            except json.JSONDecodeError:
                events.append({"kind": "raw", "text": raw})
        kinds: dict[str, int] = {}
        for ev in events:
            kind = str(ev.get("kind", "unknown"))
            kinds[kind] = kinds.get(kind, 0) + 1
        breakdown = ", ".join(f"{n} {k}" for k, n in kinds.items())
        return {
            "session_id": session_id,
            "summary": f"Read {len(events)} event(s) for {session_id}" + (f" ({breakdown})" if breakdown else ""),
            "events": events,
        }

    async def wait(
        self,
        session_ids: list[str] | None = None,
        timeout_seconds: float = 300.0,
        until: str = "all_done",
        stop_on_approval: bool = True,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Block until watched sessions finish, need approval, or the timeout elapses."""
        if until not in ("all_done", "any_done", "any_approval"):
            raise ValueError("until must be 'all_done', 'any_done', or 'any_approval'.")

        if session_ids:
            for sid in session_ids:
                if sid not in self.sessions:
                    raise KeyError(f"Unknown session_id: {sid}")
                self._require_access(self.sessions[sid], sid, director, scope)
            targets = list(session_ids)
        else:
            targets = [
                sid
                for sid, s in self.sessions.items()
                if s.get("status") in ("queued", "running", "waiting_approval")
                and self._can_access(s, director, scope)
            ]

        if not targets:
            return {
                "waited_seconds": 0.0,
                "timed_out": False,
                "reason": "no_active_sessions",
                "sessions": [],
                "counts": self._status_counts(director, scope),
            }

        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        waited = 0.0
        reason = "timeout"
        while True:
            states = {sid: str(self.sessions.get(sid, {}).get("status", "unknown")) for sid in targets}
            active = [s for s in states.values() if s in ("queued", "running")]
            waiting = [s for s in states.values() if s == "waiting_approval"]

            if until == "any_approval":
                if waiting:
                    reason = "approval_required"
                    break
                if not active:
                    reason = "all_finished"
                    break
            elif until == "any_done":
                if waiting:
                    reason = "approval_required"
                    break
                if any(s in ("completed", "failed", "stopped") for s in states.values()):
                    reason = "one_finished"
                    break
            else:  # all_done
                if waiting and stop_on_approval:
                    reason = "approval_required"
                    break
                if not active and not (waiting and not stop_on_approval):
                    reason = "all_finished"
                    break

            if time.monotonic() >= deadline:
                reason = "timeout"
                break

            await asyncio.sleep(0.25)
            waited = round(time.monotonic() - (deadline - float(timeout_seconds)), 2)

        sessions = [_compact_session(self.sessions[sid]) for sid in targets if sid in self.sessions]
        counts = self._status_counts(director, scope)
        reason_text = {
            "all_finished": "all watched sessions finished",
            "one_finished": "a watched session finished",
            "approval_required": "a session needs your approval decision",
            "timeout": "timed out before the watched sessions finished",
            "no_active_sessions": "no active sessions to wait for",
        }.get(reason, reason)
        return {
            "waited_seconds": waited,
            "timed_out": reason == "timeout",
            "reason": reason,
            "summary": f"Waited {waited}s — {reason_text} | {_counts_line(counts, self._active_slots, int(self.config.get('max_concurrent', 16)))}",
            "sessions": sessions,
            "counts": counts,
        }

    def _status_counts(
        self, director: str | None = None, scope: str | None = None
    ) -> dict[str, int]:
        counts: dict[str, int] = {}
        scoped = not self._scope_all(scope)
        for s in self.sessions.values():
            if scoped and not self._can_access(s, director, scope):
                continue
            st = str(s.get("status", "unknown"))
            counts[st] = counts.get(st, 0) + 1
        return counts

    async def stop(
        self,
        session_id: str | None = None,
        stop_all: bool = False,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Stop one session or all queued/running sessions (scoped to director)."""
        targets: list[str]
        if stop_all:
            targets = [
                sid
                for sid, s in self.sessions.items()
                if s.get("status") in ("queued", "running", "waiting_approval")
                and self._can_access(s, director, scope)
            ]
        elif session_id:
            if session_id not in self.sessions:
                raise KeyError(f"Unknown session_id: {session_id}")
            self._require_access(self.sessions[session_id], session_id, director, scope)
            targets = [session_id]
        else:
            raise ValueError("Provide 'session_id' or set 'all=true'.")

        stopped_ids: list[str] = []
        for sid in targets:
            session = self.sessions[sid]
            session["status"] = "stopped"
            session["updated_at"] = _utc_now()
            # A stopped session must not be resurrected by a later approval decision.
            pending_id = session.get("pending_approval_id")
            if pending_id:
                pending = self.approvals.get(pending_id)
                if pending and pending.get("status") == "pending":
                    pending["status"] = "denied"
                    pending["decided_at"] = _utc_now()
                    pending["note"] = "Session stopped before the approval was decided."
                    pending["auto_denied"] = True
                    self._save_approvals()
                session["pending_approval_id"] = None
            proc = self._procs.get(sid)
            if proc and proc.returncode is None:
                await self._terminate_proc(proc)
            task = self._tasks.get(sid)
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            self._append_log(sid, {"kind": "stopped", "text": "Stopped by babysitter."})
            stopped_ids.append(sid)

        self._save_sessions()
        return {
            "stopped": stopped_ids,
            "summary": f"Stopped {len(stopped_ids)} session(s): {', '.join(stopped_ids) or 'none'}",
        }

    def _approval_director(self, approval: dict[str, Any]) -> str | None:
        payload = approval.get("payload") or {}
        direct = str(payload.get("director") or "").strip().lower()
        if direct:
            return direct
        session = self.sessions.get(str(approval.get("session_id") or ""))
        if session:
            return self._session_director(session)
        return None

    def inbox(
        self,
        ack: bool = False,
        limit: int = 50,
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Non-blocking completion inbox: finished/failed/approval-needed sessions."""
        terminal = ("completed", "failed", "waiting_approval")
        items = [
            s
            for s in self.sessions.values()
            if s.get("status") in terminal
            and not bool(s.get("acknowledged", True))
            and self._can_access(s, director, scope)
        ]
        items.sort(key=lambda s: s.get("finished_at") or s.get("updated_at") or "", reverse=True)
        page = items[:limit]
        rows = []
        counts: dict[str, int] = {}
        for s in page:
            counts[str(s.get("status"))] = counts.get(str(s.get("status")), 0) + 1
            row = _compact_session(s)
            row["summary_line"] = _session_line(s)
            rows.append(row)
        acked = False
        if ack and page:
            for s in page:
                s["acknowledged"] = True
            self._save_sessions()
            acked = True
        breakdown = ", ".join(f"{n} {st}" for st, n in counts.items())
        summary = (
            f"{len(items)} unacknowledged event(s)"
            + (f" ({breakdown})" if breakdown else "")
            + (" — marked acknowledged" if acked else "")
        )
        return {
            "summary": summary,
            "count": len(items),
            "acknowledged": acked,
            "events": rows,
            "counts": self._status_counts(director, scope),
        }

    def list_approvals(
        self,
        status_filter: str = "pending",
        director: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """List pending or all risky approval requests (scoped to director)."""
        items = list(self.approvals.values())
        if status_filter and status_filter != "all":
            items = [a for a in items if a.get("status") == status_filter]
        if not self._scope_all(scope):
            items = [
                a
                for a in items
                if self._can_access({"director": self._approval_director(a)}, director, scope)
            ]
        # Newest first, then pending items pulled to the front.
        items.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        items.sort(key=lambda a: 0 if a.get("status") == "pending" else 1)
        compact = []
        for a in items:
            row = _compact_approval(a)
            if not row.get("director"):
                row["director"] = self._approval_director(a)
            compact.append(row)
        pending = [a for a in compact if a.get("status") == "pending"]
        summary = (
            f"{len(pending)} pending approval(s)"
            + (f" | oldest: {pending[0].get('approval_id')} — {pending[0].get('reason')}" if pending else "")
        )
        return {"count": len(items), "summary": summary, "approvals": compact}

    async def decide_approval(
        self,
        approval_id: str,
        decision: str,
        note: str | None = None,
        director: str | None = None,
        scope: str | None = None,
        trusted: bool = False,
    ) -> dict[str, Any]:
        """Approve or deny a pending approval and auto-resume if approved."""
        if approval_id not in self.approvals:
            raise KeyError(f"Unknown approval_id: {approval_id}")
        decision = decision.strip().lower()
        if decision not in ("approve", "deny"):
            raise ValueError("decision must be 'approve' or 'deny'.")

        approval = self.approvals[approval_id]
        owner = self._approval_director(approval)
        if not trusted and not self._can_access({"director": owner}, director, None):
            raise KeyError(f"Unknown approval_id: {approval_id}")
        if approval["status"] != "pending":
            if approval.get("auto_denied"):
                session = self.sessions.get(approval["session_id"])
                return {
                    "approval": _compact_approval(approval),
                    "session": _compact_session(session) if session else None,
                    "resumed": False,
                    "summary": (
                        f"Approval {approval_id} was auto-denied when its session was stopped; "
                        "nothing was resumed."
                    ),
                }
            raise RuntimeError(
                f"Approval {approval_id} is already '{approval['status']}' and cannot be decided again."
            )

        now = _utc_now()
        approval["status"] = "approved" if decision == "approve" else "denied"
        approval["decided_at"] = now
        approval["note"] = note
        self._save_approvals()

        session_id = approval["session_id"]
        session = self.sessions.get(session_id)
        if not session:
            return {
                "approval": _compact_approval(approval),
                "session": None,
                "resumed": False,
                "summary": f"Approval {approval_id} {approval['status']}; its session no longer exists.",
            }

        if decision == "approve":
            if approval.get("action_type") == "mode_change":
                target_mode = str(approval["payload"].get("mode") or "default")
                old_mode = str(session.get("mode") or "default")
                session["mode"] = target_mode
                session["status"] = "completed" if session.get("status") == "waiting_approval" else session.get("status")
                session["pending_approval_id"] = None
                session["error"] = None
                session["updated_at"] = now
                self._append_log(
                    session_id,
                    {"kind": "mode_changed", "from": old_mode, "to": target_mode, "approval_id": approval_id},
                )
                self._save_sessions()
                prompt_text = str(approval.get("payload", {}).get("prompt") or "").strip()
                if prompt_text:
                    return await self.send(
                        prompt=prompt_text,
                        session_id=session_id,
                        mode=target_mode,
                        trusted=True,
                    )
                return {
                    "approval": _compact_approval(approval),
                    "session": _compact_session(self.sessions[session_id]),
                    "resumed": False,
                    "applied": True,
                    "summary": (
                        f"Approval {approval_id} approved; session {session_id} "
                        f"mode {old_mode} -> {target_mode}."
                    ),
                }
            if session.get("status") == "stopped":
                # The session was stopped while the approval was pending; approving must not revive it.
                session["pending_approval_id"] = None
                session["error"] = "Approval granted, but the session had already been stopped."
                self._save_sessions()
                self._append_log(
                    session_id,
                    {"kind": "approval_granted_no_resume", "approval_id": approval_id, "note": note},
                )
                return {
                    "approval": _compact_approval(approval),
                    "session": _compact_session(self.sessions[session_id]),
                    "resumed": False,
                    "summary": (
                        f"Approval {approval_id} granted, but session {session_id} was already stopped."
                    ),
                }
            prompt = str(approval["payload"]["prompt"])
            self._append_log(
                session_id,
                {"kind": "approval_granted", "approval_id": approval_id, "note": note},
            )
            self._schedule_turn(session_id, prompt)
        else:
            if approval.get("action_type") == "mode_change":
                session["pending_approval_id"] = None
                session["status"] = "completed" if session.get("status") == "waiting_approval" else session.get("status")
                session["error"] = f"Mode change denied: {note or approval['reason']}"
                session["updated_at"] = now
                self._append_log(
                    session_id,
                    {"kind": "mode_change_denied", "approval_id": approval_id, "note": note},
                )
                self._save_sessions()
                return {
                    "approval": _compact_approval(approval),
                    "session": _compact_session(self.sessions[session_id]),
                    "resumed": False,
                    "applied": False,
                    "summary": f"Approval {approval_id} denied; the mode was left unchanged.",
                }
            session["status"] = "stopped"
            session["pending_approval_id"] = None
            session["error"] = f"Approval denied: {note or approval['reason']}"
            session["updated_at"] = now
            self._append_log(
                session_id,
                {"kind": "approval_denied", "approval_id": approval_id, "note": note},
            )
            self._save_sessions()

        return {
            "approval": _compact_approval(approval),
            "session": _compact_session(self.sessions[session_id]),
            "resumed": decision == "approve",
            "applied": decision == "approve",
            "summary": (
                f"Approval {approval_id} {approval['status']}"
                + ("; session resumed." if decision == "approve" else "; session stopped.")
            ),
        }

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

    async def shutdown(self) -> None:
        """Terminate any active child processes cleanly on server exit."""
        await self.stop(stop_all=True)

    # -- the two callers' paths --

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

    async def call_tool(
        self,
        tool: str,
        args: dict[str, Any],
        director: str | None = None,
    ) -> dict[str, Any]:
        """A tool call from the model: policy, approval gates, and director scope apply."""
        name = str(tool)
        scope = args.get("scope")
        if name == "babysitter_spawn":
            tasks = args.get("tasks")
            if not tasks:
                tasks = [
                    {
                        "provider": args.get("provider", "claude"),
                        "prompt": args.get("prompt", ""),
                        "cwd": args.get("cwd"),
                        "model": args.get("model"),
                        "effort": args.get("effort"),
                        "name": args.get("name"),
                        "mode": args.get("mode"),
                        "tier": args.get("tier"),
                    }
                ]
            return await self.spawn(list(tasks), director=director)
        if name == "babysitter_status":
            return self.status(
                session_id=args.get("session_id"),
                provider=args.get("provider"),
                status_filter=args.get("status"),
                limit=int(args.get("limit", 100)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_approvals":
            return self.list_approvals(
                status_filter=str(args.get("status", "pending")),
                director=director,
                scope=scope,
            )
        if name == "babysitter_decide":
            return await self.decide_approval(
                approval_id=str(args["approval_id"]),
                decision=str(args["decision"]),
                note=args.get("note"),
                director=director,
                scope=scope,
                trusted=False,
            )
        if name == "babysitter_set_mode":
            return await self.set_mode(
                session_id=str(args["session_id"]),
                mode=str(args["mode"]),
                prompt=args.get("prompt"),
                trusted=False,
                director=director,
                scope=scope,
            )
        if name == "babysitter_send":
            return await self.send(
                prompt=str(args.get("prompt", "")),
                session_id=args.get("session_id"),
                provider=args.get("provider"),
                external_session_id=args.get("external_session_id"),
                cwd=args.get("cwd"),
                model=args.get("model"),
                effort=args.get("effort"),
                mode=args.get("mode"),
                trusted=False,
                tier=args.get("tier"),
                director=director,
                scope=scope,
            )
        if name == "babysitter_switch_model":
            return await self.switch_model(
                session_id=str(args["session_id"]),
                model=str(args["model"]),
                effort=args.get("effort"),
                prompt=args.get("prompt"),
                director=director,
                scope=scope,
            )
        if name == "babysitter_wait":
            raw_ids = args.get("session_ids") or []
            if isinstance(raw_ids, str):
                raw_ids = [raw_ids]
            return await self.wait(
                session_ids=[str(s) for s in raw_ids] or None,
                timeout_seconds=float(args.get("timeout_seconds", 300)),
                until=str(args.get("until", "all_done")),
                stop_on_approval=bool(args.get("stop_on_approval", True)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_logs":
            return self.logs(
                session_id=args.get("session_id"),
                external_log_path=args.get("external_log_path"),
                tail=int(args.get("tail", 40)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_stop":
            return await self.stop(
                session_id=args.get("session_id"),
                stop_all=bool(args.get("all", False)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_config":
            return await self.update_config(
                max_concurrent=args.get("max_concurrent"),
                permission_mode=args.get("permission_mode"),
                default_models=args.get("default_models"),
                default_modes=args.get("default_modes"),
                extra_allow_patterns=args.get("extra_allow_patterns"),
                extra_deny_patterns=args.get("extra_deny_patterns"),
                model_policy=args.get("model_policy"),
                notify_webhook_url=args.get("notify_webhook_url"),
                custom_providers=args.get("custom_providers"),
                update_repo=args.get("update_repo"),
                update_channel=args.get("update_channel"),
                update_auto_check=args.get("update_auto_check"),
                update_check_interval=args.get("update_check_interval"),
                max_turns=args.get("max_turns"),
                director_defaults=args.get("director_defaults"),
                trusted=False,
            )
        if name == "babysitter_inbox":
            return self.inbox(
                ack=bool(args.get("ack", False)),
                limit=int(args.get("limit", 50)),
                director=director,
                scope=scope,
            )
        if name == "babysitter_providers":
            probe = bool(args.get("probe", False))
            return await asyncio.to_thread(
                self.provider_report,
                args.get("provider"),
                probe,
            )
        if name == "babysitter_model":
            return self.resolve_model_report(
                provider=args.get("provider"),
                tier=args.get("tier"),
                model=args.get("model"),
                action=str(args.get("action") or "resolve"),
            )
        if name == "babysitter_update":
            return await self.handle_update(args, trusted=False)
        if name == "babysitter_discover":
            rows = await asyncio.to_thread(
                providers.discover_existing_sessions,
                args.get("provider"),
                int(args.get("limit", 30)),
            )
            by_provider: dict[str, int] = {}
            for row in rows:
                key = str(row.get("provider", "unknown"))
                by_provider[key] = by_provider.get(key, 0) + 1
            breakdown = ", ".join(f"{n} {p}" for p, n in sorted(by_provider.items()))
            return {
                "count": len(rows),
                "summary": f"Found {len(rows)} existing session(s)"
                + (f" ({breakdown})" if breakdown else ""),
                "sessions": rows,
            }
        raise ValueError(f"Unknown tool: {name}")

    async def user_action(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        """An action from the user (the panel): the risky-prompt gate is skipped."""
        name = str(action)
        if name == "stop":
            return await self.stop(
                session_id=args.get("session_id"),
                stop_all=bool(args.get("all", False)),
            )
        if name == "send":
            return await self.send(
                prompt=str(args.get("prompt", "")),
                session_id=args.get("session_id"),
                provider=args.get("provider"),
                external_session_id=args.get("external_session_id"),
                cwd=args.get("cwd"),
                model=args.get("model"),
                effort=args.get("effort"),
                mode=args.get("mode"),
                trusted=True,
                tier=args.get("tier"),
            )
        if name == "update":
            return await self.handle_update(args, trusted=True)
        if name == "inbox":
            return self.inbox(ack=bool(args.get("ack", False)), limit=int(args.get("limit", 50)))
        if name == "set_mode":
            return await self.set_mode(
                session_id=str(args["session_id"]),
                mode=str(args["mode"]),
                prompt=args.get("prompt"),
                trusted=True,
            )
        if name == "decide":
            return await self.decide_approval(
                approval_id=str(args["approval_id"]),
                decision=str(args["decision"]),
                note=args.get("note"),
                trusted=True,
            )
        if name == "config":
            return await self.update_config(
                max_concurrent=args.get("max_concurrent"),
                permission_mode=args.get("permission_mode"),
                default_models=args.get("default_models"),
                default_modes=args.get("default_modes"),
                extra_allow_patterns=args.get("extra_allow_patterns"),
                extra_deny_patterns=args.get("extra_deny_patterns"),
                model_policy=args.get("model_policy"),
                notify_webhook_url=args.get("notify_webhook_url"),
                custom_providers=args.get("custom_providers"),
                update_repo=args.get("update_repo"),
                update_channel=args.get("update_channel"),
                update_auto_check=args.get("update_auto_check"),
                update_check_interval=args.get("update_check_interval"),
                max_turns=args.get("max_turns"),
                director_defaults=args.get("director_defaults"),
                trusted=True,
            )
        raise ValueError(f"Unknown action: {name}")

    async def public_snapshot(self) -> dict[str, Any]:
        """What the panel reads: sessions, approvals and counts, all compact."""
        status = self.status(limit=200, scope="all")
        approvals = self.list_approvals(status_filter="all", scope="all")
        return {
            "sessions": status["sessions"],
            "approvals": approvals["approvals"],
            "counts": status["counts"],
            "active_slots": status["active_slots"],
            "max_concurrent": status["max_concurrent"],
            "fetched_at": _utc_now(),
        }
