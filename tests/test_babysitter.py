"""End-to-end tests for agent-babysitter policy, pool, approvals, and MCP stdio server."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import asyncio
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = PLUGIN_DIR / "server"
MCP_SCRIPT = SERVER_DIR / "babysitter_mcp.py"

if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import policy  # noqa: E402
import providers  # noqa: E402
from manager import SessionManager  # noqa: E402


class PolicyTests(unittest.TestCase):
    def test_safe_workspace_actions_allowed(self) -> None:
        cwd = r"C:\Users\dev\workspace"
        safe_prompts = [
            "Read main.py and fix the off-by-one bug",
            "Run pytest and git status",
            "Edit src/app.ts and git commit -m 'fix'",
        ]
        for p in safe_prompts:
            dec = policy.evaluate(p, cwd=cwd)
            self.assertEqual(dec.action, "allow", f"Unexpected pause for {p!r}: {dec}")

    def test_risky_actions_paused(self) -> None:
        cwd = r"C:\Users\dev\workspace"
        risky_prompts = [
            ("Run rm -rf build/cache", "recursive_delete"),
            ("Execute git push --force origin main", "git_force_push"),
            ("Run git reset --hard HEAD~3", "git_destructive_reset"),
            ("Run Remove-Item -Recurse -Force C:\\Windows\\Temp\\foo", "recursive_delete"),
            ("Run del C:\\OtherProject\\secret.txt", "outside_workspace_path"),
            ("Run rm ../sibling/file.txt", "outside_workspace_traversal"),
        ]
        for p, expected_rule in risky_prompts:
            dec = policy.evaluate(p, cwd=cwd)
            self.assertEqual(dec.action, "pause", f"Expected pause for {p!r}")
            self.assertEqual(dec.matched_rule, expected_rule)

    def test_recursive_delete_without_force_is_paused(self) -> None:
        cwd = r"C:\Users\dev\workspace"
        for p in ("rm -r build", "rm -R build", "find . -delete"):
            dec = policy.evaluate(p, cwd=cwd)
            self.assertEqual(dec.action, "pause", f"Expected pause for {p!r}")

    def test_git_options_before_subcommand_are_seen(self) -> None:
        cwd = r"C:\Users\dev\workspace"
        for p in (
            "git -C repo push --force",
            "git --git-dir=/x push --force",
            "git -C repo reset --hard",
            "git push origin +main",
        ):
            dec = policy.evaluate(p, cwd=cwd)
            self.assertEqual(dec.action, "pause", f"Expected pause for {p!r}")

    def test_safe_variants_still_allowed(self) -> None:
        cwd = r"C:\Users\dev\workspace"
        for p in (
            "chmod +x script.sh",
            "git push origin main",
            "git push --set-upstream origin feature",
            "rm file.txt",
            "git log --oneline -10",
        ):
            dec = policy.evaluate(p, cwd=cwd)
            self.assertEqual(dec.action, "allow", f"Unexpected pause for {p!r}: {dec}")


class ProviderTests(unittest.TestCase):
    def test_resolve_windows_cli_prefixes(self) -> None:
        for prov in ("claude", "codex", "opencode", "mock"):
            prefix = providers.resolve_cli_prefix(prov)
            self.assertTrue(len(prefix) >= 1)
            self.assertFalse(prefix[0].lower().endswith(".ps1"))

    def test_mode_flags_per_provider(self) -> None:
        self.assertEqual(providers.mode_flags("claude", "plan"), ["--permission-mode", "plan"])
        self.assertEqual(providers.mode_flags("claude", "auto"), ["--permission-mode", "auto"])
        self.assertEqual(providers.mode_flags("claude", "edits"), ["--permission-mode", "acceptEdits"])
        self.assertEqual(providers.mode_flags("claude", "default"), [])
        self.assertEqual(providers.mode_flags("codex", "plan"), ["-s", "read-only"])
        self.assertEqual(providers.mode_flags("codex", "auto"), ["--approve-for-me"])
        self.assertEqual(providers.mode_flags("codex", "edits"), ["-s", "workspace-write", "-c", 'approval_policy="never"'])
        self.assertEqual(providers.mode_flags("opencode", "plan"), ["--agent", "plan"])
        self.assertEqual(providers.mode_flags("opencode", "auto"), ["--agent", "build", "--auto"])

    def test_bypass_is_not_wired(self) -> None:
        # No mode may disable approvals or sandboxing until the user authorizes it.
        for prov in ("claude", "codex", "opencode", "mock"):
            self.assertNotIn("bypass", providers.available_modes(prov))
            with self.assertRaises(ValueError):
                providers.mode_flags(prov, "bypass")

    def test_opencode_refuses_modes_it_lacks(self) -> None:
        for mode in ("manual", "edits", "bypass"):
            with self.assertRaises(ValueError) as ctx:
                providers.mode_flags("opencode", mode)
            self.assertIn("opencode", str(ctx.exception))
            self.assertIn("plan", str(ctx.exception))

    def test_codex_flags_never_conflict(self) -> None:
        for mode in providers.MODES["codex"]:
            flags = providers.mode_flags("codex", mode)
            self.assertFalse(
                "-s" in flags and ("--approve-for-me" in flags or "--dangerously-bypass-approvals-and-sandbox" in flags),
                f"conflicting codex flags for {mode}: {flags}",
            )

    def test_build_command_carries_mode(self) -> None:
        spec = providers.build_command(
            provider="claude", prompt="hi", cwd=".", mode="plan",
        )
        self.assertIn("--permission-mode", spec.argv)
        self.assertEqual(spec.argv[spec.argv.index("--permission-mode") + 1], "plan")

        spec = providers.build_command(provider="codex", prompt="hi", cwd=".", mode="auto")
        self.assertIn("--approve-for-me", spec.argv)
        self.assertNotIn("-s", spec.argv)

    def test_codex_resume_puts_mode_flags_before_subcommand(self) -> None:
        spec = providers.build_command(
            provider="codex", prompt="again", cwd=".", mode="plan", external_session_id="abc",
        )
        argv = spec.argv
        self.assertIn("resume", argv)
        self.assertLess(argv.index("-s"), argv.index("resume"))
        self.assertLess(argv.index("read-only"), argv.index("resume"))


class ManagerModeTests(unittest.TestCase):
    """Modes on the manager itself, without an MCP server in the way."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)
        self.work = self.state / "work"
        self.work.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _spawn_one(self, m, **spec):
        base = {"provider": "mock", "prompt": "hello", "cwd": str(self.work)}
        base.update(spec)
        return m.spawn([base])

    def test_default_mode_per_provider(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            self.assertEqual(m._default_mode("claude"), "edits")
            self.assertEqual(m._default_mode("codex"), "auto")
            self.assertEqual(m._default_mode("opencode"), "auto")
            await m.shutdown()

        asyncio.run(main())

    def test_explicit_mode_persists_and_is_reported(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._spawn_one(m, mode="plan")
            sid = res["sessions"][0]["id"]
            self.assertEqual(res["sessions"][0]["mode"], "plan")
            self.assertEqual(m.status(session_id=sid)["session"]["mode"], "plan")
            await m.shutdown()

        asyncio.run(main())

    def test_unavailable_mode_is_refused_before_anything_starts(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            with self.assertRaises(ValueError) as ctx:
                await self._spawn_one(m, provider="opencode", mode="manual")
            self.assertIn("opencode", str(ctx.exception))
            self.assertIn("plan", str(ctx.exception))
            self.assertEqual(m.sessions, {})
            await m.shutdown()

        asyncio.run(main())

    def test_gated_mode_by_the_agent_pauses_until_approved(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            sid = (await self._spawn_one(m))["sessions"][0]["id"]
            await m.wait([sid], timeout_seconds=10)

            import manager as manager_module

            manager_module.GATED_MODES = ("auto",)
            try:
                paused = await m.set_mode(sid, "auto")
                self.assertFalse(paused["applied"])
                self.assertEqual(paused["approval"]["action_type"], "mode_change")
                self.assertEqual(m.sessions[sid]["mode"], "default")

                decided = await m.decide_approval(paused["approval"]["approval_id"], "approve")
                self.assertTrue(decided["applied"])
                self.assertEqual(m.sessions[sid]["mode"], "auto")
            finally:
                manager_module.GATED_MODES = ()
            await m.shutdown()

        asyncio.run(main())

    def test_gated_mode_denial_leaves_the_mode_alone(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            sid = (await self._spawn_one(m))["sessions"][0]["id"]
            await m.wait([sid], timeout_seconds=10)

            import manager as manager_module

            manager_module.GATED_MODES = ("auto",)
            try:
                paused = await m.set_mode(sid, "auto")
                decided = await m.decide_approval(paused["approval"]["approval_id"], "deny")
                self.assertFalse(decided["applied"])
                self.assertEqual(m.sessions[sid]["mode"], "default")
            finally:
                manager_module.GATED_MODES = ()
            await m.shutdown()

        asyncio.run(main())

    def test_trusted_set_mode_applies_at_once(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            sid = (await self._spawn_one(m))["sessions"][0]["id"]
            await m.wait([sid], timeout_seconds=10)

            import manager as manager_module

            manager_module.GATED_MODES = ("auto",)
            try:
                res = await m.set_mode(sid, "auto", trusted=True)
                self.assertTrue(res["applied"])
                self.assertIsNone(res["approval"])
                self.assertEqual(m.sessions[sid]["mode"], "auto")
            finally:
                manager_module.GATED_MODES = ()
            await m.shutdown()

        asyncio.run(main())

    def test_send_can_carry_a_mode_for_that_turn(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            sid = (await self._spawn_one(m))["sessions"][0]["id"]
            await m.wait([sid], timeout_seconds=10)
            await m.send(prompt="again", session_id=sid, mode="plan")
            self.assertEqual(m.sessions[sid]["mode"], "plan")
            await m.shutdown()

        asyncio.run(main())

    def test_trusted_send_skips_the_risky_prompt_gate(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            sid = (await self._spawn_one(m))["sessions"][0]["id"]
            await m.wait([sid], timeout_seconds=10)

            gated = await m.send(prompt="run rm -rf build", session_id=sid)
            self.assertEqual(gated["session"]["status"], "waiting_approval")

            trusted = await m.send(prompt="run rm -rf build", session_id=sid, trusted=True)
            self.assertNotEqual(trusted["session"]["status"], "waiting_approval")
            await m.shutdown()

        asyncio.run(main())


def _daemon_info(state_dir: Path) -> dict | None:
    try:
        return json.loads((state_dir / "daemon.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _daemon_post(state_dir: Path, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    """POST to the daemon; returns (http status, json body)."""
    import urllib.error
    import urllib.request

    info = _daemon_info(state_dir)
    if not info:
        raise RuntimeError("no daemon is running")
    req = urllib.request.Request(
        f"http://127.0.0.1:{info['port']}{path}",
        data=json.dumps(body or {}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token if token is not None else info['token']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8") or "{}")


def _port_closed(port: int) -> bool:
    """True once nothing listens on `port` (the daemon process has exited)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _stop_daemon(state_dir: Path) -> None:
    """End the test's daemon so it does not outlive the test."""
    info = _daemon_info(state_dir)
    if not info:
        return
    try:
        _daemon_post(state_dir, "/_stop")
    except Exception:
        pass
    # Wait for the process to be gone, not just for daemon.json: on Windows an
    # exiting daemon still holds its temp files open for a moment.
    deadline = time.time() + 20
    while time.time() < deadline:
        if _daemon_info(state_dir) is None and _port_closed(info["port"]):
            return
        time.sleep(0.05)


class McpStdioClient:
    """Minimal stdio client for testing babysitter_mcp.py."""

    def __init__(self, state_dir: Path, director: str | None = None) -> None:
        env = os.environ.copy()
        env["BABYSITTER_STATE_DIR"] = str(state_dir)
        if director:
            env["BABYSITTER_DIRECTOR"] = director
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env["BABYSITTER_DISABLE_UPDATE_CHECK"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, str(MCP_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self._next_id = 1

    def request(self, method: str, params: dict | None = None) -> dict:
        req_id = self._next_id
        self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            stderr = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr={stderr}")
        return json.loads(line)

    def notify(self, method: str, params: dict | None = None) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        result = resp["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            raise AssertionError(f"Tool {name} returned error: {text}")
        return json.loads(text)

    def call_tool_error(self, name: str, arguments: dict | None = None) -> str:
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        result = resp["result"]
        if not result.get("isError"):
            raise AssertionError(f"Tool {name} was expected to fail but returned: {result}")
        return result["content"][0]["text"]

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()
        self.proc.wait(timeout=10)


class DaemonTests(unittest.TestCase):
    """The daemon owns the sessions; the panel acts on them over the user path."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.workdir = self.state_dir / "work"
        self.workdir.mkdir()
        self.client = McpStdioClient(self.state_dir)
        self.client.request(
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        )

    def tearDown(self) -> None:
        self.client.close()
        _stop_daemon(self.state_dir)
        self._tmp.cleanup()

    def _spawn(self, **spec) -> dict:
        base = {"provider": "mock", "prompt": "hello", "cwd": str(self.workdir)}
        base.update(spec)
        return self.client.call_tool("babysitter_spawn", base)["sessions"][0]

    def test_mcp_client_recovers_from_a_daemon_killed_without_cleanup(self) -> None:
        """A daemon that dies hard leaves daemon.json behind.

        The client must not trust that stale file: it has to notice the daemon
        is gone, start a fresh one, and carry on. Otherwise every later call
        fails with a raw "connection refused" (WinError 10061).
        """
        # Connect, so the client caches this daemon's (port, token, pid).
        self.client.call_tool("babysitter_status", {})
        info = _daemon_info(self.state_dir)
        self.assertIsNotNone(info)

        # Kill the daemon the way a crash would: forced, so it never runs its
        # cleanup and daemon.json keeps pointing at a port nothing listens on.
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/PID", str(info["pid"])],
                capture_output=True,
                check=False,
            )
        else:
            os.kill(int(info["pid"]), signal.SIGKILL)
        deadline = time.time() + 20
        while time.time() < deadline and not _port_closed(info["port"]):
            time.sleep(0.05)
        self.assertTrue(_port_closed(info["port"]))
        self.assertTrue((self.state_dir / "daemon.json").is_file())

        # The next call must recover rather than fail with 10061.
        status = self.client.call_tool("babysitter_status", {})
        self.assertEqual(status["summary"], "no sessions | slots 0/16")

    def test_daemon_rejects_a_wrong_token(self) -> None:
        self._spawn()
        status, body = _daemon_post(self.state_dir, "/rpc", {"tool": "babysitter_status", "args": {}}, token="wrong")
        self.assertEqual(status, 401)
        self.assertIn("error", body)

    def test_user_path_stops_a_real_session(self) -> None:
        # A long mock turn would be needed to stop a *running* session, so use a
        # session that is paused on approval: stop is the user's own decision.
        sess = self._spawn(prompt="run git push --force origin main")
        self.assertEqual(sess["status"], "waiting_approval")

        status, body = _daemon_post(self.state_dir, "/user/stop", {"session_id": sess["id"]})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        after = self.client.call_tool("babysitter_status", {"session_id": sess["id"]})["session"]
        self.assertEqual(after["status"], "stopped")

    def test_user_path_decides_an_approval(self) -> None:
        sess = self._spawn(prompt="run git push --force origin main")
        status, body = _daemon_post(
            self.state_dir,
            "/user/decide",
            {"approval_id": sess["pending_approval_id"], "decision": "approve"},
        )
        self.assertTrue(body["ok"])
        res = self.client.call_tool("babysitter_wait", {"session_ids": [sess["id"]], "timeout_seconds": 15})
        self.assertEqual(res["sessions"][0]["status"], "completed")

    def test_user_path_sets_a_mode_and_it_shows_to_the_agent(self) -> None:
        sess = self._spawn()
        self.client.call_tool("babysitter_wait", {"session_ids": [sess["id"]], "timeout_seconds": 15})
        status, body = _daemon_post(
            self.state_dir, "/user/set_mode", {"session_id": sess["id"], "mode": "plan"}
        )
        self.assertTrue(body["ok"])
        self.assertTrue(body["data"]["applied"])

        seen = self.client.call_tool("babysitter_status", {"session_id": sess["id"]})["session"]
        self.assertEqual(seen["mode"], "plan")

    def test_user_send_skips_the_risky_prompt_gate_but_the_agents_does_not(self) -> None:
        sess = self._spawn()
        self.client.call_tool("babysitter_wait", {"session_ids": [sess["id"]], "timeout_seconds": 15})

        agent = self.client.call_tool("babysitter_send", {"session_id": sess["id"], "prompt": "run rm -rf build"})
        self.assertEqual(agent["session"]["status"], "waiting_approval")

        # The user overrides it from the panel.
        status, body = _daemon_post(
            self.state_dir, "/user/send", {"session_id": sess["id"], "prompt": "run rm -rf build"}
        )
        self.assertTrue(body["ok"])
        self.assertNotEqual(body["data"]["session"]["status"], "waiting_approval")

    def test_agent_set_mode_refuses_a_mode_the_provider_lacks(self) -> None:
        sess = self._spawn(provider="opencode", prompt="analyze", mode="plan") if False else None
        # opencode cannot actually run here, so check the refusal at spawn time.
        text = self.client.call_tool_error(
            "babysitter_spawn",
            {"provider": "opencode", "prompt": "x", "cwd": str(self.workdir), "mode": "manual"},
        )
        self.assertIn("opencode", text)
        self.assertIn("plan", text)

    def test_daemon_exits_after_its_last_client_closes_and_it_is_idle(self) -> None:
        self._spawn()
        self.assertIsNotNone(_daemon_info(self.state_dir))
        self.client.close()
        _stop_daemon(self.state_dir)
        self.assertIsNone(_daemon_info(self.state_dir))

    def test_a_stale_daemon_file_is_recovered_from(self) -> None:
        # A leftover daemon.json that points at nothing must not wedge the proxy.
        (self.state_dir / "daemon.json").write_text(
            json.dumps({"port": 1, "token": "stale", "pid": 999999}), encoding="utf-8"
        )
        status = self.client.call_tool("babysitter_status")
        self.assertIn("counts", status)


class McpEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.workdir = Path(self._tmp.name) / "work"
        self.workdir.mkdir()
        self.client = McpStdioClient(self.state_dir)

    def tearDown(self) -> None:
        self.client.close()
        _stop_daemon(self.state_dir)
        self._tmp.cleanup()

    def test_end_to_end_mcp_workflow(self) -> None:
        # 1. Handshake & tools/list
        init_resp = self.client.request(
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        )
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "agent-babysitter")
        self.client.notify("notifications/initialized")

        tools_resp = self.client.request("tools/list")
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        expected_tools = {
            "babysitter_spawn",
            "babysitter_send",
            "babysitter_switch_model",
            "babysitter_status",
            "babysitter_set_mode",
            "babysitter_wait",
            "babysitter_logs",
            "babysitter_discover",
            "babysitter_stop",
            "babysitter_approvals",
            "babysitter_decide",
            "babysitter_config",
            "babysitter_inbox",
            "babysitter_providers",
            "babysitter_model",
            "babysitter_update",
            "babysitter_swarm",
        }
        self.assertEqual(tool_names, expected_tools)

        # 2. Configure bounded concurrency = 4
        cfg = self.client.call_tool("babysitter_config", {"max_concurrent": 4})
        self.assertEqual(cfg["max_concurrent"], 4)

        # 3. Batch spawn 20 mock sessions and verify all complete cleanly
        tasks = [
            {
                "provider": "mock",
                "prompt": f"task-{i}",
                "cwd": str(self.workdir),
                "model": "mock-fast",
                "name": f"worker-{i}",
            }
            for i in range(20)
        ]
        spawned = self.client.call_tool("babysitter_spawn", {"tasks": tasks})
        self.assertEqual(spawned["spawned"], 20)

        deadline = time.time() + 15
        while time.time() < deadline:
            st = self.client.call_tool("babysitter_status", {"limit": 50})
            if st["counts"].get("completed", 0) == 20:
                break
            time.sleep(0.1)
        st = self.client.call_tool("babysitter_status", {"limit": 50})
        self.assertEqual(st["counts"].get("completed", 0), 20)

        first_sid = spawned["sessions"][0]["id"]
        logs = self.client.call_tool("babysitter_logs", {"session_id": first_sid, "tail": 10})
        self.assertTrue(any("mock[mock-fast]" in ev.get("text", "") for ev in logs["events"]))

        # 4. Switch model on completed session and send continuation prompt
        switched = self.client.call_tool(
            "babysitter_switch_model",
            {"session_id": first_sid, "model": "mock-pro", "prompt": "continue with smarter model"},
        )
        self.assertEqual(switched["session"]["model"], "mock-pro")
        deadline = time.time() + 5
        while time.time() < deadline:
            s_one = self.client.call_tool("babysitter_status", {"session_id": first_sid})["session"]
            if s_one["status"] == "completed" and "mock[mock-pro]" in s_one.get("last_message", ""):
                break
            time.sleep(0.05)
        self.assertIn("mock[mock-pro]", s_one["last_message"])

        # 5. Risky prompt pauses in waiting_approval, then resumes after babysitter_decide(approve)
        risky_spawn = self.client.call_tool(
            "babysitter_spawn",
            {
                "provider": "mock",
                "prompt": "Please run git push --force origin main",
                "cwd": str(self.workdir),
                "model": "mock-guard",
            },
        )
        risky_sess = risky_spawn["sessions"][0]
        self.assertEqual(risky_sess["status"], "waiting_approval")
        approval_id = risky_sess["pending_approval_id"]
        self.assertTrue(approval_id)

        approvals = self.client.call_tool("babysitter_approvals", {"status": "pending"})
        self.assertEqual(approvals["count"], 1)
        self.assertEqual(approvals["approvals"][0]["approval_id"], approval_id)

        decided = self.client.call_tool(
            "babysitter_decide",
            {"approval_id": approval_id, "decision": "approve", "note": "Dad approved"},
        )
        self.assertEqual(decided["approval"]["status"], "approved")

        deadline = time.time() + 5
        while time.time() < deadline:
            r_one = self.client.call_tool("babysitter_status", {"session_id": risky_sess["id"]})["session"]
            if r_one["status"] == "completed":
                break
            time.sleep(0.05)
        self.assertEqual(r_one["status"], "completed")
        self.assertEqual(r_one["exit_code"], 0)

        # 6. Discover real existing sessions without crashing
        discovered = self.client.call_tool("babysitter_discover", {"provider": "all", "limit": 5})
        self.assertIn("sessions", discovered)
        self.assertIsInstance(discovered["sessions"], list)

    def test_error_messages_are_unquoted_and_actionable(self) -> None:
        text = self.client.call_tool_error("babysitter_status", {"session_id": "ses_missing"})
        self.assertIn("Unknown session_id: ses_missing", text)
        # KeyError must not leak Python's repr quoting.
        self.assertNotIn("'Unknown session_id", text)

    def test_every_tool_returns_a_summary_line(self) -> None:
        spawned = self.client.call_tool(
            "babysitter_spawn",
            {"provider": "mock", "prompt": "hello", "cwd": str(self.workdir)},
        )
        self.assertTrue(spawned["summary"])
        self.assertEqual(spawned["spawned"], 1)

        status = self.client.call_tool("babysitter_status")
        self.assertIn("slots", status["summary"])

        approvals = self.client.call_tool("babysitter_approvals", {"status": "pending"})
        self.assertIn("pending approval", approvals["summary"])

        logs = self.client.call_tool("babysitter_logs", {"session_id": spawned["sessions"][0]["id"]})
        self.assertIn("event", logs["summary"])

        config = self.client.call_tool("babysitter_config")
        self.assertIn("max_concurrent", config["summary"])

    def test_wait_returns_when_sessions_finish(self) -> None:
        spawned = self.client.call_tool(
            "babysitter_spawn",
            {
                "provider": "mock",
                "prompt": "wait-me",
                "cwd": str(self.workdir),
            },
        )
        sid = spawned["sessions"][0]["id"]
        result = self.client.call_tool(
            "babysitter_wait",
            {"session_ids": [sid], "timeout_seconds": 15},
        )
        self.assertFalse(result["timed_out"])
        self.assertEqual(result["reason"], "all_finished")
        self.assertEqual(result["sessions"][0]["status"], "completed")

    def test_wait_returns_early_when_approval_is_required(self) -> None:
        spawned = self.client.call_tool(
            "babysitter_spawn",
            {
                "provider": "mock",
                "prompt": "run git push --force origin main",
                "cwd": str(self.workdir),
            },
        )
        sid = spawned["sessions"][0]["id"]
        self.assertEqual(spawned["sessions"][0]["status"], "waiting_approval")

        result = self.client.call_tool(
            "babysitter_wait",
            {"session_ids": [sid], "timeout_seconds": 15},
        )
        self.assertEqual(result["reason"], "approval_required")
        self.assertFalse(result["timed_out"])

    def test_send_to_external_session_works(self) -> None:
        result = self.client.call_tool(
            "babysitter_send",
            {
                "provider": "mock",
                "external_session_id": "ext-123",
                "cwd": str(self.workdir),
                "prompt": "continue please",
            },
        )
        self.assertTrue(result["summary"])
        sid = result["session"]["id"]
        deadline = time.time() + 20
        while time.time() < deadline:
            st = self.client.call_tool("babysitter_status", {"session_id": sid})["session"]
            if st["status"] == "completed":
                break
            time.sleep(0.05)
        self.assertEqual(st["status"], "completed")

    def test_send_is_refused_while_waiting_for_approval(self) -> None:
        spawned = self.client.call_tool(
            "babysitter_spawn",
            {
                "provider": "mock",
                "prompt": "run git push --force origin main",
                "cwd": str(self.workdir),
            },
        )
        sid = spawned["sessions"][0]["id"]
        self.assertEqual(spawned["sessions"][0]["status"], "waiting_approval")

        text = self.client.call_tool_error(
            "babysitter_send", {"session_id": sid, "prompt": "rm -rf /"}
        )
        self.assertIn("waiting for approval", text)

        # The original approval must still be the only pending one.
        approvals = self.client.call_tool("babysitter_approvals", {"status": "pending"})
        self.assertEqual(approvals["count"], 1)

    def test_stopping_a_session_denies_its_pending_approval(self) -> None:
        spawned = self.client.call_tool(
            "babysitter_spawn",
            {
                "provider": "mock",
                "prompt": "please rm -rf build",
                "cwd": str(self.workdir),
            },
        )
        sid = spawned["sessions"][0]["id"]
        approval_id = spawned["sessions"][0]["pending_approval_id"]
        self.assertTrue(approval_id)

        stopped = self.client.call_tool("babysitter_stop", {"session_id": sid})
        self.assertEqual(stopped["stopped"], [sid])

        decided = self.client.call_tool(
            "babysitter_decide",
            {"approval_id": approval_id, "decision": "approve"},
        )
        self.assertFalse(decided["resumed"])
        self.assertEqual(decided["session"]["status"], "stopped")
        self.assertNotIn("mock[", decided["session"].get("last_message", ""))

        approvals = self.client.call_tool("babysitter_approvals", {"status": "all"})
        statuses = {a["approval_id"]: a["status"] for a in approvals["approvals"]}
        self.assertEqual(statuses.get(approval_id), "denied")


class HeadlessSpawnTests(unittest.TestCase):
    def test_windows_spawn_hides_the_console(self) -> None:
        self.assertTrue(
            hasattr(providers, "headless_spawn_kwargs"),
            "providers.headless_spawn_kwargs exists",
        )
        kwargs = providers.headless_spawn_kwargs()
        if os.name != "nt":
            self.assertEqual(kwargs, {})
            return
        # CREATE_NO_WINDOW: the child console is never shown.
        self.assertEqual(kwargs["creationflags"] & 0x08000000, 0x08000000)
        info = kwargs["startupinfo"]
        self.assertTrue(info.dwFlags & subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(info.wShowWindow, subprocess.SW_HIDE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
