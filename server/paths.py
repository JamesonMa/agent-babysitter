"""Shared filesystem paths for agent-babysitter.

Installed trees (Claude plugin, Antigravity plugin, master copy) and the board
must agree on ONE state directory so co-directors share a daemon and session
store. Development checkouts (with ``.git``) keep their own ``state/``.
"""

from __future__ import annotations

import os
from pathlib import Path


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def shared_state_dir(home: Path | str | None = None) -> Path:
    """The user-wide state directory shared by every installed plugin copy."""
    base = Path(home) if home else Path.home()
    return base / ".agent-babysitter" / "state"


def default_state_dir() -> Path:
    """Resolve state dir: env override > dev checkout > shared user state."""
    override = os.environ.get("BABYSITTER_STATE_DIR")
    if override:
        return Path(override)
    root = project_root()
    if (root / ".git").exists():
        return root / "state"
    return shared_state_dir()
