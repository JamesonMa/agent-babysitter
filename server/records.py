"""Small shared record helpers for SessionManager and its mixins."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)


def _usage_values(usage: Any) -> dict[str, Any]:
    """Normalized token/cost totals from a session usage record."""
    src = usage if isinstance(usage, dict) else {}
    vals: dict[str, Any] = {key: max(0, int(src.get(key) or 0)) for key in USAGE_KEYS}
    total = sum(vals[key] for key in USAGE_KEYS)
    if total <= 0 and src.get("total_tokens"):
        total = max(0, int(src.get("total_tokens") or 0))
    vals["total_tokens"] = total
    cost = src.get("cost_usd")
    vals["cost_usd"] = (
        float(cost)
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0
        else 0.0
    )
    return vals


def _compact_usage(usage: Any) -> dict[str, Any] | None:
    vals = _usage_values(usage)
    if not vals["total_tokens"] and not vals["cost_usd"]:
        return None
    return vals


_STATUS_ORDER = (
    "running",
    "waiting_approval",
    "queued",
    "live",
    "completed",
    "failed",
    "stopped",
)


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
        "swarm_id": session.get("swarm_id"),
        "swarm_member": session.get("swarm_member"),
        "usage": _compact_usage(session.get("usage")),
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
    usage = _compact_usage(session.get("usage"))
    if usage:
        parts.append(f"tokens={usage['total_tokens']}")
        if usage.get("cost_usd"):
            parts.append(f"cost=${usage['cost_usd']:.4f}")
    return " | ".join(parts)


def _counts_line(counts: dict[str, int], active_slots: int, max_concurrent: int) -> str:
    """One-line status summary, most urgent first."""
    ordered = [f"{n} {st}" for st in _STATUS_ORDER for n in [counts.get(st, 0)] if n]
    extra = [f"{n} {st}" for st, n in counts.items() if st not in _STATUS_ORDER and n]
    parts = ordered + extra
    head = ", ".join(parts) if parts else "no sessions"
    return f"{head} | slots {active_slots}/{max_concurrent}"
