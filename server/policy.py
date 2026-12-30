"""Risky-action policy engine for agent-babysitter.

Safe workspace actions (reads, edits, builds, tests, normal git commands) are
allowed automatically. Destructive filesystem operations, force pushes,
hard resets, privilege/system commands, and destructive paths outside the
session workspace pause the session and queue an approval request for the user.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class PolicyDecision:
    """Result of evaluating a prompt or command against safety rules."""

    action: str  # "allow" or "pause"
    reason: str
    matched_rule: str | None = None


DEFAULT_RISKY_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "recursive_delete",
        re.compile(
            r"(?:"
            r"\brm\s+-[a-z]*r[a-z]*\b"
            r"|\brm\s+--recursive\b"
            r"|\bdel\s+/(?:s|q)\b"
            r"|\brmdir\s+/s\b"
            r"|\brd\s+/s\b"
            r"|\bRemove-Item\b[^\n]*-Recurse"
            r"|\bformat\s+[a-zA-Z]:"
            r"|\bdiskpart\b"
            r"|\bfind\b[^\n]*\s-delete\b"
            r")",
            re.IGNORECASE,
        ),
        "Destructive recursive delete or disk format command detected.",
    ),
    (
        "git_force_push",
        re.compile(
            r"\bgit\b[^\n]*?\bpush\b[^\n]*"
            r"(?:--force\b|--force-with-lease\b|-f\b|\s\+[0-9a-zA-Z_][^\s]*)",
            re.IGNORECASE,
        ),
        "Force git push can overwrite remote history.",
    ),
    (
        "git_destructive_reset",
        re.compile(
            r"\bgit\b[^\n]*?\b"
            r"(?:reset\s+--hard|clean\s+-[^\n]*(?:f[^\n]*d|d[^\n]*f))",
            re.IGNORECASE,
        ),
        "Destructive git reset/clean can discard uncommitted work.",
    ),
    (
        "system_privilege",
        re.compile(
            r"(?:\b(?:shutdown|restart-computer|stop-computer|reg\s+delete|"
            r"net\s+user|takeown|icacls|runas|sudo|mkfs)\b"
            r"|\bchmod\b[^\n]*\b777\b"
            r"|\bchown\b[^\n]*\s-R\b)",
            re.IGNORECASE,
        ),
        "System-level or privilege-changing command detected.",
    ),
    (
        "disk_wipe",
        re.compile(
            r"(?:\bdd\b[^\n]*\bof=/dev/|"
            r"\bwipefs\b|"
            r"\bcipher\s+/w\b)",
            re.IGNORECASE,
        ),
        "Low-level disk wipe/overwrite command detected.",
    ),
)

_DESTRUCTIVE_VERBS = re.compile(
    r"\b(?:rm|del|erase|rmdir|rd|Remove-Item|unlink|shred|mv|move|Move-Item|truncate)\b",
    re.IGNORECASE,
)

_SYSTEM_PATHS = re.compile(
    r"(?:[a-zA-Z]:[\\/](?:Windows|Program Files(?:\s*\(x86\))?|ProgramData|System32)|"
    r"(?:^|\s)/(?:etc|usr|bin|sbin|boot|sys|proc|dev)/|"
    r"\\\\[^\s\\/]+[\\/][^\s\\/]+)",
    re.IGNORECASE,
)

_ABS_WIN_PATH = re.compile(r"([a-zA-Z]:[\\/][^\s\"'`;|&]+|\\\\[^\s\"'`;|&]+)")
_QUOTED_WIN_PATH = re.compile(r'"([a-zA-Z]:[\\/][^"]+)"')
_PS_PROVIDER_PATH = re.compile(
    r"((?:HKLM|HKCU|HKCR|HKU|HKCC|Registry|Cert|Env|Variable):[\\/][^\s\"'`;|&]+)",
    re.IGNORECASE,
)
# Shell redirections (`>/tmp/x`, `2>/tmp/x`, `&>/tmp/x`) and parameter
# expansions (`${OUT:-/tmp/x}`) can put an absolute path immediately after
# punctuation. Match a `/` preceded by anything except a word character, a
# slash, `.` (relative `./x` or `a/./b`), `}`/`)` (`${PWD}/x`, `$(pwd)/x`),
# or a Windows drive colon (`C:/...`) so all forms are caught without
# misreading relative or drive-letter paths as POSIX absolutes.
_ABS_POSIX_PATH = re.compile(
    r"""(?<![A-Za-z0-9_/.})])(?<![A-Za-z]:)(/(?:[^\s"'`;|&<>]+))"""
)


def _is_within_cwd(target_str: str, cwd_path: Path) -> bool:
    """Return True when target_str resolves inside cwd_path."""
    try:
        resolved_target = Path(target_str).resolve(strict=False)
        resolved_cwd = cwd_path.resolve(strict=False)
        resolved_target.relative_to(resolved_cwd)
        return True
    except (ValueError, OSError):
        pass
    # Windows drive paths cannot be resolved against a POSIX cwd; compare
    # them as strings (case-insensitive, either slash direction).
    target = str(target_str).replace("\\", "/").rstrip("/").lower()
    base = str(cwd_path).replace("\\", "/").rstrip("/").lower()
    if re.match(r"^[a-z]:/", target) and re.match(r"^[a-z]:/", base):
        return target == base or target.startswith(base + "/")
    return False


def _compile_custom(patterns: Iterable[str] | None) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    if not patterns:
        return compiled
    for idx, pat in enumerate(patterns):
        if not pat:
            continue
        try:
            compiled.append((f"custom_{idx}", re.compile(pat, re.IGNORECASE)))
        except re.error:
            # Treat invalid regex as literal substring match.
            compiled.append((f"custom_{idx}", re.compile(re.escape(pat), re.IGNORECASE)))
    return compiled


def evaluate(
    prompt: str,
    cwd: str | None = None,
    extra_allow_patterns: Iterable[str] | None = None,
    extra_deny_patterns: Iterable[str] | None = None,
) -> PolicyDecision:
    """Evaluate whether a prompt/command is safe to auto-approve or must pause."""
    text = prompt or ""

    for rule_name, regex in _compile_custom(extra_deny_patterns):
        if regex.search(text):
            return PolicyDecision(
                action="pause",
                reason=f"Matched custom deny policy rule ({regex.pattern}).",
                matched_rule=rule_name,
            )

    for _, regex in _compile_custom(extra_allow_patterns):
        if regex.search(text):
            return PolicyDecision(
                action="allow",
                reason="Matched custom allow policy rule.",
                matched_rule=None,
            )

    for rule_name, regex, reason in DEFAULT_RISKY_RULES:
        if regex.search(text):
            return PolicyDecision(
                action="pause",
                reason=reason,
                matched_rule=rule_name,
            )

    if _SYSTEM_PATHS.search(text) and _DESTRUCTIVE_VERBS.search(text):
        return PolicyDecision(
            action="pause",
            reason="Destructive operation targeting a system directory.",
            matched_rule="system_path_destructive",
        )

    if _DESTRUCTIVE_VERBS.search(text):
        if re.search(r"(?:^|[\s/\\\"'])\.\.(?:[/\\]|$)", text):
            return PolicyDecision(
                action="pause",
                reason="Destructive operation uses parent-directory traversal ('..').",
                matched_rule="outside_workspace_traversal",
            )
        if cwd:
            cwd_path = Path(cwd)
            candidates = list(_ABS_WIN_PATH.findall(text)) + list(_QUOTED_WIN_PATH.findall(text)) + list(_PS_PROVIDER_PATH.findall(text))
            for match in candidates:
                if not _is_within_cwd(match, cwd_path):
                    return PolicyDecision(
                        action="pause",
                        reason=f"Destructive operation targets path outside workspace: {match}",
                        matched_rule="outside_workspace_path",
                    )
            if os.name != "nt":
                for match in _ABS_POSIX_PATH.findall(text):
                    if not _is_within_cwd(match, cwd_path):
                        return PolicyDecision(
                            action="pause",
                            reason=f"Destructive operation targets path outside workspace: {match}",
                            matched_rule="outside_workspace_path",
                        )

    return PolicyDecision(
        action="allow",
        reason="Safe workspace action; auto-approved.",
        matched_rule=None,
    )
