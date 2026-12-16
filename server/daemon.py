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

from manager import SessionManager  # noqa: E402

IDLE_EXIT_SECONDS = 300
HARD_EXIT_SECONDS = 900


def _error_text(exc: Exception) -> str:
    """KeyError's str() adds quotes; surface the message itself instead."""
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    return str(exc)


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
    for _ in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                other = int(lock_path.read_text(encoding="utf-8").strip() or 0)
            except (OSError, ValueError):
                other = 0
            if other and _pid_alive(other):
                return False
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


def state_dir() -> Path:
    override = os.environ.get("BABYSITTER_STATE_DIR")
    if override:
        return Path(override)
    return SERVER_DIR.parent / "state"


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
        os.replace(tmp, self.info_path)

    def _cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        # Shut the manager down first: it may still write logs/session state.
        try:
            if self.loop and not self.loop.is_closed():
                asyncio.run_coroutine_threadsafe(self.manager.shutdown(), self.loop).result(5)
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
        try:
            self.info_path.unlink()
        except OSError:
            pass

    def _should_auto_check(self) -> bool:
        """Respect config, env opt-out, and the cached check interval."""
        if os.environ.get("BABYSITTER_DISABLE_UPDATE_CHECK"):
            return False
        if not self.manager.config.get("update_auto_check", True):
            return False
        interval = int(self.manager.config.get("update_check_interval", 86400) or 86400)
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

    def _watch_idle(self) -> None:
        while True:
            time.sleep(5)
            idle = time.time() - self.last_activity
            if self.clients == 0 and not self.manager.sessions and idle > IDLE_EXIT_SECONDS:
                break
            if idle > HARD_EXIT_SECONDS:
                break
        self._cleanup()
        os._exit(0)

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
                if not length:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self) -> None:  # noqa: N802
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                if self.path == "/api/state":
                    self._send(200, daemon.snapshot())
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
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

    def _call(self, coro) -> Any:
        assert self.loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(60)

    def rpc(self, body: dict[str, Any]) -> dict[str, Any]:
        """The model's path: gates and director scoping apply."""
        tool = str(body.get("tool") or "")
        args = body.get("args") or {}
        director = str(body.get("director") or "").strip() or None
        try:
            data = self._call(self.manager.call_tool(tool, args, director=director))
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
