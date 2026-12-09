"""Async session pool, state persistence, and approval queue for agent-babysitter."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import policy
import providers


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_state_dir() -> Path:
    override = os.environ.get("BABYSITTER_STATE_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "state"


_STATUS_ORDER = ("running", "waiting_approval", "queued", "completed", "failed", "stopped")

# Modes the agent may not switch to on its own: asking for one pauses for the
# user's approval. Empty while no mode turns approvals or sandboxing off.
GATED_MODES: tuple[str, ...] = ()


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

        self.config: dict[str, Any] = self._load_json(
            self.config_file,
            default={
                "max_concurrent": 16,
                "permission_mode": "acceptEdits",
                "default_models": {},
                "default_modes": {},
                "default_modes": {},
                "extra_allow_patterns": [],
                "extra_deny_patterns": [],
            },
        )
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
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    def _load_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        try:
            with path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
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

    async def spawn(self, tasks: list[dict[str, Any]]) -> dict[str, Any]:
        """Spawn one or many headless agent sessions."""
        created: list[dict[str, Any]] = []
        for idx, spec in enumerate(tasks):
            provider = str(spec.get("provider", "claude")).strip().lower()
            if provider not in providers.SUPPORTED_PROVIDERS:
                raise ValueError(
                    f"Task {idx}: unsupported provider '{provider}'. "
                    f"Expected one of {providers.SUPPORTED_PROVIDERS}."
                )
            prompt = str(spec.get("prompt", "")).strip()
            if not prompt:
                raise ValueError(f"Task {idx}: 'prompt' is required.")

            cwd = str(spec.get("cwd") or os.getcwd())
            model = spec.get("model") or self.config.get("default_models", {}).get(provider)
            effort = spec.get("effort")
            name = spec.get("name") or f"{provider}-{uuid.uuid4().hex[:6]}"
            external_session_id = spec.get("external_session_id")
            mode = str(spec.get("mode") or self._default_mode(provider))
            # Refuse a mode this provider cannot express before anything starts.
            providers.mode_flags(provider, mode)
            session_id = f"ses_{uuid.uuid4().hex[:10]}"
            now = _utc_now()

            session = {
                "id": session_id,
                "name": name,
                "provider": provider,
                "cwd": cwd,
                "mode": mode,
                "model": model,
                "effort": effort,
                "external_session_id": external_session_id,
                "status": "queued",
                "created_at": now,
                "updated_at": now,
                "last_message": "",
                "exit_code": None,
                "error": None,
                "pending_approval_id": None,
                "turns": 0,
            }
            self.sessions[session_id] = session
            self._append_log(session_id, {"kind": "prompt", "text": prompt, "model": model})

            decision = self._evaluate_prompt(prompt, cwd)
            if decision.action == "pause":
                approval = self._create_approval(
                    session_id=session_id,
                    action_type="spawn_prompt",
                    reason=decision.reason,
                    payload={
                        "provider": provider,
                        "cwd": cwd,
                        "prompt": prompt,
                        "model": model,
                        "effort": effort,
                    },
                )
                session["status"] = "waiting_approval"
                session["pending_approval_id"] = approval["approval_id"]
                session["error"] = decision.reason
                self._append_log(
                    session_id,
                    {
                        "kind": "approval_paused",
                        "approval_id": approval["approval_id"],
                        "reason": decision.reason,
                        "rule": decision.matched_rule,
                    },
                )
            else:
                self._schedule_turn(session_id, prompt)

            created.append(dict(session))

        self._save_sessions()
        paused = [s for s in created if s.get("status") == "waiting_approval"]
        summary = f"Spawned {len(created)} session(s)"
        if paused:
            summary += (
                f"; {len(paused)} need approval"
                f" (first: {paused[0].get('pending_approval_id')})"
            )
        summary += f" | {_counts_line(self._status_counts(), self._active_slots, int(self.config.get('max_concurrent', 16)))}"
        return {
            "spawned": len(created),
            "summary": summary,
            "sessions": [_compact_session(s) for s in created],
        }

    def _default_mode(self, provider: str) -> str:
        """The mode a new session gets: the configured one, else the provider's default."""
        configured = (self.config.get("default_modes") or {}).get(provider)
        if configured:
            return str(configured)
        return providers.DEFAULT_MODE.get(provider, "default")

    def _schedule_turn(self, session_id: str, prompt: str) -> None:
        session = self.sessions[session_id]
        session["status"] = "queued"
        session["error"] = None
        session["pending_approval_id"] = None
        session["updated_at"] = _utc_now()
        self._save_sessions()

        task = asyncio.create_task(self._run_turn_with_pool(session_id, prompt))
        self._tasks[session_id] = task

    async def _acquire_slot(self) -> None:
        async with self._slot_cond:
            while self._active_slots >= int(self.config.get("max_concurrent", 16)):
                await self._slot_cond.wait()
            self._active_slots += 1

    async def _release_slot(self) -> None:
        async with self._slot_cond:
            self._active_slots = max(0, self._active_slots - 1)
            self._slot_cond.notify_all()

    async def _run_turn_with_pool(self, session_id: str, prompt: str) -> None:
        try:
            await self._acquire_slot()
            try:
                await self._execute_turn(session_id, prompt)
            finally:
                await self._release_slot()
        except asyncio.CancelledError:
            session = self.sessions.get(session_id)
            if session and session.get("status") in ("queued", "running"):
                session["status"] = "stopped"
                session["updated_at"] = _utc_now()
                self._save_sessions()
            raise
        finally:
            self._tasks.pop(session_id, None)

    async def _execute_turn(self, session_id: str, prompt: str) -> None:
        session = self.sessions[session_id]
        session["status"] = "running"
        session["updated_at"] = _utc_now()
        session["turns"] = int(session.get("turns", 0)) + 1
        self._save_sessions()

        cwd = session["cwd"]
        if not os.path.isdir(cwd):
            session["status"] = "failed"
            session["error"] = f"Working directory does not exist: {cwd}"
            session["updated_at"] = _utc_now()
            self._append_log(session_id, {"kind": "error", "text": session["error"]})
            self._save_sessions()
            return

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
            session["exit_code"] = rc
            session["updated_at"] = _utc_now()

            if session.get("status") == "stopped":
                pass
            elif rc == 0:
                session["status"] = "completed"
                session["error"] = None
            else:
                session["status"] = "failed"
                tail_err = "\n".join(stderr_chunks[-5:]) if stderr_chunks else f"Process exited with code {rc}."
                session["error"] = tail_err[:1000]
        except Exception as exc:
            session["status"] = "failed"
            session["error"] = str(exc)
            session["updated_at"] = _utc_now()
            self._append_log(session_id, {"kind": "error", "text": str(exc)})
        finally:
            self._procs.pop(session_id, None)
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
        else:
            if not provider or not external_session_id:
                raise ValueError(
                    "Provide either 'session_id' or both 'provider' and 'external_session_id'."
                )
            provider = provider.lower()
            if provider not in providers.SUPPORTED_PROVIDERS:
                raise ValueError(f"Unsupported provider: {provider}")
            session_id = f"ses_{uuid.uuid4().hex[:10]}"
            now = _utc_now()
            session = {
                "id": session_id,
                "name": f"{provider}-{external_session_id[:8]}",
                "provider": provider,
                "cwd": cwd or os.getcwd(),
                "model": model or self.config.get("default_models", {}).get(provider),
                "effort": effort,
                "external_session_id": external_session_id,
                "status": "queued",
                "created_at": now,
                "updated_at": now,
                "last_message": "",
                "exit_code": None,
                "error": None,
                "pending_approval_id": None,
                "turns": 0,
            }
            self.sessions[session_id] = session

        if model is not None:
            session["model"] = model
        if effort is not None:
            session["effort"] = effort
        if cwd is not None:
            session["cwd"] = cwd
        if mode is not None:
            providers.mode_flags(str(session.get("provider", "mock")), mode)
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
                    "cwd": session["cwd"],
                    "prompt": prompt,
                    "model": session.get("model"),
                    "effort": session.get("effort"),
                },
            )
            session["status"] = "waiting_approval"
            session["pending_approval_id"] = approval["approval_id"]
            session["error"] = decision.reason
            session["updated_at"] = _utc_now()
            self._save_sessions()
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
    ) -> dict[str, Any]:
        """Put a session in `mode`, from its next turn.

        A gated mode asked for by the agent pauses for the user's approval;
        `trusted` (the user's own call from the panel) applies at once.
        """
        if session_id not in self.sessions:
            raise KeyError(f"Unknown session_id: {session_id}")
        session = self.sessions[session_id]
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
                    "cwd": session.get("cwd"),
                    "prompt": prompt or "",
                    "model": session.get("model"),
                    "effort": session.get("effort"),
                    "mode": mode,
                    "old_mode": old_mode,
                    "session_id": session_id,
                },
            )
            session["status"] = "waiting_approval"
            session["pending_approval_id"] = approval["approval_id"]
            session["error"] = approval["reason"]
            session["updated_at"] = _utc_now()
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
    ) -> dict[str, Any]:
        """Update a session's model/effort and optionally trigger a continuation turn."""
        if session_id not in self.sessions:
            raise KeyError(f"Unknown session_id: {session_id}")
        session = self.sessions[session_id]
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
            return await self.send(prompt=prompt, session_id=session_id, model=model, effort=effort)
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
    ) -> dict[str, Any]:
        """Return session list and summary counts."""
        if session_id:
            if session_id not in self.sessions:
                raise KeyError(f"Unknown session_id: {session_id}")
            session = dict(self.sessions[session_id])
            return {"session": session, "summary": _session_line(session)}

        items = list(self.sessions.values())
        if provider:
            items = [s for s in items if s.get("provider") == provider.lower()]
        if status_filter:
            items = [s for s in items if s.get("status") == status_filter]
        items.sort(key=lambda s: s.get("updated_at") or "", reverse=True)

        counts = self._status_counts()

        return {
            "total": len(self.sessions),
            "active_slots": self._active_slots,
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
    ) -> dict[str, Any]:
        """Read the last `tail` events for a managed session or external log file."""
        if external_log_path:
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

        log_file = self.logs_dir / f"{session_id}.jsonl"
        if not log_file.is_file():
            return {
                "session_id": session_id,
                "summary": f"No log events yet for session {session_id}",
                "events": [],
            }
        with log_file.open("r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        events: list[dict[str, Any]] = []
        for raw in lines[-tail:]:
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
    ) -> dict[str, Any]:
        """Block until watched sessions finish, need approval, or the timeout elapses."""
        if until not in ("all_done", "any_done", "any_approval"):
            raise ValueError("until must be 'all_done', 'any_done', or 'any_approval'.")

        if session_ids:
            for sid in session_ids:
                if sid not in self.sessions:
                    raise KeyError(f"Unknown session_id: {sid}")
            targets = list(session_ids)
        else:
            targets = [
                sid
                for sid, s in self.sessions.items()
                if s.get("status") in ("queued", "running", "waiting_approval")
            ]

        if not targets:
            return {
                "waited_seconds": 0.0,
                "timed_out": False,
                "reason": "no_active_sessions",
                "sessions": [],
                "counts": self._status_counts(),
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
        counts = self._status_counts()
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

    def _status_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for s in self.sessions.values():
            st = str(s.get("status", "unknown"))
            counts[st] = counts.get(st, 0) + 1
        return counts

    async def stop(self, session_id: str | None = None, stop_all: bool = False) -> dict[str, Any]:
        """Stop one session or all queued/running sessions."""
        targets: list[str]
        if stop_all:
            targets = [
                sid
                for sid, s in self.sessions.items()
                if s.get("status") in ("queued", "running", "waiting_approval")
            ]
        elif session_id:
            if session_id not in self.sessions:
                raise KeyError(f"Unknown session_id: {session_id}")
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
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    proc.kill()
            task = self._tasks.get(sid)
            if task and not task.done():
                task.cancel()
            self._append_log(sid, {"kind": "stopped", "text": "Stopped by babysitter."})
            stopped_ids.append(sid)

        self._save_sessions()
        return {
            "stopped": stopped_ids,
            "summary": f"Stopped {len(stopped_ids)} session(s): {', '.join(stopped_ids) or 'none'}",
        }

    def list_approvals(self, status_filter: str = "pending") -> dict[str, Any]:
        """List pending or all risky approval requests."""
        items = list(self.approvals.values())
        if status_filter and status_filter != "all":
            items = [a for a in items if a.get("status") == status_filter]
        # Newest first, then pending items pulled to the front.
        items.sort(key=lambda a: a.get("created_at") or "", reverse=True)
        items.sort(key=lambda a: 0 if a.get("status") == "pending" else 1)
        compact = [_compact_approval(a) for a in items]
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
    ) -> dict[str, Any]:
        """Approve or deny a pending approval and auto-resume if approved."""
        if approval_id not in self.approvals:
            raise KeyError(f"Unknown approval_id: {approval_id}")
        decision = decision.strip().lower()
        if decision not in ("approve", "deny"):
            raise ValueError("decision must be 'approve' or 'deny'.")

        approval = self.approvals[approval_id]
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
    ) -> dict[str, Any]:
        """Get or update manager configuration."""
        if max_concurrent is not None:
            if max_concurrent < 1 or max_concurrent > 256:
                raise ValueError("max_concurrent must be between 1 and 256.")
            self.config["max_concurrent"] = int(max_concurrent)
            async with self._slot_cond:
                self._slot_cond.notify_all()
        if permission_mode is not None:
            self.config["permission_mode"] = str(permission_mode)
        if default_models is not None:
            merged = dict(self.config.get("default_models", {}))
            merged.update(default_models)
            self.config["default_models"] = merged
        if extra_allow_patterns is not None:
            self.config["extra_allow_patterns"] = list(extra_allow_patterns)
        if extra_deny_patterns is not None:
            self.config["extra_deny_patterns"] = list(extra_deny_patterns)

        self._save_config()
        return {
            **self.config,
            "summary": (
                f"Config: max_concurrent={self.config.get('max_concurrent')}, "
                f"permission_mode={self.config.get('permission_mode')}, "
                f"default_models={self.config.get('default_models') or '{}'}, "
                f"custom rules: {len(self.config.get('extra_allow_patterns') or [])} allow / "
                f"{len(self.config.get('extra_deny_patterns') or [])} deny"
            ),
        }

    async def shutdown(self) -> None:
        """Terminate any active child processes cleanly on server exit."""
        await self.stop(stop_all=True)

    # -- the two callers' paths --

    async def call_tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """A tool call from the model: policy and approval gates apply."""
        name = str(tool)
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
                    }
                ]
            return await self.spawn(list(tasks))
        if name == "babysitter_status":
            return self.status(
                session_id=args.get("session_id"),
                provider=args.get("provider"),
                status_filter=args.get("status"),
                limit=int(args.get("limit", 100)),
            )
        if name == "babysitter_approvals":
            return self.list_approvals(status_filter=str(args.get("status", "pending")))
        if name == "babysitter_decide":
            return await self.decide_approval(
                approval_id=str(args["approval_id"]),
                decision=str(args["decision"]),
                note=args.get("note"),
            )
        if name == "babysitter_set_mode":
            return await self.set_mode(
                session_id=str(args["session_id"]),
                mode=str(args["mode"]),
                prompt=args.get("prompt"),
                trusted=False,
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
            )
        if name == "babysitter_switch_model":
            return await self.switch_model(
                session_id=str(args["session_id"]),
                model=str(args["model"]),
                effort=args.get("effort"),
                prompt=args.get("prompt"),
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
            )
        if name == "babysitter_logs":
            return self.logs(
                session_id=args.get("session_id"),
                external_log_path=args.get("external_log_path"),
                tail=int(args.get("tail", 40)),
            )
        if name == "babysitter_stop":
            return await self.stop(
                session_id=args.get("session_id"),
                stop_all=bool(args.get("all", False)),
            )
        if name == "babysitter_config":
            return await self.update_config(
                max_concurrent=args.get("max_concurrent"),
                permission_mode=args.get("permission_mode"),
                default_models=args.get("default_models"),
                default_modes=args.get("default_modes"),
                extra_allow_patterns=args.get("extra_allow_patterns"),
                extra_deny_patterns=args.get("extra_deny_patterns"),
            )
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
            )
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
            )
        raise ValueError(f"Unknown action: {name}")

    async def public_snapshot(self) -> dict[str, Any]:
        """What the panel reads: sessions, approvals and counts, all compact."""
        status = self.status(limit=200)
        approvals = self.list_approvals(status_filter="all")
        return {
            "sessions": status["sessions"],
            "approvals": approvals["approvals"],
            "counts": status["counts"],
            "active_slots": status["active_slots"],
            "max_concurrent": status["max_concurrent"],
            "fetched_at": _utc_now(),
        }
