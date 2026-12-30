"""Session status, logs, waiting, stopping, and inbox queries for SessionManager."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import providers
from records import _compact_session, _counts_line, _session_line, _utc_now

LOG_EVENT_TEXT_LIMIT = 500


def _clip_log_event(event: dict[str, Any], limit: int = LOG_EVENT_TEXT_LIMIT) -> dict[str, Any]:
    """Clip one log event's text so a tool response cannot balloon."""
    out = dict(event)
    text = out.get("text")
    if isinstance(text, str) and len(text) > limit:
        out["text"] = text[:limit].rstrip() + f"… (+{len(text) - limit} chars clipped)"
    return out


class SessionOpsMixin:
    """Status, logs, wait, stop, and inbox operations."""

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
        tail: int = 20,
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
            events = [_clip_log_event(ev) for ev in events if isinstance(ev, dict)]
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
                parsed = json.loads(raw)
                events.append(_clip_log_event(parsed) if isinstance(parsed, dict) else {"kind": "raw", "text": raw})
            except json.JSONDecodeError:
                events.append(_clip_log_event({"kind": "raw", "text": raw}))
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
        """Stop one session or all queued/running/live sessions (scoped to director)."""
        targets: list[str]
        if stop_all:
            targets = [
                sid
                for sid, s in self.sessions.items()
                if s.get("status") in ("queued", "running", "waiting_approval", "live")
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
            # A session that already finished is not stopped again: a retried
            # or racing stop must not relabel a completed result as stopped.
            if session.get("status") in ("completed", "failed", "stopped"):
                continue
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
