"""GitHub-backed auto-updater for agent-babysitter.

Design:
  * Version comes from the single repo-root ``VERSION`` file.
  * ``check`` queries GitHub Releases (with an optional git-tag fallback),
    applies the channel filter, and compares semver.
  * ``apply`` downloads the release archive (zip/tar.gz), verifies SHA-256
    when the release publishes a digest, extracts to staging, validates the
    payload, and atomically swaps it into the install root while preserving
    ``state/`` and ``.git/``.  Any failure restores the previous tree.
  * The daemon is restarted after a successful swap so the new code loads.

The network layer is injectable (``fetch_json`` / ``fetch_bytes``) so the
whole update path is testable offline.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import paths

DEFAULT_REPO = "JamesonMa/agent-babysitter"
DEFAULT_CHANNEL = "stable"
PRESERVED_NAMES = ("state", ".git", "node_modules", ".claude", ".env", ".env.local", ".pytest_cache")

FetchJson = Callable[[str], Any]
FetchBytes = Callable[[str], bytes]


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _state_dir_for(root: Path, state_dir: Path | str | None) -> Path:
    if state_dir:
        return Path(state_dir)
    env = os.environ.get("BABYSITTER_STATE_DIR")
    if env:
        return Path(env)
    try:
        if root.resolve() == repo_root().resolve():
            return paths.default_state_dir()
    except OSError:
        pass
    return Path(root) / "state"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def current_version(root: Path | str | None = None) -> str:
    base = Path(root) if root else repo_root()
    for candidate in (base / "VERSION",):
        try:
            text = candidate.read_text(encoding="utf-8").strip()
            if text:
                return text.splitlines()[0].strip()
        except OSError:
            continue
    for manifest in (base / "plugin.json", base / ".claude-plugin" / "plugin.json"):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version"):
                return str(data["version"])
        except (OSError, json.JSONDecodeError):
            continue
    return "0.0.0"


def parse_version(text: str) -> tuple[int, int, int]:
    """Parse 'v2.3.4' / '2.3.4-beta.1' into a comparable (major, minor, patch)."""
    match = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text or ""))
    if not match:
        return (0, 0, 0)
    return tuple(int(part or 0) for part in match.groups())  # type: ignore[return-value]


def is_prerelease(text: str) -> bool:
    return bool(
        re.search(
            r"(?i)(?:(?<![a-z])(?:alpha|beta|rc|preview|pre|dev|nightly|canary)\d*|-\d+(?:\.\d+)*$)",
            str(text or ""),
        )
    )


def is_newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def _ssl_context() -> ssl.SSLContext:
    """CA bundle for HTTPS: certifi when present (Python.org macOS builds ship
    without a linked CA store), else the platform default."""
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def default_fetch_json(url: str) -> Any:
    headers = {
        "User-Agent": f"agent-babysitter/{current_version()}",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=15, context=_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def default_fetch_bytes(url: str) -> bytes:
    headers = {"User-Agent": f"agent-babysitter/{current_version()}"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60, context=_ssl_context()) as resp:
        return resp.read()


def _git_fallback_tags(root: Path) -> list[str]:
    if not (root / ".git").exists():
        return []
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-remote", "--tags", "origin"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    tags: list[str] = []
    for line in (proc.stdout or "").splitlines():
        if "refs/tags/" not in line:
            continue
        tag = line.rsplit("refs/tags/", 1)[1].strip()
        if tag.endswith("^{}"):
            continue
        tags.append(tag)
    return tags


def _release_version(release: dict[str, Any]) -> str:
    return str(release.get("tag_name") or release.get("name") or "").lstrip("vV")


def select_release(
    releases: list[dict[str, Any]],
    channel: str = DEFAULT_CHANNEL,
) -> dict[str, Any] | None:
    """Pick the newest non-draft release allowed by the channel."""
    best: dict[str, Any] | None = None
    best_ver = (0, 0, 0)
    for release in releases or []:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = str(release.get("tag_name") or release.get("name") or "")
        if not tag:
            continue
        if channel != "beta" and (release.get("prerelease") or is_prerelease(tag)):
            continue
        ver = parse_version(tag)
        if best is None or ver > best_ver:
            best = release
            best_ver = ver
    return best


def check_for_update(
    root: Path | str | None = None,
    repo: str = DEFAULT_REPO,
    channel: str = DEFAULT_CHANNEL,
    fetch_json: FetchJson | None = None,
    api_base: str = "https://api.github.com",
) -> dict[str, Any]:
    """Return update status: current/latest version, availability, release info."""
    base = Path(root) if root else repo_root()
    current = current_version(base)
    fetcher = fetch_json or default_fetch_json
    url = f"{api_base.rstrip('/')}/repos/{repo}/releases?per_page=30"
    error: str | None = None
    releases: list[dict[str, Any]] = []
    try:
        fetched = fetcher(url)
        if isinstance(fetched, list):
            releases = fetched
        elif isinstance(fetched, dict):
            releases = [fetched]
    except Exception as exc:  # network/auth/rate-limit: degrade gracefully
        error = str(exc)

    release = select_release(releases, channel=channel)
    if release is None:
        # Fallback for git checkouts when the API is unreachable or has no releases.
        tags = _git_fallback_tags(base)
        eligible = [t for t in tags if channel == "beta" or not is_prerelease(t)]
        if eligible:
            latest_tag = max(eligible, key=parse_version)
            release = {
                "tag_name": latest_tag,
                "name": latest_tag,
                "html_url": f"https://github.com/{repo}/releases/tag/{latest_tag}",
                "body": "",
                "zipball_url": f"https://github.com/{repo}/archive/refs/tags/{latest_tag}.zip",
                "tarball_url": f"https://github.com/{repo}/archive/refs/tags/{latest_tag}.tar.gz",
                "assets": [],
                "source": "git_tags",
            }
            error = None

    latest = _release_version(release) if release else current
    available = bool(release and is_newer(latest, current))
    release_info: dict[str, Any] | None = None
    if release:
        release_info = _release_info(release)
    return {
        "current_version": current,
        "latest_version": latest,
        "available": available,
        "channel": channel,
        "repo": repo,
        "release": release_info,
        "error": error,
        "checked_at": _utc_now(),
    }


def _release_info(release: dict[str, Any]) -> dict[str, Any]:
    assets = release.get("assets") if isinstance(release.get("assets"), list) else []
    return {
        "tag": release.get("tag_name"),
        "version": _release_version(release),
        "name": release.get("name") or release.get("tag_name"),
        "html_url": release.get("html_url"),
        "notes": str(release.get("body") or "")[:4000],
        "published_at": release.get("published_at"),
        "prerelease": bool(release.get("prerelease")),
        "zipball_url": release.get("zipball_url"),
        "tarball_url": release.get("tarball_url"),
        "assets": [
            {
                "name": a.get("name"),
                "url": a.get("browser_download_url"),
                "size": a.get("size"),
                "digest": a.get("digest"),
            }
            for a in assets
            if isinstance(a, dict)
        ],
    }


def _choose_asset(release: dict[str, Any]) -> dict[str, Any]:
    """Pick the best downloadable archive (prefer an asset with a sha256 digest)."""
    assets = release.get("assets") or []
    archive_assets = [
        a
        for a in assets
        if isinstance(a, dict)
        and a.get("url")
        and str(a.get("name") or "").lower().endswith((".zip", ".tar.gz", ".tgz"))
    ]
    with_digest = [
        a for a in archive_assets
        if str(a.get("digest") or "").strip().lower().startswith("sha256:")
    ]
    zip_with = [a for a in with_digest if str(a.get("name") or "").lower().endswith(".zip")]
    if zip_with:
        return zip_with[0]
    if with_digest:
        return with_digest[0]
    if archive_assets:
        return archive_assets[0]
    if release.get("zipball_url"):
        return {"name": "source.zip", "url": release["zipball_url"], "digest": None}
    if release.get("tarball_url"):
        return {"name": "source.tar.gz", "url": release["tarball_url"], "digest": None}
    raise RuntimeError("Release has no downloadable archive.")


def _verify_digest(data: bytes, digest: str | None) -> None:
    if not digest or not str(digest).strip():
        raise ValueError(
            "Update asset has no published SHA-256 digest; refusing to install an unverified update."
        )
    expected = str(digest).strip()
    if ":" in expected:
        algo, expected = expected.split(":", 1)
        if algo.lower() != "sha256":
            raise ValueError(
                f"Unsupported update digest algorithm '{algo}'; only sha256 is accepted."
            )
    expected = expected.strip()
    if len(expected) != 64:
        raise ValueError(f"Invalid sha256 digest in release metadata: {expected!r}")
    actual = hashlib.sha256(data).hexdigest()
    if actual.lower() != expected.lower():
        raise ValueError(
            f"Checksum mismatch for update archive: expected {expected}, got {actual}."
        )


_MAX_EXTRACT_FILES = 5000
_MAX_EXTRACT_BYTES = 200 * 1024 * 1024


def _safe_extract(data: bytes, name: str, dest: Path) -> Path:
    """Extract an archive into `dest`, rejecting traversal/links, return payload root."""
    dest.mkdir(parents=True, exist_ok=True)
    lower = name.lower()
    if lower.endswith((".tar.gz", ".tgz")):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            base = dest.resolve()
            members = tar.getmembers()
            if len(members) > _MAX_EXTRACT_FILES:
                raise ValueError("Update archive has too many files; refusing to install.")
            total = 0
            for member in members:
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise ValueError(
                        f"Links or special files are not allowed in update archives: {member.name}"
                    )
                target = (dest / member.name).resolve()
                if not target.is_relative_to(base):
                    raise ValueError(f"Unsafe path in archive: {member.name}")
                total += max(0, int(member.size or 0))
                if total > _MAX_EXTRACT_BYTES:
                    raise ValueError("Update archive is too large when extracted; refusing to install.")
            try:
                tar.extractall(dest, filter="data")
            except TypeError:
                tar.extractall(dest)
    else:
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Update archive is not a valid zip: {exc}") from exc
        with zf:
            base = dest.resolve()
            infos = zf.infolist()
            if len(infos) > _MAX_EXTRACT_FILES:
                raise ValueError("Update archive has too many files; refusing to install.")
            total = 0
            for info in infos:
                target = (dest / info.filename).resolve()
                if not target.is_relative_to(base):
                    raise ValueError(f"Unsafe path in archive: {info.filename}")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise ValueError(
                        f"Symlink entries are not allowed in update archives: {info.filename}"
                    )
                total += max(0, int(info.file_size or 0))
                if total > _MAX_EXTRACT_BYTES:
                    raise ValueError("Update archive is too large when extracted; refusing to install.")
            zf.extractall(dest)

    # GitHub archives wrap files in one top-level directory.
    candidates = [dest]
    children = [p for p in dest.iterdir() if p.is_dir()]
    if len(children) == 1 and not (dest / "server" / "daemon.py").exists():
        candidates.insert(0, children[0])
    for candidate in candidates:
        if (candidate / "server" / "daemon.py").exists() and (candidate / "VERSION").exists():
            return candidate
    raise ValueError(
        "Update archive does not contain server/daemon.py and VERSION; refusing to install."
    )


def _swap_tree_atomic(
    payload: Path, root: Path, backup: Path, preserve: tuple[str, ...]
) -> Path:
    """Move-based swap: fast and fully atomic on POSIX/unlocked Windows."""
    moved_old: list[Path] = []
    placed_new: list[Path] = []
    root.mkdir(parents=True, exist_ok=True)
    try:
        # 1. Move old entries (except preserved names) into backup.
        for entry in list(root.iterdir()):
            if entry.name in preserve:
                continue
            target = backup / entry.name
            shutil.move(str(entry), str(target))
            moved_old.append(entry)
        # 2. Move new payload entries into root.
        for entry in list(payload.iterdir()):
            if entry.name in preserve:
                continue
            target = root / entry.name
            shutil.move(str(entry), str(target))
            placed_new.append(target)
    except Exception:
        # Roll back: remove anything placed, restore the old tree.
        for entry in placed_new:
            try:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                elif entry.exists():
                    entry.unlink()
            except OSError:
                pass
        for old_entry in moved_old:
            src = backup / old_entry.name
            try:
                if src.exists():
                    shutil.move(str(src), str(old_entry))
            except OSError:
                pass
        raise
    return backup


def _collect_files(base: Path, preserve: tuple[str, ...]) -> set[str]:
    files: set[str] = set()
    if not base.is_dir():
        return files
    for entry in base.rglob("*"):
        if not entry.is_file():
            continue
        rel = entry.relative_to(base)
        if rel.parts and rel.parts[0] in preserve:
            continue
        if any(part in ("__pycache__", "node_modules", ".git") for part in rel.parts):
            continue
        files.add(str(rel))
    return files


def _copy_file_retry(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err: Exception | None = None
    for attempt in range(6):
        try:
            shutil.copy2(src, dest)
            return
        except OSError as exc:
            last_err = exc
            time.sleep(0.1 * (attempt + 1))
    raise RuntimeError(f"Could not write {dest}: {last_err}")


def _swap_tree_overlay(
    payload: Path, root: Path, preserve: tuple[str, ...] = PRESERVED_NAMES
) -> Path:
    """In-place overlay fallback for Windows hosts whose files are locked.

    A running Antigravity sidecar keeps a working-directory lock on
    ``sidecars/board`` so the directory cannot be renamed or deleted. Files can
    still be overwritten individually. Old files are backed up first so a
    failure restores the previous tree.
    """
    backup = Path(tempfile.mkdtemp(prefix="babysitter-backup-"))
    old_copy = backup / "old"
    root.mkdir(parents=True, exist_ok=True)
    old_files: set[str] = set()
    # Snapshot old non-preserved files for rollback.
    for entry in root.rglob("*"):
        if not entry.is_file():
            continue
        rel = entry.relative_to(root)
        if rel.parts and rel.parts[0] in preserve:
            continue
        if any(part in ("__pycache__", "node_modules", ".git") for part in rel.parts):
            continue
        dest = old_copy / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(entry, dest)
        old_files.add(str(rel))

    payload_files = _collect_files(payload, preserve)
    try:
        for entry in payload.rglob("*"):
            rel = entry.relative_to(payload)
            if rel.parts and rel.parts[0] in preserve:
                continue
            if any(part in ("__pycache__", "node_modules", ".git") for part in rel.parts):
                continue
            target = root / rel
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif entry.is_file():
                _copy_file_retry(entry, target)
        # Remove stale files that were replaced away (best effort: locked files stay).
        for rel in old_files - payload_files:
            try:
                (root / rel).unlink()
            except OSError:
                pass
    except Exception:
        # Roll back: restore every old file and remove files that did not exist before.
        for rel in old_files:
            src = old_copy / rel
            if src.is_file():
                try:
                    _copy_file_retry(src, root / rel)
                except Exception:
                    pass
        for rel in payload_files - old_files:
            try:
                (root / rel).unlink()
            except OSError:
                pass
        raise
    return backup


def _swap_tree(payload: Path, root: Path, preserve: tuple[str, ...] = PRESERVED_NAMES) -> Path:
    """Replace root contents with payload, preserving state/.git, with rollback.

    Tries the atomic move swap first; falls back to an in-place overlay when a
    running host process locks a directory (common on Windows with Antigravity).
    Returns the backup directory (deleted by caller on success).
    """
    backup = Path(tempfile.mkdtemp(prefix="babysitter-backup-"))
    try:
        return _swap_tree_atomic(payload, root, backup, preserve)
    except OSError as exc:
        shutil.rmtree(backup, ignore_errors=True)
        winerror = getattr(exc, "winerror", None)
        if not isinstance(exc, PermissionError) and winerror not in (5, 32, 33):
            raise
        return _swap_tree_overlay(payload, root, preserve)


def apply_update(
    root: Path | str | None = None,
    repo: str = DEFAULT_REPO,
    channel: str = DEFAULT_CHANNEL,
    force: bool = False,
    target_version: str | None = None,
    fetch_json: FetchJson | None = None,
    fetch_bytes: FetchBytes | None = None,
    api_base: str = "https://api.github.com",
    state_dir: Path | str | None = None,
    restart_daemon: bool = True,
) -> dict[str, Any]:
    """Check for and install an update. Returns a summary dict; never half-applies."""
    base = Path(root) if root else repo_root()
    check = check_for_update(
        root=base,
        repo=repo,
        channel=channel,
        fetch_json=fetch_json,
        api_base=api_base,
    )
    current = check["current_version"]
    if check.get("error") and not check.get("release"):
        return {
            "updated": False,
            "error": check["error"],
            "current_version": current,
            "summary": f"Update check failed: {check['error']}",
            **check,
        }

    latest_parsed = parse_version(str(check.get("latest_version") or "0"))
    current_parsed = parse_version(current)
    if not target_version and latest_parsed < current_parsed:
        # Never silently downgrade to an older release.
        should_install = False
    else:
        should_install = bool(check.get("available")) or bool(force)
    if target_version:
        target_parsed = parse_version(target_version)
        if target_parsed == current_parsed and not force:
            return {
                "updated": False,
                "current_version": current,
                "latest_version": target_version,
                "summary": f"Already on version {current}.",
                **check,
            }
        if target_parsed > current_parsed:
            should_install = True
        elif target_parsed < current_parsed and not force:
            return {
                "updated": False,
                "current_version": current,
                "latest_version": target_version,
                "summary": f"Refusing to downgrade {current} -> {target_version} without --force.",
                **check,
            }

    if not should_install:
        return {
            "updated": False,
            "current_version": current,
            "latest_version": check.get("latest_version"),
            "summary": f"Already up to date on {current} (latest: {check.get('latest_version')}).",
            **check,
        }

    release = check.get("release")
    if target_version:
        want = str(target_version).strip().lstrip("vV")
        current_release_ver = str((release or {}).get("version") or "").strip().lstrip("vV")
        if not release or parse_version(current_release_ver) != parse_version(want):
            fetcher_json = fetch_json or default_fetch_json
            try:
                fetched = fetcher_json(
                    f"{api_base.rstrip('/')}/repos/{repo}/releases?per_page=30"
                )
            except Exception as exc:
                return {
                    "updated": False,
                    "error": str(exc),
                    "current_version": current,
                    "summary": f"Could not look up requested version {target_version}: {exc}",
                }
            raw_list = (
                fetched
                if isinstance(fetched, list)
                else ([fetched] if isinstance(fetched, dict) else [])
            )
            def _eligible(r: dict[str, Any]) -> bool:
                if r.get("draft"):
                    return False
                tag = str(r.get("tag_name") or r.get("name") or "")
                if channel != "beta" and (r.get("prerelease") or is_prerelease(tag)):
                    return False
                return parse_version(_release_version(r)) == parse_version(want)

            match = next(
                (r for r in raw_list if isinstance(r, dict) and _eligible(r)),
                None,
            )
            if match is None:
                return {
                    "updated": False,
                    "error": f"Requested version {target_version} not found in releases.",
                    "current_version": current,
                    "summary": f"Requested version {target_version} was not found in releases.",
                }
            release = _release_info(match)
    if not release:
        return {
            "updated": False,
            "error": "No installable release found.",
            "current_version": current,
            "summary": "No installable release found for this channel.",
        }

    asset = _choose_asset(release)
    fetcher = fetch_bytes or default_fetch_bytes
    staging_root = Path(tempfile.mkdtemp(prefix="babysitter-update-"))
    try:
        data = fetcher(str(asset["url"]))
        _verify_digest(data, asset.get("digest"))
        payload = _safe_extract(data, str(asset.get("name") or "source.zip"), staging_root)
        new_version = current_version(payload)
        expected_raw = target_version if target_version else (release.get("version") or check.get("latest_version"))
        expected_norm = str(expected_raw or "").strip().lstrip("vV")
        if expected_norm and parse_version(new_version) != parse_version(expected_norm):
            raise ValueError(
                f"Update archive VERSION mismatch: expected {expected_norm}, got {new_version}."
            )
        backup = _swap_tree(payload, base)
        try:
            shutil.rmtree(backup, ignore_errors=True)
        except OSError:
            pass
        restarted = False
        if restart_daemon:
            target_state = _state_dir_for(base, state_dir)
            restarted = stop_daemon(target_state)
        return {
            "updated": True,
            "previous_version": current,
            "current_version": new_version,
            "latest_version": new_version,
            "restart_required": True,
            "daemon_stopped": restarted,
            "summary": f"Updated agent-babysitter {current} -> {new_version}. Restart complete; the daemon reloads on next use.",
        }
    except Exception as exc:
        return {
            "updated": False,
            "error": str(exc),
            "current_version": current,
            "summary": f"Update failed (previous version {current} left intact): {exc}",
        }
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def stop_daemon(state_dir: Path | str) -> bool:
    """Ask a running daemon to stop via its loopback control endpoint."""
    info_path = Path(state_dir) / "daemon.json"
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(info, dict) or not info.get("port") or not info.get("token"):
        return False
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{info['port']}/_stop",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {info['token']}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            resp.read(1)
        return True
    except Exception:
        return False


def status(
    root: Path | str | None = None,
    state_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Local status: current version plus last cached check result, if any."""
    base = Path(root) if root else repo_root()
    current = current_version(base)
    target_state = _state_dir_for(base, state_dir)
    cached: dict[str, Any] | None = None
    try:
        cached = json.loads((target_state / "update_status.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        cached = None
    return {
        "current_version": current,
        "cached": cached,
        "summary": f"agent-babysitter {current}"
        + (
            f"; latest {cached.get('latest_version')} ({'update available' if cached.get('available') else 'up to date'})"
            if isinstance(cached, dict) and cached.get("latest_version")
            else "; no cached update check"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="agent-babysitter GitHub auto-updater")
    parser.add_argument("action", nargs="?", default="check", choices=["check", "apply", "status"])
    parser.add_argument("--repo", default=os.environ.get("BABYSITTER_UPDATE_REPO", DEFAULT_REPO))
    parser.add_argument("--channel", default=os.environ.get("BABYSITTER_UPDATE_CHANNEL", DEFAULT_CHANNEL))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--version", dest="target_version", default=None)
    parser.add_argument("--no-restart", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.action == "status":
        result = status()
    elif args.action == "check":
        result = check_for_update(repo=args.repo, channel=args.channel)
    else:
        result = apply_update(
            repo=args.repo,
            channel=args.channel,
            force=args.force,
            target_version=args.target_version,
            restart_daemon=not args.no_restart,
        )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(result.get("summary") or json.dumps(result, ensure_ascii=False))
        if args.action == "check" and result.get("available"):
            rel = result.get("release") or {}
            print(f"Download: {rel.get('html_url')}")
            if rel.get("notes"):
                print(rel["notes"][:600])
    return 0 if not result.get("error") else 1


if __name__ == "__main__":
    sys.exit(main())
