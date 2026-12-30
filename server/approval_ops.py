"""Approval queue for SessionManager: create, list, decide."""

from __future__ import annotations

import uuid
from typing import Any

from records import _compact_approval, _compact_session, _utc_now


class ApprovalMixin:
    """Approval queue for SessionManager: create, list, decide."""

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

    def _approval_director(self, approval: dict[str, Any]) -> str | None:
        payload = approval.get("payload") or {}
        direct = str(payload.get("director") or "").strip().lower()
        if direct:
            return direct
        session = self.sessions.get(str(approval.get("session_id") or ""))
        if session:
            return self._session_director(session)
        return None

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
            if approval.get("action_type") == "swarm_dm":
                # A gated peer message. Approving lets the member work on it;
                # the member stays live afterwards, because a swarm member is
                # idle-but-resumable rather than finished.
                swarm_id = str(approval.get("payload", {}).get("swarm_id") or "")
                swarm = self.swarm_store.find(swarm_id) if swarm_id else None
                if swarm_id and (not swarm or swarm.get("closed")):
                    # The swarm was closed — or has gone away entirely — while
                    # the message waited. Do not restart a member of a swarm
                    # that no longer exists.
                    session["pending_approval_id"] = None
                    session["status"] = "stopped"
                    session["error"] = "The swarm was closed before the message was approved."
                    session["updated_at"] = now
                    self._save_sessions()
                    self._append_log(
                        session_id,
                        {"kind": "approval_granted_no_resume", "approval_id": approval_id, "note": note},
                    )
                    return {
                        "approval": _compact_approval(approval),
                        "session": _compact_session(self.sessions[session_id]),
                        "resumed": False,
                        "summary": "Approval granted, but the swarm had already been closed or removed.",
                    }
                if session.get("status") == "stopped":
                    session["pending_approval_id"] = None
                    session["error"] = "Approval granted, but the member had already been stopped."
                    self._save_sessions()
                    self._append_log(
                        session_id,
                        {"kind": "approval_granted_no_resume", "approval_id": approval_id, "note": note},
                    )
                    return {
                        "approval": _compact_approval(approval),
                        "session": _compact_session(self.sessions[session_id]),
                        "resumed": False,
                        "summary": "Approval granted, but the swarm member had already been stopped.",
                    }
                prompt = str(approval["payload"]["prompt"])
                paused_here = session.get("pending_approval_id") == approval_id
                member_busy = (not paused_here) and session.get("status") in (
                    "queued", "running", "waiting_approval"
                )
                if member_busy:
                    # The member was busy when the risky message arrived. Release
                    # it for the normal pending drain; delivery charges the turn.
                    session["error"] = None
                    session["updated_at"] = now
                    self._save_sessions()
                    self._append_log(
                        session_id,
                        {"kind": "approval_granted", "approval_id": approval_id, "note": note},
                    )
                    self._swarm_release_message(
                        swarm,
                        str(approval.get("payload", {}).get("dm_id") or ""),
                        mark_read=False,
                    )
                    self._notify_swarm_dm_result(approval, approved=True, note=note)
                    return {
                        "approval": _compact_approval(approval),
                        "session": _compact_session(self.sessions[session_id]),
                        "resumed": False,
                        "applied": True,
                        "summary": (
                            f"Approval {approval_id} approved; the message will be delivered "
                            "when the member is free."
                        ),
                    }
                if not self.swarm_store.consume_turn(swarm):
                    session["pending_approval_id"] = None
                    session["updated_at"] = now
                    self._append_log(
                        session_id,
                        {
                            "kind": "approval_granted_no_resume",
                            "approval_id": approval_id,
                            "note": "Turn budget exhausted.",
                        },
                    )
                    await self._close_swarm(swarm, "Turn budget exhausted.")
                    return {
                        "approval": _compact_approval(approval),
                        "session": _compact_session(self.sessions[session_id]),
                        "resumed": False,
                        "summary": (
                            "Approval granted, but the swarm's turn budget was exhausted; "
                            "the swarm was closed."
                        ),
                    }
                session["pending_approval_id"] = None
                session["error"] = None
                session["updated_at"] = now
                self._append_log(
                    session_id,
                    {"kind": "approval_granted", "approval_id": approval_id, "note": note},
                )
                # The held message becomes readable now that it is approved.
                self._swarm_release_message(swarm, str(approval.get("payload", {}).get("dm_id") or ""))
                self._schedule_turn(session_id, prompt)
                self._notify_swarm_dm_result(approval, approved=True, note=note)
                return {
                    "approval": _compact_approval(approval),
                    "session": _compact_session(self.sessions[session_id]),
                    "resumed": True,
                    "applied": True,
                    "summary": (
                        f"Approval {approval_id} approved; the swarm member is now "
                        "working on the message."
                    ),
                }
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
            if session.get("swarm_id"):
                try:
                    await self._charge_swarm_turn(session)
                except RuntimeError as exc:
                    session["pending_approval_id"] = None
                    session["updated_at"] = now
                    self._save_sessions()
                    self._append_log(
                        session_id,
                        {
                            "kind": "approval_granted_no_resume",
                            "approval_id": approval_id,
                            "note": str(exc),
                        },
                    )
                    return {
                        "approval": _compact_approval(approval),
                        "session": _compact_session(self.sessions[session_id]),
                        "resumed": False,
                        "summary": f"Approval {approval_id} granted, but {exc}",
                    }
            self._append_log(
                session_id,
                {"kind": "approval_granted", "approval_id": approval_id, "note": note},
            )
            self._schedule_turn(session_id, prompt)
        else:
            if approval.get("action_type") == "swarm_dm":
                # A denied peer message must not end the member. Only a member
                # that was paused for this approval goes back to live; a busy
                # member keeps running its current turn.
                paused_here = session.get("pending_approval_id") == approval_id
                if paused_here:
                    session["pending_approval_id"] = None
                    session["status"] = "live"
                    session["error"] = f"Message denied: {note or approval['reason']}"
                    session["finished_at"] = None
                    session["updated_at"] = now
                self._append_log(
                    session_id,
                    {"kind": "approval_denied", "approval_id": approval_id, "note": note},
                )
                self._save_sessions()
                # The message stays held: a denied message must never reach
                # the recipient, not even on a later turn.
                self._swarm_refuse_message(approval)
                self._notify_swarm_dm_result(approval, approved=False, note=note)
                # The member is live again; deliver any other DMs that were
                # queued behind the gated one.
                swarm_id = str(approval.get("payload", {}).get("swarm_id") or "")
                swarm = self.swarm_store.find(swarm_id) if swarm_id else None
                if swarm and not swarm.get("closed"):
                    member_name = str(approval.get("payload", {}).get("swarm_member") or "")
                    member = (swarm.get("members") or {}).get(member_name)
                    if member:
                        await self._swarm_drain_pending(swarm, member)
                return {
                    "approval": _compact_approval(approval),
                    "session": _compact_session(self.sessions[session_id]),
                    "resumed": False,
                    "applied": False,
                    "summary": (
                        f"Approval {approval_id} denied; the message was not delivered."
                    ),
                }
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
