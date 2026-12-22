"""End-to-end swarm test over the real daemon HTTP surface.

Spawns a daemon on a temp state dir, creates a swarm through the manager,
and drives a worker exactly the way a real worker would: by running
server/swarm_cli.py with the token the daemon injected.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = PLUGIN_DIR / "server"
for p in (str(SERVER_DIR),):
    if p not in sys.path:
        sys.path.insert(0, p)

SWARM_CLI = SERVER_DIR / "swarm_cli.py"


class SwarmHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="baby-swarm-http-")
        self.state = Path(self.tmp.name)
        self.work = self.state / "work"
        self.work.mkdir()
        os.environ["BABYSITTER_STATE_DIR"] = str(self.state)
        os.environ["BABYSITTER_DISABLE_UPDATE_CHECK"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER_DIR / "daemon.py"), "--state-dir", str(self.state)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.info = self._wait_for_daemon()

    def tearDown(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()
        os.environ.pop("BABYSITTER_STATE_DIR", None)
        os.environ.pop("BABYSITTER_DISABLE_UPDATE_CHECK", None)
        self.tmp.cleanup()

    def _wait_for_daemon(self) -> dict:
        info_path = self.state / "daemon.json"
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                return json.loads(info_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                time.sleep(0.1)
        raise AssertionError("the daemon never came up")

    def _post(self, path: str, body: dict, token: str | None = None) -> dict:
        import urllib.error
        import urllib.request

        url = f"http://127.0.0.1:{self.info['port']}{path}"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return {"ok": False, "error": exc.read().decode("utf-8")}

    def _run_cli(self, token: str, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["BABYSITTER_SWARM_TOKEN"] = token
        env["BABYSITTER_STATE_DIR"] = str(self.state)
        return subprocess.run(
            [sys.executable, str(SWARM_CLI), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=30,
        )

    def test_worker_cli_posts_and_dms_over_http(self) -> None:
        # Build a swarm directly against the same state dir the daemon uses.
        from manager import SessionManager

        async def build() -> dict:
            m = SessionManager(state_dir=self.state)
            try:
                res = await m.swarm_create(
                    name="http-swarm",
                    members=[
                        {
                            "name": "scout",
                            "provider": "mock",
                            "prompt": "look around",
                            "role": "researcher",
                            "cwd": str(self.work),
                        },
                        {
                            "name": "fixer",
                            "provider": "mock",
                            "prompt": "fix it",
                            "role": "implementer",
                            "cwd": str(self.work),
                        },
                    ],
                    director="claude",
                )
                return res
            finally:
                await m.shutdown()

        import asyncio

        res = asyncio.run(build())
        swarm_id = res["swarm_id"]

        # The daemon owns the store; read the token the way the daemon does.
        from manager import SessionManager

        async def token_for() -> str:
            m = SessionManager(state_dir=self.state)
            try:
                return m.swarm_store.token_for(swarm_id, "scout")
            finally:
                await m.shutdown()

        token = asyncio.run(token_for())
        self.assertTrue(token)

        # 1. The worker posts to the board through the CLI, including a
        #    multi-word message passed as separate unquoted arguments.
        out = self._run_cli(token, "board-post", "the", "bug", "is", "in", "auth.py:42")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("board", out.stdout.lower())

        board = self._post(
            "/user/swarm_board", {"swarm_id": swarm_id, "limit": 50}, token=self.info["token"]
        )
        self.assertTrue(board.get("ok"), board)
        texts = [p["text"] for p in board["data"]["posts"]]
        self.assertIn("the bug is in auth.py:42", texts)

        # 2. The worker reads the board back.
        out = self._run_cli(token, "board-read")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("auth.py:42", out.stdout)

        # 3. The worker lists its peers.
        out = self._run_cli(token, "members")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("fixer", out.stdout)
        self.assertIn("scout", out.stdout)

        # 4. A swarm token cannot reach the director's tools.
        bad = self._post("/rpc", {"tool": "babysitter_status", "args": {}}, token=token)
        self.assertFalse(bad.get("ok"), bad)

        # 5. A wrong token is refused on the swarm path.
        bad = self._post(
            "/swarm/call",
            {"action": "board_post", "args": {"text": "x"}},
            token="not-the-token",
        )
        self.assertFalse(bad.get("ok"), bad)

    def test_worker_dm_to_a_peer_over_the_cli(self) -> None:
        """A worker DMing a peer must work end to end, over real HTTP."""
        from manager import SessionManager
        import asyncio

        async def build() -> dict:
            m = SessionManager(state_dir=self.state)
            try:
                return await m.swarm_create(
                    name="dm-swarm",
                    members=[
                        {"name": "scout", "provider": "mock", "prompt": "look",
                         "cwd": str(self.work)},
                        {"name": "fixer", "provider": "mock", "prompt": "fix",
                         "cwd": str(self.work)},
                    ],
                    director="claude",
                )
            finally:
                await m.shutdown()

        res = asyncio.run(build())
        swarm_id = res["swarm_id"]

        async def token_for(name: str) -> str:
            m = SessionManager(state_dir=self.state)
            try:
                return m.swarm_store.token_for(swarm_id, name)
            finally:
                await m.shutdown()

        token = asyncio.run(token_for("scout"))
        self.assertTrue(token)

        # The DM is accepted and stored, even with the message split across
        # several unquoted arguments.
        out = self._run_cli(token, "dm", "fixer", "please", "fix", "the", "bug")
        self.assertEqual(out.returncode, 0, out.stderr)

        board = self._post(
            "/user/swarm_board", {"swarm_id": swarm_id, "limit": 50}, token=self.info["token"]
        )
        self.assertTrue(board.get("ok"), board)

        # The recipient can read it from its inbox.
        fixer_token = asyncio.run(token_for("fixer"))
        out = self._run_cli(fixer_token, "inbox")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("please fix the bug", out.stdout)

    def test_cli_without_a_token_fails_cleanly(self) -> None:
        env = dict(os.environ)
        env.pop("BABYSITTER_SWARM_TOKEN", None)
        out = subprocess.run(
            [sys.executable, str(SWARM_CLI), "board-read"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=30,
        )
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("swarm member", out.stderr.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
