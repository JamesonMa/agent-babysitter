"""The daemon: one owner of the sessions, reachable over loopback.

The stdio servers (Claude Code's, Antigravity's) are thin proxies that forward
tool calls here, so every app sees the same sessions, and the panel can act on
them. Two paths, deliberately separate:

  POST /rpc            the model's path. Policy and approval gates apply.
  POST /user/<action>  the user's own path (the panel). The user has already
                       decided, so the risky-prompt gate does not apply.

Only the daemon builds a SessionManager: its startup marks sessions that were
in flight during a previous exit as stopped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import paths  # noqa: E402
from manager import SessionManager  # noqa: E402

IDLE_EXIT_SECONDS = 300
HARD_EXIT_SECONDS = 900


def _error_text(exc: Exception) -> str:
    """KeyError's str() adds quotes; surface the message itself instead."""
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    text = str(exc)
    return text if text.strip() else type(exc).__name__


def _pid_alive(pid: int) -> bool:
    """True if `pid` names a live process (used to reclaim stale locks)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _acquire_daemon_lock(lock_path: Path) -> bool:
    """Exactly one daemon per state dir; a lock left by a dead pid is reclaimed."""
    for _ in range(3):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            other = 0
            # Another process may have just created the file but not written its pid yet.
            for attempt in range(4):
                try:
                    text = lock_path.read_text(encoding="utf-8").strip()
                    other = int(text) if text else 0
                except (OSError, ValueError):
                    other = 0
                if other:
                    break
                time.sleep(0.05)
            if other and _pid_alive(other):
                return False
            if not other:
                # Still being written by a live starter; only reclaim an old empty lock.
                try:
                    age = time.time() - lock_path.stat().st_mtime
                except OSError:
                    age = 0.0
                if age < 2.0:
                    return False
                try:
                    lock_path.unlink()
                except OSError:
                    return False
                continue
            try:
                lock_path.unlink()
            except OSError:
                return False
            continue
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        finally:
            os.close(fd)
        return True
    return False


def _safe_chmod(path: Path, mode: int) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def state_dir() -> Path:
    return paths.default_state_dir()


class Daemon:
    """Owns the manager and serves it to local clients."""

    def __init__(self, dir_path: Path, lock_path: Path | None = None) -> None:
        self.state_dir = dir_path
        self.info_path = dir_path / "daemon.json"
        self.lock_path = lock_path
        self.token = secrets.token_hex(24)
        self.manager = SessionManager(state_dir=dir_path)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.clients = 0
        self.last_activity = time.time()
        self.port = 0
        self._cleaned = False

    # -- lifecycle --

    def serve_forever(self) -> None:
        self.loop = asyncio.new_event_loop()
        # The manager is async: run its loop in a background thread so the
        # HTTP handlers can submit coroutines to it (run_coroutine_threadsafe
        # only works on a loop that is running).
        threading.Thread(
            target=self.loop.run_forever, name="babysitter-loop", daemon=True
        ).start()
        server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = server.server_address[1]
        self._write_info()
        print(f"[babysitter-daemon] listening on 127.0.0.1:{self.port}", file=sys.stderr, flush=True)

        watcher = threading.Thread(target=self._watch_idle, daemon=True)
        watcher.start()

        if self._should_auto_check():
            threading.Thread(target=self._auto_update_check, name="babysitter-update-check", daemon=True).start()

        try:
            server.serve_forever()
        finally:
            self._cleanup()

    def _write_info(self) -> None:
        info = {"port": self.port, "token": self.token, "pid": os.getpid()}
        tmp = self.info_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(info), encoding="utf-8")
        _safe_chmod(tmp, 0o600)
        os.replace(tmp, self.info_path)
        _safe_chmod(self.info_path, 0o600)

    def _cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        # Shut the manager down first: it may still write logs/session state.
        try:
            if self.loop and not self.loop.is_closed():
                asyncio.run_coroutine_threadsafe(self.manager.shutdown(), self.loop).result(15)
                self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            pass
        try:
            if self.lock_path is not None:
                if self.lock_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    self.lock_path.unlink()
        except OSError:
            pass
        # daemon.json goes last: clients use its disappearance as "daemon is down".
        # Only remove it if it still belongs to this process.
        try:
            current = json.loads(self.info_path.read_text(encoding="utf-8"))
            if current.get("pid") == os.getpid():
                self.info_path.unlink()
        except (OSError, json.JSONDecodeError, AttributeError):
            pass

    def _should_auto_check(self) -> bool:
        """Respect config, env opt-out, and the cached check interval."""
        if os.environ.get("BABYSITTER_DISABLE_UPDATE_CHECK"):
            return False
        if not self.manager.config.get("update_auto_check", True):
            return False
        raw_interval = self.manager.config.get("update_check_interval", 86400)
        interval = 86400 if raw_interval is None else int(raw_interval)
        if interval <= 0:
            return False
        try:
            cached = json.loads((self.state_dir / "update_status.json").read_text(encoding="utf-8"))
            checked = str(cached.get("checked_at") or "")
            from datetime import datetime, timezone

            earlier = datetime.fromisoformat(checked.replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - earlier).total_seconds()
            if 0 <= age < interval:
                return False
        except Exception:
            pass
        return True

    def _auto_update_check(self) -> None:
        """Background update check on daemon start when enabled in config."""
        try:
            self._call(self.manager.handle_update({"action": "check"}))
        except Exception:
            pass

    def _has_active_sessions(self) -> bool:
        # `live` counts: a swarm member is idle but resumable, and its peers
        # must still be able to reach it. Without this the daemon would exit
        # after its idle window and silently kill the swarm.
        # This runs on the watcher thread while the manager mutates `sessions`
        # on the event-loop thread; take a snapshot and treat a mid-mutation
        # read as active so the watcher never dies on a dict-size race.
        try:
            sessions = list(self.manager.sessions.values())
        except RuntimeError:
            return True
        return any(
            str(s.get("status")) in ("queued", "running", "waiting_approval", "live")
            for s in sessions
        )

    def _should_exit_idle(self, now: float | None = None) -> bool:
        """Exit only when nobody is attached and no work is queued/running/waiting."""
        if self.clients > 0 or self._has_active_sessions():
            return False
        idle = (time.time() if now is None else now) - self.last_activity
        return idle > IDLE_EXIT_SECONDS

    def _watch_idle(self) -> None:
        while True:
            time.sleep(5)
            try:
                self._sweep_idle_swarms()
                if self._should_exit_idle():
                    break
            except Exception:
                # A single bad tick must not kill the watcher: idle swarms
                # would then never be swept and the daemon could pin forever.
                continue
        self._cleanup()
        os._exit(0)

    def _sweep_idle_swarms(self) -> None:
        """Close swarms that have gone quiet, so they cannot pin the daemon."""
        try:
            # On the manager's loop: the sweep stops member sessions and
            # writes the shared state files.
            closed = self._call(self.manager.sweep_idle_swarms(), timeout=30.0)
        except Exception:
            return
        for swarm_id in closed or []:
            print(
                f"[babysitter-daemon] closed idle swarm {swarm_id}",
                file=sys.stderr,
                flush=True,
            )

    # -- request handling --

    def _make_handler(self):
        daemon = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
                return

            def _send(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                header = self.headers.get("Authorization", "")
                return secrets.compare_digest(header, f"Bearer {daemon.token}")

            def _body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > 20 * 1024 * 1024:
                    raise ValueError("request body too large")
                if not length:
                    return {}
                parsed = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("body must be a JSON object")
                return parsed

            def do_GET(self) -> None:  # noqa: N802
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                if self.path == "/api/state":
                    daemon.last_activity = time.time()
                    self._send(200, daemon.snapshot())
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                # The swarm path authenticates with a per-member swarm token,
                # not the director's daemon token, so it is checked separately.
                if self.path == "/swarm/call":
                    daemon.last_activity = time.time()
                    try:
                        body = self._body()
                    except Exception as exc:
                        self._send(400, {"error": f"bad body: {exc}"})
                        return
                    self._send(
                        200,
                        daemon.swarm_call(body, self.headers.get("Authorization", "")),
                    )
                    return
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                daemon.last_activity = time.time()
                try:
                    body = self._body()
                except Exception as exc:
                    self._send(400, {"error": f"bad body: {exc}"})
                    return

                if self.path == "/_stop":
                    threading.Thread(target=daemon._stop, daemon=True).start()
                    self._send(200, {"ok": True})
                    return
                if self.path == "/client/open":
                    daemon.clients += 1
                    self._send(200, {"ok": True})
                    return
                if self.path == "/client/close":
                    daemon.clients = max(0, daemon.clients - 1)
                    self._send(200, {"ok": True})
                    return
                if self.path == "/rpc":
                    self._send(200, daemon.rpc(body))
                    return
                if self.path.startswith("/user/"):
                    action = self.path[len("/user/"):]
                    self._send(200, daemon.user_action(action, body))
                    return
                self._send(404, {"error": "not found"})

        return Handler

    def _stop(self) -> None:
        time.sleep(0.2)
        self._cleanup()
        os._exit(0)

    def _call(self, coro, timeout: float = 60.0) -> Any:
        assert self.loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def rpc(self, body: dict[str, Any]) -> dict[str, Any]:
        """The model's path: gates and director scoping apply."""
        tool = str(body.get("tool") or "")
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        director = str(body.get("director") or "").strip() or None
        timeout = 60.0
        if tool == "babysitter_wait":
            try:
                timeout = max(60.0, float(args.get("timeout_seconds", 300)) + 15.0)
            except (TypeError, ValueError):
                timeout = 315.0
        elif tool == "babysitter_update" and str(args.get("action") or "") == "apply":
            timeout = 300.0
        elif tool == "babysitter_providers" and bool(args.get("probe", False)):
            timeout = 120.0
        try:
            data = self._call(
                self.manager.call_tool(tool, args, director=director),
                timeout=timeout,
            )
        except Exception as exc:
            return {"ok": False, "error": _error_text(exc)}
        return {"ok": True, "data": data}

    def swarm_call(self, body: dict[str, Any], authorization: str) -> dict[str, Any]:
        """A worker's path into its swarm.

        Authenticated with a per-member swarm token, which is a separate
        credential space from the director's daemon token: it reaches one
        swarm and nothing else.
        """
        token = ""
        if authorization.lower().startswith("bearer "):
            token = authorization[len("bearer "):].strip()
        if not token:
            return {"ok": False, "error": "a swarm token is required"}
        action = str(body.get("action") or "")
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        try:
            data = self._call(
                self.manager.swarm_call(token, action, args),
                timeout=60.0,
            )
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": _error_text(exc)}
        return {"ok": True, "data": data}

    def user_action(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """The user's own path: the risky-prompt gate does not apply."""
        try:
            data = self._call(self.manager.user_action(action, body))
        except Exception as exc:
            return {"ok": False, "error": _error_text(exc)}
        return {"ok": True, "data": data}

    def snapshot(self) -> dict[str, Any]:
        try:
            return self._call(self.manager.public_snapshot())
        except Exception as exc:
            return {"error": str(exc)}


def main() -> None:
    parser = argparse.ArgumentParser(description="agent-babysitter session daemon")
    parser.add_argument("--state-dir", default=None)
    args = parser.parse_args()

    dir_path = Path(args.state_dir) if args.state_dir else state_dir()
    dir_path.mkdir(parents=True, exist_ok=True)
    _safe_chmod(dir_path, 0o700)
    lock_path = dir_path / "daemon.lock"
    if not _acquire_daemon_lock(lock_path):
        print(
            "[babysitter-daemon] another daemon already owns this state dir",
            file=sys.stderr,
            flush=True,
        )
        return
    Daemon(dir_path, lock_path).serve_forever()


if __name__ == "__main__":
    main()
