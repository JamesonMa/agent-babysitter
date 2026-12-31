"""Comprehensive v2 tests: model routing, provider registry, updater,
non-blocking inbox, webhooks, MCP tools, installers, and board assets."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = PLUGIN_DIR / "server"
TESTS_DIR = Path(__file__).resolve().parent
for p in (str(SERVER_DIR), str(TESTS_DIR), str(PLUGIN_DIR / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import daemon as daemon_module  # noqa: E402
import install_agents as installer_agents  # noqa: E402
import models  # noqa: E402
import policy  # noqa: E402
import providers  # noqa: E402
import updater  # noqa: E402
from manager import SessionManager  # noqa: E402
from test_babysitter import McpStdioClient, _stop_daemon, _daemon_post  # noqa: E402


def _make_home(files: dict[str, str]) -> Path:
    home = Path(tempfile.mkdtemp(prefix="baby-home-"))
    for rel, text in files.items():
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return home


def _cleanup_home(home: Path) -> None:
    shutil.rmtree(home, ignore_errors=True)


class ModelRoutingTests(unittest.TestCase):
    def test_fingerprint_backend_cases(self) -> None:
        cases = [
            ("https://api.deepseek.com/v1", "deepseek"),
            ("https://api.minimax.chat/v1", "minimax"),
            ("MiniMax-M4", "minimax"),
            ("kimi-k3.1-pro via moonshot", "moonshot"),
            ("mimo-v2.6-flash", "mimo"),
            ("grok-4.7 via x.ai", "xai"),
            ("https://open.bigmodel.cn/api/paas/v4", "zhipu"),
            ("https://dashscope.aliyuncs.com/compatible-mode", "qwen"),
            ("generativelanguage.googleapis.com", "google"),
            ("https://openrouter.ai/api/v1", "openrouter"),
            ("http://localhost:11434/v1", "local"),
            ("https://api.anthropic.com", "anthropic"),
            ("https://api.openai.com/v1", "openai"),
            ("totally unknown", "unknown"),
            ("", "unknown"),
        ]
        for hint, expected in cases:
            self.assertEqual(models.fingerprint_backend(hint), expected, hint)

    def test_deepseek_rule_via_env(self) -> None:
        env = {"ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic", "ANTHROPIC_MODEL": "deepseek-chat"}
        home = _make_home({})
        try:
            for tier in ("cheap", "standard"):
                decision = models.resolve_model("claude", tier=tier, env=env, home=home)
                self.assertEqual(decision["backend"], "deepseek")
                self.assertEqual(decision["model"], "deepseek-flash")
                self.assertEqual(decision["rule"], "deepseek_flash")
                self.assertEqual(decision["owner"], "worker")
        finally:
            _cleanup_home(home)

    def test_minimax_rule_via_cc_switch(self) -> None:
        cc = {
            "claude": {
                "current": "mm",
                "providers": {
                    "anthropic": {"settingsConfig": {"env": {"ANTHROPIC_BASE_URL": "https://api.anthropic.com"}}},
                    "mm": {"settingsConfig": {"env": {"ANTHROPIC_BASE_URL": "https://api.minimax.io/anthropic",
                                                     "ANTHROPIC_MODEL": "MiniMax-M3.1-Flash"}}},
                },
            }
        }
        home = _make_home({".cc-switch/config.json": json.dumps(cc)})
        try:
            detected = models.detect_for_provider("claude", env={}, home=home)
            self.assertEqual(detected["backend"], "minimax")
            self.assertIn("cc-switch", detected["source"])
            decision = models.resolve_model("claude", tier="cheap", env={}, home=home)
            self.assertEqual(decision["model"], "MiniMax-M3.1-Flash")
            self.assertEqual(decision["rule"], "minimax_cheapest_flash")
        finally:
            _cleanup_home(home)

    def test_cc_switch_deepseek_current_provider(self) -> None:
        cc = {
            "claude": {
                "currentProvider": "ds",
                "providers": {"ds": {"name": "DeepSeek", "config": {"baseUrl": "https://api.deepseek.com"}}},
            }
        }
        home = _make_home({".cc-switch/config.json": json.dumps(cc)})
        try:
            decision = models.resolve_model("claude", tier="cheap", env={}, home=home)
            self.assertEqual(decision["backend"], "deepseek")
            self.assertEqual(decision["model"], "deepseek-flash")
        finally:
            _cleanup_home(home)

    def test_cc_switch_v4_sqlite_detection(self) -> None:
        import sqlite3

        home = _make_home({})
        cc_dir = home / ".cc-switch"
        cc_dir.mkdir(parents=True, exist_ok=True)
        (cc_dir / "settings.json").write_text(json.dumps({
            "currentProviderClaude": "ds-provider",
            "currentProviderCodex": "kimi-provider",
        }), encoding="utf-8")
        conn = sqlite3.connect(cc_dir / "cc-switch.db")
        conn.execute(
            "CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, "
            "settings_config TEXT, is_current INTEGER, category TEXT)"
        )
        conn.executemany("INSERT INTO providers VALUES (?,?,?,?,?,?)", [
            ("ds-provider", "claude", "DeepSeek", json.dumps({"env": {
                "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash[1M]",
                "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4-pro[1M]",
            }}), 1, "cn_official"),
            ("mm-provider", "claude", "MiniMax", json.dumps({"env": {
                "ANTHROPIC_BASE_URL": "https://api.minimax.cn/anthropic",
                "ANTHROPIC_MODEL": "MiniMax-M3.1-Flash[1M]",
            }}), 0, "cn_official"),
            ("kimi-provider", "codex", "Kimi", json.dumps({
                "auth": {"OPENAI_API_KEY": "sk-not-read"},
                "config": 'model = "kimi-k3.1-pro"\nmodel_provider = "custom"\n\n'
                          '[model_providers.custom]\nbase_url = "https://api.moonshot.cn/v1"\n',
            }), 1, "custom"),
        ])
        conn.commit()
        conn.close()
        try:
            detected = models.detect_for_provider("claude", env={}, home=home)
            self.assertEqual(detected["backend"], "deepseek")
            self.assertIn("cc-switch.db", detected["source"])
            self.assertEqual(detected["detected_model"], "deepseek-flash")
            self.assertEqual(
                models.resolve_model("claude", tier="cheap", env={}, home=home)["model"],
                "deepseek-flash",
            )
            frontier = models.resolve_model(
                "claude", tier="frontier", env={}, home=home,
                policy={"frontier_delegate": True},
            )
            self.assertEqual(frontier["model"], "deepseek-v4-pro")
            kimi = models.detect_for_provider("codex", env={}, home=home)
            self.assertEqual(kimi["backend"], "moonshot")
            self.assertEqual(kimi["detected_model"], "kimi-k3.1-pro")
            self.assertEqual(
                models.resolve_model("codex", tier="cheap", env={}, home=home)["model"],
                "kimi-k3.1-pro",
            )
        finally:
            _cleanup_home(home)

    def test_live_config_wins_and_claude_alias_resolves(self) -> None:
        # Claude Code: settings.json says model "sonnet"; the gateway env maps
        # sonnet -> deepseek-flash[1M]; the real id is deepseek-flash.
        home = _make_home({
            ".claude/settings.json": json.dumps({
                "model": "sonnet",
                "env": {
                    "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1M]",
                },
            }),
        })
        try:
            d = models.detect_for_provider("claude", env={}, home=home)
            self.assertEqual(d["backend"], "deepseek")
            self.assertEqual(d["detected_model"], "deepseek-flash")
            self.assertNotIn("cc-switch", d["source"])
        finally:
            _cleanup_home(home)

        # Codex: a live ~/.codex/config.toml wins over a stale CC Switch row.
        import sqlite3

        home = _make_home({})
        cc_dir = home / ".cc-switch"
        cc_dir.mkdir(parents=True)
        conn = sqlite3.connect(cc_dir / "cc-switch.db")
        conn.execute(
            "CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, "
            "settings_config TEXT, is_current INTEGER, category TEXT)"
        )
        conn.execute("INSERT INTO providers VALUES (?,?,?,?,?,?)", (
            "kimi-provider", "codex", "Kimi",
            json.dumps({"config": 'model = "kimi-k3.1-pro"\nbase_url = "https://api.moonshot.cn/v1"\n'}),
            1, "custom",
        ))
        conn.commit()
        conn.close()
        (cc_dir / "settings.json").write_text(
            json.dumps({"currentProviderCodex": "kimi-provider"}), encoding="utf-8"
        )
        (home / ".codex").mkdir()
        (home / ".codex" / "config.toml").write_text(
            'model_provider = "nwafu"\nmodel = "gpt-6-astra"\n\n'
            '[model_providers.nwafu]\nbase_url = "https://api.nwafu-ai.cn/v1"\n',
            encoding="utf-8",
        )
        try:
            d = models.detect_for_provider("codex", env={}, home=home)
            self.assertEqual(d["backend"], "openai")
            self.assertEqual(d["detected_model"], "gpt-6-astra")
            self.assertEqual(
                models.resolve_model("codex", tier="cheap", env={}, home=home)["model"],
                "gpt-6-luna",
            )
        finally:
            _cleanup_home(home)

    def test_codex_toml_detects_deepseek_and_minimax(self) -> None:
        for base_url, expected_backend, expected_model in [
            ("https://api.deepseek.com/v1", "deepseek", "deepseek-flash"),
            ("https://api.minimax.io/v1", "minimax", "MiniMax-M3.1-Flash"),
        ]:
            home = _make_home({
                ".codex/config.toml": f'model = "some-model"\nmodel_provider = "custom"\n\n[model_providers.custom]\nbase_url = "{base_url}"\n',
            })
            try:
                decision = models.resolve_model("codex", tier="cheap", env={}, home=home)
                self.assertEqual(decision["backend"], expected_backend)
                self.assertEqual(decision["model"], expected_model)
            finally:
                _cleanup_home(home)

    def test_claude_settings_env_detection(self) -> None:
        settings = {"env": {"ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic"}, "model": "deepseek-chat"}
        home = _make_home({".claude/settings.json": json.dumps(settings)})
        try:
            info = models.detect_for_provider("claude", env={}, home=home)
            self.assertEqual(info["backend"], "deepseek")
            self.assertEqual(info["detected_model"], "deepseek-chat")
            self.assertIn("settings.json", info["source"])
        finally:
            _cleanup_home(home)

    def test_frontier_goes_to_director_or_backend_frontier(self) -> None:
        env = {"MINIMAX_BASE_URL": "https://api.minimax.io/v1"}
        home = _make_home({})
        try:
            decision = models.resolve_model("minimax", tier="frontier", env=env, home=home)
            self.assertEqual(decision["owner"], "director")
            self.assertIsNone(decision["model"])
            self.assertEqual(decision["rule"], "frontier_director")
            self.assertEqual(decision["backend"], "minimax")
            self.assertIn("MiniMax-M4", decision["reason"])

            delegated = models.resolve_model(
                "minimax", tier="frontier", env=env, home=home,
                policy={"frontier_delegate": True},
            )
            self.assertEqual(delegated["owner"], "worker")
            self.assertEqual(delegated["model"], "MiniMax-M4")
            self.assertEqual(delegated["rule"], "frontier_delegate")

            # M4 is MiniMax's frontier model; other backends use their own.
            anth_env = {"ANTHROPIC_BASE_URL": "https://api.anthropic.com"}
            anth = models.resolve_model(
                "claude", tier="frontier", env=anth_env, home=home,
                policy={"frontier_delegate": True},
            )
            self.assertEqual(anth["backend"], "anthropic")
            self.assertEqual(anth["model"], "claude-fable-5-2")
            self.assertEqual(anth["rule"], "frontier_delegate")

            override = models.resolve_model(
                "claude", tier="frontier", env=anth_env, home=home,
                policy={"frontier_delegate": True, "frontier_model": "my-frontier"},
            )
            self.assertEqual(override["model"], "my-frontier")

            info = models.models_for_backend("anthropic", policy={"frontier_delegate": True})
            self.assertEqual(info["frontier"]["delegate_model"], "claude-fable-5-2")
            self.assertEqual(info["frontier"]["owner"], "worker")
            self.assertIn("claude-opus-5-5", info["known"])
            self.assertNotIn("MiniMax-M4", info["known"])

            # Opus 5.5 stays available as a cheaper explicit frontier choice.
            opus_frontier = models.resolve_model(
                "claude", tier="frontier", env=anth_env, home=home,
                policy={"frontier_delegate": True, "catalog": {"anthropic": {"frontier": "claude-opus-5-5"}}},
            )
            self.assertEqual(opus_frontier["model"], "claude-opus-5-5")
        finally:
            _cleanup_home(home)

    def test_real_codex_debug_models_catalog_when_installed(self) -> None:
        try:
            prefix = providers.resolve_cli_prefix("codex")
        except FileNotFoundError:
            self.skipTest("codex CLI not installed")
        live = models.discover_cli_models("codex", force=True)
        if not live:
            self.skipTest("codex debug models returned no catalog")
        slugs = {m["slug"] for m in live}
        # Current Codex catalog includes these real slugs.
        self.assertIn("gpt-6.2-sol", slugs)
        self.assertIn("gpt-6.2-astra", slugs)
        self.assertGreaterEqual(len(live), 10)

    def test_explicit_model_bypasses_rules(self) -> None:
        env = {"ANTHROPIC_BASE_URL": "https://api.deepseek.com"}
        home = _make_home({})
        try:
            decision = models.resolve_model("claude", tier="cheap", explicit_model="my-model", env=env, home=home)
            self.assertEqual(decision["model"], "my-model")
            self.assertEqual(decision["rule"], "explicit_model")
            self.assertEqual(decision["backend"], "deepseek")
        finally:
            _cleanup_home(home)

    def test_catalog_override_and_native_backends(self) -> None:
        home = _make_home({})
        try:
            decision = models.resolve_model(
                "claude", tier="cheap", env={}, home=home,
                policy={"catalog": {"anthropic": {"cheap": "tiny-claude"}}},
            )
            self.assertEqual(decision["backend"], "anthropic")
            self.assertEqual(decision["model"], "tiny-claude")
            self.assertEqual(decision["rule"], "catalog_anthropic_cheap")
            self.assertEqual(models.resolve_model("codex", tier="standard", env={}, home=home)["model"], "gpt-6.2-sol")
            self.assertEqual(models.resolve_model("gemini", tier="cheap", env={}, home=home)["model"], "gemini-helium")
        finally:
            _cleanup_home(home)

    def test_claude_aliases_and_current_ids(self) -> None:
        home = _make_home({})
        try:
            for alias, expected in [
                ("haiku", "claude-haiku-5-5"),
                ("sonnet", "claude-sonnet-5-6"),
                ("opus", "claude-opus-5-6"),
                ("fable", "claude-fable-5-2"),
                ("mythos", "claude-mythos-5-2"),
            ]:
                det = models.detect_for_provider("claude", env={"ANTHROPIC_MODEL": alias}, home=home)
                self.assertEqual(det["detected_model"], expected, alias)
            # Anthropic gateway override wins for the alias, and [1M] suffix is stripped.
            det = models.detect_for_provider(
                "claude",
                env={"ANTHROPIC_MODEL": "fable", "ANTHROPIC_DEFAULT_FABLE_MODEL": "deepseek-flash[1M]"},
                home=home,
            )
            self.assertEqual(det["detected_model"], "deepseek-flash")
            # settings.json model alias resolves through settings env mapping.
            h2 = _make_home({".claude/settings.json": json.dumps({
                "model": "opus",
                "env": {"ANTHROPIC_BASE_URL": "https://api.anthropic.com",
                        "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4-pro[1M]"},
            })})
            try:
                det2 = models.detect_for_provider("claude", env={}, home=h2)
                self.assertEqual(det2["detected_model"], "deepseek-v4-pro")
            finally:
                _cleanup_home(h2)
            # Known list carries both Fable 5.2 and Mythos 5.2 real ids plus the 5.6 generation.
            known = models.DEFAULT_CATALOG and models.KNOWN_MODELS["anthropic"]
            self.assertIn("claude-fable-5-2", known)
            self.assertIn("claude-mythos-5-2", known)
            self.assertIn("claude-opus-5-5", known)
            self.assertIn("claude-opus-5-6", known)
            self.assertIn("claude-sonnet-5-6", known)
        finally:
            _cleanup_home(home)

    def test_codex_catalog_and_profile_detection(self) -> None:
        home = _make_home({})
        try:
            # Frontier OpenAI model is the current GPT-6.3 Astra (released Dec 11, 2026).
            dec = models.resolve_model(
                "codex", tier="frontier", env={}, home=home,
                policy={"frontier_delegate": True},
            )
            self.assertEqual(dec["model"], "gpt-6.3-astra")
            for slug in ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna", "gpt-6-sol", "gpt-5.5"):
                self.assertIn(slug, models.KNOWN_MODELS["openai"])
            # Active profile model is detected from config.toml.
            h2 = _make_home({".codex/config.toml": (
                'profile = "work"\n'
                'model = "gpt-6-luna"\n'
                'model_provider = "custom"\n\n'
                '[model_providers.custom]\nbase_url = "https://api.openai.com/v1"\n\n'
                '[profiles.work]\nmodel = "gpt-6.2-astra"\n'
            )})
            try:
                det = models.detect_for_provider("codex", env={}, home=h2)
                self.assertEqual(det["backend"], "openai")
                self.assertEqual(det["detected_model"], "gpt-6.2-astra")
            finally:
                _cleanup_home(h2)
        finally:
            _cleanup_home(home)

    def test_codex_live_model_discovery_and_effort_wiring(self) -> None:
        fake_models = [
            {"slug": "gpt-6.2-sol", "display_name": "GPT-6.2-Sol", "priority": 1, "visibility": "list", "description": "go-to"},
            {"slug": "gpt-6.2-astra", "display_name": "GPT-6.2-Astra", "priority": 2, "visibility": "list", "description": "capable"},
            {"slug": "gpt-6-luna", "display_name": "GPT-6-Luna", "priority": 7, "visibility": "list", "description": "fast"},
            {"slug": "gpt-hidden", "display_name": "Hidden", "priority": 11, "visibility": "hide", "description": "hidden"},
        ]
        home = _make_home({})
        try:
            with mock.patch("models.discover_cli_models", return_value=fake_models):
                info = models.models_for_provider("codex", env={}, home=home, discover=True)
            self.assertEqual(info["tiers"], {
                "cheap": "gpt-6-luna", "standard": "gpt-6.2-sol", "frontier": "gpt-6.2-astra",
            })
            self.assertEqual(info["known"], ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6-luna"])
            self.assertEqual(info["discovered"]["source"], "codex debug models")
            self.assertEqual(len(info["discovered"]["models"]), 4)
            self.assertTrue(any(m["visibility"] == "hide" for m in info["discovered"]["models"]))
            # Explicit catalog override is respected over live tiers.
            with mock.patch("models.discover_cli_models", return_value=fake_models):
                info2 = models.models_for_provider(
                    "codex", env={}, home=home, discover=True,
                    policy={"catalog": {"openai": {"standard": "my-gpt"}}},
                )
            self.assertEqual(info2["tiers"]["standard"], "my-gpt")  # explicit catalog override respected

            # Codex reasoning effort is passed as -c model_reasoning_effort="...".
            with mock.patch("providers.resolve_cli_prefix", return_value=["codex"]):
                cmd = providers.build_command("codex", "hi", ".", model="gpt-6.2-sol", effort="high")
                self.assertIn("-c", cmd.argv)
                self.assertIn('model_reasoning_effort="high"', cmd.argv)
                rcmd = providers.build_command(
                    "codex", "again", ".", effort="medium", external_session_id="sid1",
                )
                self.assertIn('model_reasoning_effort="medium"', rcmd.argv)
                self.assertLess(rcmd.argv.index('model_reasoning_effort="medium"'), rcmd.argv.index("resume"))
            # provider_info with probe=False does not spawn codex; discover=True uses the mocked catalog.
            with mock.patch("models.discover_cli_models", return_value=fake_models):
                pinfo = providers.provider_info("codex", probe=False, discover=True)
            self.assertEqual(len(pinfo["models"]["discovered"]["models"]), 4)
        finally:
            _cleanup_home(home)

    def test_claude_code_uses_deepseek_from_settings_json(self) -> None:
        home = _make_home({})
        try:
            (home / ".claude").mkdir(parents=True, exist_ok=True)
            (home / ".claude" / "settings.json").write_text(json.dumps({
                "env": {
                    "ANTHROPIC_AUTH_TOKEN": "sk-secret-do-not-leak",
                    "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
                    "ANTHROPIC_MODEL": "deepseek-flash[1M]",
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1M]",
                    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash[1M]",
                    "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4-pro[1M]",
                },
                "modelSettings": {
                    "claude-haiku-5-5": {},
                    "claude-opus-5-5": {},
                    "claude-sonnet-5-5": {},
                },
            }), encoding="utf-8")
            det = models.detect_for_provider("claude", env={}, home=home)
            self.assertEqual(det["backend"], "deepseek")
            self.assertEqual(det["detected_model"], "deepseek-flash")
            self.assertIn("~/.claude/settings.json", det["source"])
            self.assertNotIn("sk-secret-do-not-leak", json.dumps(det))
            # The [1M] suffix is stripped from configured model ids too.
            self.assertIn("deepseek-flash", det["configured_models"])
            self.assertIn("deepseek-v4-pro", det["configured_models"])
            self.assertIn("claude-opus-5-5", det["configured_models"])
            info = models.models_for_provider("claude", env={}, home=home)
            self.assertEqual(info["backend"], "deepseek")
            self.assertIn("deepseek-flash", info["configured_models"])
            self.assertIn("deepseek-v4-pro", info["known"])
            self.assertIn("claude-mythos-5-2", info["known"])
            dec = models.resolve_model("claude", tier="cheap", env={}, home=home)
            self.assertEqual(dec["backend"], "deepseek")
            self.assertEqual(dec["model"], "deepseek-flash")
            # Claude Code takes any explicit model id overridingly.
            cmd = providers.build_command("claude", "hi", ".", model="claude-mythos-5-2")
            self.assertIn("--model", cmd.argv)
            self.assertIn("claude-mythos-5-2", cmd.argv)
        finally:
            _cleanup_home(home)

    def test_uniform_config_detection_for_all_agents(self) -> None:
        import sqlite3

        home = _make_home({
            ".config/opencode/opencode.json": json.dumps({
                "model": "deepseek/deepseek-v4-pro",
                "provider": {
                    "deepseek": {
                        "options": {"baseURL": "https://api.deepseek.com/v1"},
                        "models": {"deepseek-flash": {}, "deepseek-v4-pro": {}},
                    },
                },
            }),
            ".openclaw/openclaw.json": json.dumps({
                "agents": {"defaults": {"model": {"primary": "deepseek/deepseek-flash"}}},
                "models": {"providers": {
                    "deepseek": {
                        "baseUrl": "https://api.deepseek.com",
                        "models": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}],
                    },
                }},
            }),
            ".hermes/config.yaml": (
                "custom_providers:\n"
                "  - name: deepseek\n"
                "    base_url: https://api.deepseek.com\n"
                "    models:\n"
                "      deepseek-v4-pro:\n"
                "        context_length: 1000000\n"
                "      deepseek-v4-flash:\n"
                "        context_length: 1000000\n"
                "model:\n"
                "  default: deepseek-v4-pro\n"
                "  provider: deepseek\n"
            ),
            ".grok/config.toml": (
                '[models]\ndefault = "grok-4.5"\n\n'
                '[model."grok-4.5"]\nmodel = "claude-opus-5-5"\n'
                'base_url = "https://api.nwafu-ai.cn/v1"\n'
            ),
            ".codebuddy/settings.json": json.dumps({"model": "gpt-6.1-sol"}),
            ".copilot/config.json": (
                "// managed automatically\n"
                "{\n"
                '  "firstLaunchAt": "2026-10-08T11:29:47.390Z",\n'
                '  "appTipShown": true,\n'
                "}\n"
            ),
            ".gemini/settings.json": json.dumps({"security": {"auth": {"selectedType": "gemini-api-key"}}}),
            ".cc-switch/settings.json": json.dumps({"currentProviderGemini": "provider-gemini"}),
        })
        try:
            db_path = home / ".cc-switch" / "cc-switch.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, settings_config TEXT, "
                "is_current INTEGER, category TEXT)"
            )
            conn.execute(
                "INSERT INTO providers VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "provider-gemini", "gemini", "nwafugpt",
                    json.dumps({
                        "env": {
                            "GOOGLE_GEMINI_BASE_URL": "https://api.nwafu-ai.cn/v1",
                            "GEMINI_MODEL": "claude-opus-5-5",
                        }
                    }),
                    1, None,
                ),
            )
            conn.commit()
            conn.close()

            opencode = models.detect_for_provider("opencode", env={}, home=home)
            self.assertEqual(opencode["backend"], "deepseek")
            self.assertEqual(opencode["detected_model"], "deepseek/deepseek-v4-pro")
            self.assertIn("deepseek/deepseek-flash", opencode["configured_models"])
            self.assertIn("opencode.json", opencode["source"])

            openclaw = models.detect_for_provider("openclaw", env={}, home=home)
            self.assertEqual(openclaw["backend"], "deepseek")
            self.assertEqual(openclaw["detected_model"], "deepseek/deepseek-flash")
            self.assertIn("deepseek/deepseek-v4-pro", openclaw["configured_models"])

            hermes = models.detect_for_provider("hermes", env={}, home=home)
            self.assertEqual(hermes["backend"], "deepseek")
            self.assertEqual(hermes["detected_model"], "deepseek-v4-pro")
            self.assertIn("deepseek-v4-flash", hermes["configured_models"])
            self.assertIn("config.yaml", hermes["source"])

            grok = models.detect_for_provider("grok", env={}, home=home)
            self.assertEqual(grok["backend"], "anthropic")
            self.assertEqual(grok["detected_model"], "claude-opus-5-5")
            self.assertIn("grok-4.5", grok["configured_models"])

            codebuddy = models.detect_for_provider("codebuddy", env={}, home=home)
            self.assertEqual(codebuddy["backend"], "openai")
            self.assertEqual(codebuddy["detected_model"], "gpt-6.1-sol")

            copilot = models.detect_for_provider("copilot", env={}, home=home)
            self.assertEqual(copilot["backend"], "openai")
            self.assertIsNone(copilot["detected_model"])
            self.assertIn("config.json", copilot["source"])

            gemini = models.detect_for_provider("gemini", env={}, home=home)
            self.assertEqual(gemini["backend"], "anthropic")
            self.assertEqual(gemini["detected_model"], "claude-opus-5-5")
            self.assertNotEqual(gemini["detected_model"], "GOOGLE_GEMINI_BASE_URL")
            self.assertIn("cc-switch.db", gemini["source"])

            # Configured models surface in provider metadata and stay routable.
            oc_info = models.models_for_provider("opencode", env={}, home=home)
            self.assertIn("deepseek/deepseek-v4-pro", oc_info["known"])
            self.assertIn("deepseek/deepseek-flash", oc_info["known"])
            self.assertEqual(oc_info["configured_models"][0], "deepseek/deepseek-v4-pro")
            dec = models.resolve_model(
                "opencode", tier="cheap", explicit_model="deepseek/deepseek-v4-pro",
                env={}, home=home,
            )
            self.assertEqual(dec["model"], "deepseek/deepseek-v4-pro")
            self.assertEqual(dec["rule"], "explicit_model")
        finally:
            _cleanup_home(home)

    def test_unknown_tier_rejected(self) -> None:
        with self.assertRaises(ValueError):
            models.resolve_model("claude", tier="turbo")

    def test_detect_all(self) -> None:
        home = _make_home({})
        try:
            rows = models.detect_all(["claude", "codex", "kimi"], env={}, home=home)
            self.assertEqual(set(rows), {"claude", "codex", "kimi"})
            self.assertEqual(rows["claude"]["backend"], "anthropic")
            self.assertEqual(rows["codex"]["backend"], "openai")
            self.assertEqual(rows["kimi"]["backend"], "moonshot")
        finally:
            _cleanup_home(home)


class ProviderRegistryTests(unittest.TestCase):
    REQUIRED = {
        "claude", "codex", "opencode", "kimi", "minimax", "pi", "omp",
        "hermes", "openclaw", "copilot", "cursor", "agy", "gemini",
        "qwen", "qoder", "codebuddy", "kilo", "cline", "continue", "crush",
        "aider", "goose", "amp", "droid", "openhands", "grok", "mimo", "mock",
    }

    def test_all_requested_providers_registered(self) -> None:
        names = set(providers.list_provider_names())
        self.assertTrue(self.REQUIRED.issubset(names), self.REQUIRED - names)
        self.assertEqual(names, self.REQUIRED)
        self.assertEqual(len(names), 28)
        # ChatGPT is not a separate CLI; it aliases the real OpenAI Codex CLI.
        self.assertNotIn("chatgpt", names)
        self.assertEqual(providers.normalize_provider("chatgpt"), "codex")
        # Oh My Pi (omp) and Pi (pi) are distinct projects/binaries.
        self.assertEqual(providers.get_spec("pi").binaries, ("pi",))
        self.assertEqual(providers.get_spec("omp").binaries, ("omp",))
        self.assertEqual(providers.get_spec("agy").binaries, ("agy",))
        self.assertEqual(providers.get_spec("minimax").binaries, ("mcode",))
        # No headless-CLI-less GUI apps in the worker registry.
        self.assertFalse({"windsurf", "zed"} & names)

    def test_aliases(self) -> None:
        aliases = {
            "claude-code": "claude",
            "openai-codex": "codex",
            "open-code": "opencode",
            "kimi-code": "kimi",
            "minimax-code": "minimax",
            "oh-my-pi": "omp",
            "ohmy-pi": "omp",
            "pi-code": "pi",
            "omp": "omp",
            "chatgpt": "codex",
            "antigravity": "agy",
            "hermes-agent": "hermes",
            "open-claw": "openclaw",
            "github-copilot": "copilot",
            "cursor-cli": "cursor",
            "cursor-agent": "cursor",
            "gemini-cli": "gemini",
            "qwen-code": "qwen",
            "factory": "droid",
            "continue-cli": "continue",
            "kimi-cli": "kimi",
            "minimax-code": "minimax",
            "mcode": "minimax",
            "codebuddy-code": "codebuddy",
            "tencent-codebuddy": "codebuddy",
            "qoder-cli": "qoder",
            "kilocode": "kilo",
            "kilo-code": "kilo",
            "mimo-code": "mimo",
        }
        for alias, canonical in aliases.items():
            self.assertEqual(providers.normalize_provider(alias), canonical, alias)
            self.assertTrue(providers.is_supported(alias), alias)

    def test_agy_uses_real_modes_effort_and_home_bin_dir(self) -> None:
        with mock.patch("providers.resolve_cli_prefix", return_value=["agy"]):
            self.assertEqual(providers.mode_flags("agy", "plan"), ["--mode", "plan"])
            self.assertEqual(providers.mode_flags("agy", "edits"), ["--mode", "accept-edits"])
            self.assertEqual(providers.mode_flags("agy", "auto"), ["--mode", "auto"])
            cmd = providers.build_command(
                "agy", "hi", ".", model="gemini-helium-high", effort="xhigh",
                external_session_id="conv-1", mode="plan",
            )
        self.assertEqual(
            cmd.argv,
            ["agy", "--mode", "plan", "--model", "gemini-helium-high",
             "--effort", "xhigh", "--resume", "conv-1", "-p", "hi"],
        )
        home = Path(tempfile.mkdtemp(prefix="baby-agy-"))
        try:
            binary = home / ".gemini" / "bin" / ("agy.exe" if os.name == "nt" else "agy")
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"")
            if os.name != "nt":
                binary.chmod(0o755)
            with mock.patch.object(providers.Path, "home", return_value=home), \
                    mock.patch("providers.shutil.which", return_value=None):
                self.assertEqual(providers.resolve_cli_prefix("antigravity"), [str(binary)])
        finally:
            shutil.rmtree(home, ignore_errors=True)

    def test_every_declared_mode_has_flags_and_refusals(self) -> None:
        for name in providers.list_provider_names():
            modes = providers.available_modes(name)
            self.assertIn("default", modes)
            for mode in modes:
                flags = providers.mode_flags(name, mode)
                self.assertIsInstance(flags, list)
            with self.assertRaises(ValueError) as ctx:
                providers.mode_flags(name, "bypass")
            self.assertIn(name if name != "mock" else "mock", str(ctx.exception))
            self.assertIn("Available:", str(ctx.exception))

    def test_build_command_for_every_provider(self) -> None:
        mock_spec = providers.build_command("mock", "hello", ".", model="m")
        self.assertEqual(mock_spec.argv[0], sys.executable)
        with mock.patch("providers.resolve_cli_prefix", return_value=["agentcli"]):
            for name in providers.list_provider_names():
                if name == "mock":
                    continue
                spec = providers.build_command(name, "do the thing", ".", model="m1")
                argv = spec.argv
                self.assertEqual(argv[0], "agentcli", name)
                self.assertIn("do the thing", argv, name)
                # Model flag precedes model value for every adapter that accepts models.
                pspec = providers.get_spec(name)
                if pspec.model_flag:
                    self.assertIn("m1", argv, name)
                    idx = argv.index(pspec.model_flag[0])
                    self.assertEqual(argv[idx + 1], "m1", name)

    def test_every_provider_every_mode_flags_in_argv(self) -> None:
        with mock.patch("providers.resolve_cli_prefix", return_value=["agentcli"]):
            for name in providers.list_provider_names():
                if name == "mock":
                    continue
                for mode in providers.available_modes(name):
                    flags = providers.mode_flags(name, mode)
                    spec = providers.build_command(name, "p", ".", mode=mode)
                    # flags must appear as a contiguous block in argv
                    if flags:
                        joined = " ".join(spec.argv)
                        self.assertIn(" ".join(flags), joined, f"{name}:{mode}: {spec.argv}")
                    self.assertIn("p", spec.argv, f"{name}:{mode}")

    def test_prompt_and_resume_flags(self) -> None:
        with mock.patch("providers.resolve_cli_prefix", return_value=["agentcli"]):
            kimi = providers.build_command("kimi", "hi", ".", external_session_id="sid-1")
            self.assertIn("sid-1", kimi.argv)
            self.assertIn("hi", kimi.argv)
            cursor = providers.build_command("cursor", "hi", ".")
            self.assertIn("--output-format", cursor.argv)
            self.assertEqual(cursor.argv[cursor.argv.index("--output-format") + 1], "json")
            goose = providers.build_command("goose", "hi", ".")
            self.assertEqual(goose.argv[1], "run")
            self.assertIn("--text", goose.argv)
            aider = providers.build_command("aider", "fix it", ".", model="gpt-4o")
            self.assertIn("--message", aider.argv)
            self.assertIn("fix it", aider.argv)
            gemini = providers.build_command("gemini", "hi", ".", mode="plan")
            self.assertEqual(gemini.argv[gemini.argv.index("--approval-mode") + 1], "plan")
            copilot = providers.build_command("copilot", "hi", ".", mode="default")
            self.assertIn("--allow-all-tools", copilot.argv)
            copilot_auto = providers.build_command("copilot", "hi", ".", mode="auto")
            self.assertIn("--allow-all", copilot_auto.argv)
            kimi = providers.build_command("kimi", "hi", ".", external_session_id="s1", model="k2")
            self.assertEqual(kimi.argv[kimi.argv.index("--session") + 1], "s1")
            self.assertIn("--output-format", kimi.argv)
            self.assertEqual(kimi.argv[kimi.argv.index("--output-format") + 1], "stream-json")
            mcode = providers.build_command("minimax", "hi", ".", mode="default", model="mm")
            self.assertEqual(mcode.argv[1], "exec")
            self.assertIn("--output-format", mcode.argv)
            pi_cmd = providers.build_command("pi", "hi", ".", model="m", external_session_id="sid")
            self.assertIn("--mode", pi_cmd.argv)
            self.assertEqual(pi_cmd.argv[pi_cmd.argv.index("--mode") + 1], "json")
            omp_cmd = providers.build_command("omp", "hi", ".", model="m", external_session_id="sid")
            self.assertIn("--resume", omp_cmd.argv)
            cline_cmd = providers.build_command("cline", "fix", ".", model="m")
            self.assertEqual(cline_cmd.argv[0], "agentcli")
            self.assertNotIn("-p", cline_cmd.argv)
            self.assertIn("--json", cline_cmd.argv)
            cn_cmd = providers.build_command("continue", "fix", ".")
            self.assertIn("--format", cn_cmd.argv)
            openclaw_cmd = providers.build_command("openclaw", "hi", ".", model="m")
            self.assertEqual(openclaw_cmd.argv[1:3], ["agent", "--local"])
            self.assertIn("--message", openclaw_cmd.argv)
            self.assertEqual(openclaw_cmd.argv[openclaw_cmd.argv.index("--message") + 1], "hi")
            self.assertIn("--json", openclaw_cmd.argv)
            hermes_cmd = providers.build_command("hermes", "hi", ".", model="m")
            self.assertIn("-z", hermes_cmd.argv)
            cb_cmd = providers.build_command("codebuddy", "hi", ".", model="m", mode="plan")
            self.assertEqual(cb_cmd.argv[cb_cmd.argv.index("--permission-mode") + 1], "plan")
            qoder_cmd = providers.build_command("qoder", "hi", ".")
            self.assertEqual(qoder_cmd.argv[qoder_cmd.argv.index("-p") + 1], "hi")
            grok_cmd = providers.build_command("grok", "hi", ".")
            self.assertEqual(grok_cmd.argv[grok_cmd.argv.index("--output-format") + 1], "streaming-json")
            mimo_cmd = providers.build_command("mimo", "hi", ".")
            self.assertEqual(mimo_cmd.argv[1], "run")
            mimo_resume = providers.build_command("mimo", "hi", ".", external_session_id="ses-1")
            self.assertIn("--session", mimo_resume.argv)
            self.assertEqual(mimo_resume.argv[mimo_resume.argv.index("--session") + 1], "ses-1")
            kilo_cmd = providers.build_command("kilo", "hi", ".")
            self.assertEqual(kilo_cmd.argv[1], "run")

    def test_existing_verified_commands_unchanged(self) -> None:
        spec = providers.build_command(provider="claude", prompt="hi", cwd=".", mode="plan")
        self.assertIn("--output-format", spec.argv)
        self.assertEqual(spec.argv[spec.argv.index("--permission-mode") + 1], "plan")
        codex = providers.build_command(provider="codex", prompt="again", cwd=".", mode="plan", external_session_id="abc")
        self.assertLess(codex.argv.index("read-only"), codex.argv.index("resume"))
        opencode = providers.build_command(provider="opencode", prompt="hi", cwd=".", mode="auto")
        self.assertIn("--auto", opencode.argv)
        self.assertEqual(providers.mode_flags("opencode", "plan"), ["--agent", "plan"])
        with self.assertRaises(ValueError):
            providers.mode_flags("opencode", "manual")

    def test_parse_stream_fixtures(self) -> None:
        fixtures = [
            ("claude", json.dumps({"type": "assistant", "session_id": "s1", "message": {"content": [{"type": "text", "text": "hello"}]}}), "assistant", "s1", "hello"),
            ("claude", json.dumps({"type": "result", "session_id": "s1", "result": "done"}), "result", "s1", "done"),
            ("codex", json.dumps({"type": "item.completed", "threadId": "t1", "item": {"text": "codex says hi"}}), "item.completed", "t1", "codex says hi"),
            ("opencode", json.dumps({"type": "text", "part": {"text": "opencode out"}}), "text", None, "opencode out"),
            ("gemini", json.dumps({"response": "gemini answer", "session_id": "g1"}), "json", "g1", "gemini answer"),
            ("cursor", json.dumps({"type": "result", "result": "cursor answer", "session_id": "c1"}), "result", "c1", "cursor answer"),
            ("copilot", json.dumps({"type": "assistant.message", "data": {"content": "copilot answer"}}), "assistant.message", None, "copilot answer"),
            ("kimi", json.dumps({"event": "message", "content": "kimi answer"}), "message", None, "kimi answer"),
        ]
        for provider, line, kind, sid, text in fixtures:
            ev = providers.parse_stream_line(provider, line)
            self.assertEqual(ev["kind"], kind, (provider, ev))
            self.assertEqual(ev["session_id"], sid, (provider, ev))
            self.assertEqual(ev["text"], text, (provider, ev))
        plain = providers.parse_stream_line("kimi", "plain stdout line")
        self.assertEqual(plain["kind"], "text")
        self.assertEqual(plain["text"], "plain stdout line")
        self.assertEqual(plain["category"], "assistant")
        claude_tool = providers.parse_stream_line(
            "claude",
            json.dumps({
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls -la"}}]},
            }),
        )
        self.assertEqual(claude_tool["category"], "tool")
        self.assertEqual(claude_tool["tool"]["name"], "Bash")
        self.assertEqual(claude_tool["tool"]["detail"], "ls -la")
        codex_tool = providers.parse_stream_line(
            "codex",
            json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "pytest", "exit_code": 0}}),
        )
        self.assertEqual(codex_tool["category"], "tool")
        self.assertEqual(codex_tool["tool"]["detail"], "pytest")
        claude_result = providers.parse_stream_line(
            "claude",
            json.dumps({
                "type": "result", "result": "done",
                "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 2},
                "total_cost_usd": 0.0123,
            }),
        )
        self.assertEqual(claude_result["usage"]["total_tokens"], 17)
        self.assertAlmostEqual(claude_result["usage"]["cost_usd"], 0.0123)
        codex_result = providers.parse_stream_line(
            "codex",
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 20, "cached_input_tokens": 4, "output_tokens": 6}}),
        )
        self.assertEqual(codex_result["usage"]["input_tokens"], 16)
        self.assertEqual(codex_result["usage"]["cache_read_tokens"], 4)
        self.assertEqual(codex_result["usage"]["total_tokens"], 26)
        opencode_result = providers.parse_stream_line(
            "opencode",
            json.dumps({"type": "step_finish", "part": {"tokens": {"input": 5, "output": 3, "cache": {"read": 1}}, "cost": 0.002}}),
        )
        self.assertEqual(opencode_result["usage"]["total_tokens"], 9)
        self.assertEqual(opencode_result["usage"]["cache_read_tokens"], 1)
        self.assertAlmostEqual(opencode_result["usage"]["cost_usd"], 0.002)
        # Non-terminal events must not be counted as usage.
        self.assertNotIn("usage", providers.parse_stream_line(
            "claude", json.dumps({"type": "assistant", "usage": {"input_tokens": 5, "output_tokens": 1}}),
        ))
        self.assertEqual(providers.parse_stream_line("x", "   ")["kind"], "empty")

    def test_catalog_and_provider_info(self) -> None:
        catalog = providers.provider_catalog()
        names = {row["name"] for row in catalog}
        self.assertEqual(names, set(providers.list_provider_names()))
        by_name = {row["name"]: row for row in catalog}
        for verified in ("claude", "codex", "opencode", "kimi", "pi", "omp", "hermes",
                         "openclaw", "copilot", "gemini", "qwen", "cline", "continue",
                         "crush", "aider", "openhands"):
            self.assertFalse(by_name[verified]["experimental"], verified)
        for experimental in ("cursor", "agy", "qoder", "codebuddy", "kilo", "grok", "mimo"):
            self.assertTrue(by_name[experimental]["experimental"], experimental)
        self.assertIn("--auto", by_name["kimi"]["mode_flags"]["auto"])
        self.assertIn("--session", by_name["minimax"]["mode_flags"]["default"] or ["--session"])
        # Every provider carries models metadata.
        for row in catalog:
            self.assertIn("models", row, row["name"])
            self.assertIn("tiers", row["models"])
            self.assertIn("known", row["models"])
            self.assertIn("cheap", row["models"]["tiers"])
            self.assertIn("standard", row["models"]["tiers"])
            self.assertIn("frontier", row["models"]["tiers"])
        self.assertEqual(by_name["kimi"]["models"]["tiers"]["cheap"], "kimi-k3.1-pro")
        self.assertIn("kimi-k3.2-flash", by_name["kimi"]["models"]["known"])
        self.assertEqual(by_name["minimax"]["models"]["tiers"]["cheap"], "MiniMax-M3.1-Flash")
        self.assertIn("MiniMax-M3.1-Flash", by_name["minimax"]["models"]["known"])
        self.assertIn("gemini-helium", by_name["gemini"]["models"]["known"])
        self.assertNotIn("gemini-4-argon", by_name["gemini"]["models"]["known"])
        self.assertIn("mimo-auto", by_name["mimo"]["models"]["known"])
        self.assertIn(by_name["claude"]["models"]["backend"], models.BACKENDS)
        self.assertEqual(models.models_for_backend("anthropic")["tiers"]["cheap"], "claude-haiku-5-5")
        self.assertEqual(models.models_for_backend("openai")["tiers"]["cheap"], "gpt-6-luna")
        tmp_home = _make_home({})
        try:
            self.assertEqual(
                models.models_for_provider("claude", env={}, home=tmp_home)["tiers"]["cheap"],
                "claude-haiku-5-5",
            )
        finally:
            _cleanup_home(tmp_home)
        info = providers.provider_info("mock", probe=False)
        self.assertTrue(info["installed"])
        self.assertEqual(info["display_name"], "Mock (tests)")
        unknown = providers.provider_info("does-not-exist", probe=False)
        self.assertFalse(unknown["supported"])

    def test_custom_provider_registration(self) -> None:
        providers.clear_custom_providers()
        try:
            spec = providers.register_custom_provider({
                "name": "myagent",
                "binaries": ["myagent"],
                "modes": {"default": [], "plan": ["--plan"], "auto": "--auto --yes"},
                "prompt_flag": ["-p"],
                "model_flag": ["--model"],
                "resume_flag": ["--resume"],
                "output_args": ["--json"],
                "install_hint": "npm i -g myagent",
            })
            self.assertEqual(spec.name, "myagent")
            self.assertIn("myagent", providers.list_provider_names())
            self.assertTrue(providers.is_supported("myagent"))
            self.assertEqual(providers.mode_flags("myagent", "auto"), ["--auto", "--yes"])
            with mock.patch("providers.resolve_cli_prefix", return_value=["myagent"]):
                cmd = providers.build_command("myagent", "go", ".", model="x", external_session_id="s", mode="plan")
                self.assertEqual(cmd.argv, ["myagent", "--plan", "--model", "x", "--resume", "s", "--json", "-p", "go"])
            with self.assertRaises(ValueError):
                providers.register_custom_provider({"name": "claude"})
            with mock.patch("providers.resolve_cli_prefix", return_value=["myagent"]):
                info = providers.provider_info("myagent", probe=False)
            self.assertTrue(info["installed"])
        finally:
            providers.clear_custom_providers()

    def test_env_cli_override(self) -> None:
        old = os.environ.get("BABYSITTER_CLI_KIMI")
        os.environ["BABYSITTER_CLI_KIMI"] = "/opt/custom/kimi-cli"
        try:
            self.assertEqual(providers.resolve_cli_prefix("kimi"), ["/opt/custom/kimi-cli"])
        finally:
            if old is None:
                os.environ.pop("BABYSITTER_CLI_KIMI", None)
            else:
                os.environ["BABYSITTER_CLI_KIMI"] = old

    def test_discovery_scans_multiple_providers(self) -> None:
        home = Path(tempfile.mkdtemp(prefix="baby-disc-"))
        try:
            cases = [
                (".claude/projects/proj1/ses1.jsonl", {"sessionId": "claude-1", "cwd": str(home), "type": "assistant", "message": {"content": [{"type": "text", "text": "claude hi"}]}}),
                (".codex/sessions/2026/ses2.jsonl", {"session_id": "codex-1", "cwd": str(home), "type": "assistant", "text": "codex hi"}),
                (".kimi/sessions/ses3.jsonl", {"session_id": "kimi-1", "cwd": str(home), "type": "assistant", "text": "kimi hi"}),
                (".hermes/sessions/ses4.jsonl", {"session_id": "hermes-1", "cwd": str(home), "type": "assistant", "text": "hermes hi"}),
            ]
            for rel, payload in cases:
                p = home / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(payload) + "\n", encoding="utf-8")
            with mock.patch.object(providers.Path, "home", return_value=home):
                all_rows = providers.discover_existing_sessions("all", limit=50)
                provs = {row["provider"] for row in all_rows}
                self.assertTrue({"claude", "codex", "kimi", "hermes"}.issubset(provs), provs)
                kimi_rows = providers.discover_existing_sessions("kimi", limit=10)
                self.assertEqual(len(kimi_rows), 1)
                self.assertEqual(kimi_rows[0]["external_session_id"], "kimi-1")
                self.assertIn("kimi hi", kimi_rows[0]["preview"])
            # Unknown provider filter yields nothing.
            self.assertEqual(providers.discover_existing_sessions("nonexistent", limit=5), [])
        finally:
            shutil.rmtree(home, ignore_errors=True)


def _release_json(tag: str, asset_url: str, digest: str | None = None, prerelease: bool = False, draft: bool = False) -> dict:
    assets = []
    if asset_url:
        asset = {"name": f"agent-babysitter-{tag}.zip", "browser_download_url": asset_url, "size": 10}
        if digest:
            asset["digest"] = digest
        assets.append(asset)
    return {
        "tag_name": tag,
        "name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/example/releases/tag/{tag}",
        "body": f"Notes for {tag}",
        "published_at": "2026-12-01T00:00:00Z",
        "zipball_url": asset_url,
        "tarball_url": None,
        "assets": assets,
    }


def _make_zip(files: dict[str, str], prefix: str = "agent-babysitter-new") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, text in files.items():
            zf.writestr(f"{prefix}/{rel}", text)
    return buf.getvalue()


def _make_tar(files: dict[str, str], prefix: str = "agent-babysitter-tar") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name=f"{prefix}/{rel}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class UpdaterTests(unittest.TestCase):
    def test_version_helpers(self) -> None:
        self.assertEqual(updater.parse_version("v2.3.4"), (2, 3, 4))
        self.assertEqual(updater.parse_version("2.3.4-beta.1"), (2, 3, 4))
        self.assertTrue(updater.is_newer("2.0.0", "1.9.9"))
        self.assertFalse(updater.is_newer("1.9.9", "2.0.0"))
        self.assertTrue(updater.is_prerelease("2.0.0-beta.1"))
        self.assertTrue(updater.is_prerelease("2.0.0-rc1"))
        self.assertFalse(updater.is_prerelease("2.0.0"))

    def test_select_release_channels(self) -> None:
        releases = [
            _release_json("v2.0.0", "u1", prerelease=True),
            _release_json("v1.5.0", "u2"),
            _release_json("v1.9.0", "u3", draft=True),
            _release_json("v1.4.0", "u4"),
        ]
        stable = updater.select_release(releases, "stable")
        self.assertEqual(stable["tag_name"], "v1.5.0")
        beta = updater.select_release(releases, "beta")
        self.assertEqual(beta["tag_name"], "v2.0.0")
        self.assertIsNone(updater.select_release([], "stable"))

    def test_semver_comparison_not_lexicographic(self) -> None:
        releases = [_release_json("v2.9.0", "u"), _release_json("v2.10.0", "u2")]
        self.assertEqual(updater.select_release(releases)["tag_name"], "v2.10.0")

    def test_check_for_update_reports_newer(self) -> None:
        root = _make_home({"VERSION": "1.0.0\n"})
        try:
            def fetch(url: str):
                self.assertIn("/repos/acme/babysitter/releases", url)
                return [_release_json("v2.0.0", "https://example/asset.zip")]

            res = updater.check_for_update(root=root, repo="acme/babysitter", fetch_json=fetch)
            self.assertTrue(res["available"])
            self.assertEqual(res["current_version"], "1.0.0")
            self.assertEqual(res["latest_version"], "2.0.0")
            self.assertEqual(res["release"]["version"], "2.0.0")
            self.assertIsNone(res["error"])
        finally:
            _cleanup_home(root)

    def test_check_up_to_date_and_error_graceful(self) -> None:
        root = _make_home({"VERSION": "2.0.0\n"})
        try:
            res = updater.check_for_update(root=root, fetch_json=lambda url: [_release_json("v2.0.0", "u")])
            self.assertFalse(res["available"])
            self.assertEqual(res["latest_version"], "2.0.0")

            def boom(url: str):
                raise OSError("offline")

            err = updater.check_for_update(root=root, fetch_json=boom)
            self.assertFalse(err["available"])
            self.assertIn("offline", err["error"])
        finally:
            _cleanup_home(root)

    def test_apply_update_downloads_over_http_with_default_fetcher(self) -> None:
        new_zip = _make_zip({"VERSION": "2.5.0\n", "server/daemon.py": "# http daemon\n"})
        digest = "sha256:" + hashlib.sha256(new_zip).hexdigest()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Length", str(len(new_zip)))
                self.end_headers()
                self.wfile.write(new_zip)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        root = self._old_root()
        try:
            release = _release_json("v2.5.0", f"http://127.0.0.1:{port}/asset.zip", digest=digest)
            res = updater.apply_update(
                root=root, fetch_json=lambda u: [release], restart_daemon=False,
            )
            self.assertTrue(res["updated"], res)
            self.assertEqual(updater.current_version(root), "2.5.0")
            self.assertIn("http daemon", (root / "server/daemon.py").read_text(encoding="utf-8"))
        finally:
            server.shutdown()
            server.server_close()
            _cleanup_home(root)

    def test_digest_missing_or_unsupported_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            updater._verify_digest(b"data", None)
        with self.assertRaises(ValueError):
            updater._verify_digest(b"data", "md5:deadbeef")
        with self.assertRaises(ValueError):
            updater._verify_digest(b"data", "sha256:" + "0" * 64)
        updater._verify_digest(b"data", "sha256:" + hashlib.sha256(b"data").hexdigest())

    def test_update_preserves_local_dotfiles_and_tar_symlink_rejected(self) -> None:
        root = self._old_root()
        try:
            (root / ".claude").mkdir()
            (root / ".claude/settings.local.json").write_text('{"keep": true}', encoding="utf-8")
            (root / ".env").write_text("SECRET=keep\n", encoding="utf-8")
            new_zip = _make_zip({"VERSION": "2.0.0\n", "server/daemon.py": "# new\n"})
            release = _release_json("v2.0.0", "https://example/asset.zip", digest="sha256:" + hashlib.sha256(new_zip).hexdigest())
            res = updater.apply_update(
                root=root, fetch_json=lambda u: [release], fetch_bytes=lambda u: new_zip, restart_daemon=False,
            )
            self.assertTrue(res["updated"], res)
            self.assertTrue((root / ".claude/settings.local.json").is_file())
            self.assertEqual((root / ".env").read_text(encoding="utf-8"), "SECRET=keep\n")

            # Tar symlink escape is rejected.
            inside = root / "staging-check"
            inside.mkdir()
            outside = root / "outside-target"
            outside.mkdir()
            tbuf = io.BytesIO()
            with tarfile.open(fileobj=tbuf, mode="w:gz") as tar:
                info = tarfile.TarInfo("pkg/link")
                info.type = tarfile.SYMTYPE
                info.linkname = str(outside)
                tar.addfile(info)
                data = b"ESCAPED"
                f = tarfile.TarInfo("pkg/link/pwn.txt")
                f.size = len(data)
                tar.addfile(f, io.BytesIO(data))
            with self.assertRaises(ValueError):
                updater._safe_extract(tbuf.getvalue(), "evil.tar.gz", inside)
            self.assertFalse((outside / "pwn.txt").exists())
        finally:
            _cleanup_home(root)

    def test_target_version_selects_matching_release_and_verifies_archive_version(self) -> None:
        root = self._old_root("1.0.0")
        try:
            z20 = _make_zip({"VERSION": "2.0.0\n", "server/daemon.py": "# v2.0\n"})
            z21 = _make_zip({"VERSION": "2.1.0\n", "server/daemon.py": "# v2.1\n"})
            releases = [
                _release_json("v2.1.0", "https://example/2.1.zip", digest="sha256:" + hashlib.sha256(z21).hexdigest()),
                _release_json("v2.0.0", "https://example/2.0.zip", digest="sha256:" + hashlib.sha256(z20).hexdigest()),
            ]
            def fetch_bytes(url: str) -> bytes:
                return z21 if url.endswith("2.1.zip") else z20
            res = updater.apply_update(
                root=root, target_version="2.0.0", fetch_json=lambda u: releases,
                fetch_bytes=fetch_bytes, restart_daemon=False,
            )
            self.assertTrue(res["updated"], res)
            self.assertEqual(updater.current_version(root), "2.0.0")

            # Archive whose VERSION disagrees with the release is rejected before swap.
            root2 = self._old_root("1.0.0")
            wrong = _make_zip({"VERSION": "9.9.9\n", "server/daemon.py": "# wrong\n"})
            rel = _release_json("v2.0.0", "https://example/wrong.zip", digest="sha256:" + hashlib.sha256(wrong).hexdigest())
            res2 = updater.apply_update(
                root=root2, fetch_json=lambda u: [rel], fetch_bytes=lambda u: wrong, restart_daemon=False,
            )
            self.assertFalse(res2["updated"])
            self.assertIn("VERSION mismatch", res2["error"])
            self.assertEqual(updater.current_version(root2), "1.0.0")
            _cleanup_home(root2)
        finally:
            _cleanup_home(root)

    def test_target_version_does_not_install_prerelease_on_stable(self) -> None:
        root = self._old_root("1.0.0")
        try:
            z = _make_zip({"VERSION": "2.0.0-beta.1\n", "server/daemon.py": "# beta\n"})
            beta = _release_json(
                "v2.0.0-beta.1",
                "https://example/beta.zip",
                digest="sha256:" + hashlib.sha256(z).hexdigest(),
                prerelease=True,
            )
            res = updater.apply_update(
                root=root,
                channel="stable",
                force=True,
                target_version="2.0.0",
                fetch_json=lambda u: [beta],
                fetch_bytes=lambda u: z,
                restart_daemon=False,
            )
            self.assertFalse(res["updated"], res)
            self.assertIn("not found", res["error"])
            self.assertEqual(updater.current_version(root), "1.0.0")
        finally:
            _cleanup_home(root)

    def _old_root(self, version: str = "1.0.0") -> Path:
        root = _make_home({
            "VERSION": version + "\n",
            "server/daemon.py": "# old daemon\n",
            "server/keep_me_not.txt": "old extra\n",
            "README.md": "old readme\n",
            "state/sessions.json": '{"ses_1": {"status": "completed"}}',
            "state/config.json": '{"max_concurrent": 4}',
            ".git/HEAD": "ref: refs/heads/main\n",
        })
        return root

    def test_apply_update_zip_atomic_preserves_state(self) -> None:
        root = self._old_root()
        try:
            new_zip = _make_zip({
                "VERSION": "2.0.0\n",
                "server/daemon.py": "# new daemon\n",
                "README.md": "new readme\n",
            })
            digest = "sha256:" + hashlib.sha256(new_zip).hexdigest()
            release = _release_json("v2.0.0", "https://example/asset.zip", digest=digest)
            res = updater.apply_update(
                root=root,
                repo="acme/babysitter",
                fetch_json=lambda url: [release],
                fetch_bytes=lambda url: new_zip,
                restart_daemon=False,
            )
            self.assertTrue(res["updated"], res)
            self.assertEqual(res["previous_version"], "1.0.0")
            self.assertEqual(res["current_version"], "2.0.0")
            self.assertEqual(updater.current_version(root), "2.0.0")
            self.assertIn("new daemon", (root / "server/daemon.py").read_text(encoding="utf-8"))
            self.assertIn("new readme", (root / "README.md").read_text(encoding="utf-8"))
            self.assertFalse((root / "server/keep_me_not.txt").exists())
            # Preserved runtime state and git metadata.
            self.assertIn("ses_1", (root / "state/sessions.json").read_text(encoding="utf-8"))
            self.assertIn("max_concurrent", (root / "state/config.json").read_text(encoding="utf-8"))
            self.assertTrue((root / ".git/HEAD").is_file())
        finally:
            _cleanup_home(root)

    def test_apply_update_overlay_fallback_when_directory_locked(self) -> None:
        root = self._old_root()
        try:
            new_zip = _make_zip({
                "VERSION": "2.0.0\n",
                "server/daemon.py": "# overlay daemon\n",
                "sidecars/board/main.mjs": "// new board\n",
            })
            release = _release_json("v2.0.0", "https://example/asset.zip", digest="sha256:" + hashlib.sha256(new_zip).hexdigest())
            with mock.patch("updater._swap_tree_atomic", side_effect=PermissionError("locked dir")):
                res = updater.apply_update(
                    root=root, fetch_json=lambda u: [release], fetch_bytes=lambda u: new_zip,
                    restart_daemon=False,
                )
            self.assertTrue(res["updated"], res)
            self.assertEqual(updater.current_version(root), "2.0.0")
            self.assertIn("overlay daemon", (root / "server/daemon.py").read_text(encoding="utf-8"))
            self.assertIn("new board", (root / "sidecars/board/main.mjs").read_text(encoding="utf-8"))
            self.assertFalse((root / "server/keep_me_not.txt").exists())
            self.assertIn("ses_1", (root / "state/sessions.json").read_text(encoding="utf-8"))
            self.assertTrue((root / ".git/HEAD").is_file())
        finally:
            _cleanup_home(root)

    def test_apply_update_tarball(self) -> None:
        root = self._old_root()
        try:
            tar_bytes = _make_tar({"VERSION": "2.1.0\n", "server/daemon.py": "# tar daemon\n"})
            release = _release_json("v2.1.0", None)
            release["zipball_url"] = None
            release["tarball_url"] = "https://example/asset.tar.gz"
            tar_digest = "sha256:" + hashlib.sha256(tar_bytes).hexdigest()
            release["assets"] = [{"name": "agent-babysitter-2.1.0.tar.gz", "browser_download_url": "https://example/asset.tar.gz", "digest": tar_digest}]
            res = updater.apply_update(
                root=root, fetch_json=lambda u: [release], fetch_bytes=lambda u: tar_bytes, restart_daemon=False,
            )
            self.assertTrue(res["updated"], res)
            self.assertEqual(updater.current_version(root), "2.1.0")
            self.assertIn("tar daemon", (root / "server/daemon.py").read_text(encoding="utf-8"))
        finally:
            _cleanup_home(root)

    def test_checksum_mismatch_leaves_install_intact(self) -> None:
        root = self._old_root()
        try:
            new_zip = _make_zip({"VERSION": "2.0.0\n", "server/daemon.py": "# new\n"})
            release = _release_json("v2.0.0", "https://example/asset.zip", digest="sha256:" + "0" * 64)
            res = updater.apply_update(
                root=root, fetch_json=lambda u: [release], fetch_bytes=lambda u: new_zip, restart_daemon=False,
            )
            self.assertFalse(res["updated"])
            self.assertIn("Checksum mismatch", res["error"])
            self.assertEqual(updater.current_version(root), "1.0.0")
            self.assertIn("old daemon", (root / "server/daemon.py").read_text(encoding="utf-8"))
            self.assertTrue((root / "server/keep_me_not.txt").exists())
        finally:
            _cleanup_home(root)

    def test_invalid_archive_and_zip_slip_rejected(self) -> None:
        root = self._old_root()
        try:
            bad = _make_zip({"VERSION": "2.0.0\n"})  # missing server/daemon.py
            release = _release_json("v2.0.0", "https://example/asset.zip", digest="sha256:" + hashlib.sha256(bad).hexdigest())
            res = updater.apply_update(
                root=root, fetch_json=lambda u: [release], fetch_bytes=lambda u: bad, restart_daemon=False,
            )
            self.assertFalse(res["updated"])
            self.assertIn("refusing to install", res["error"])
            self.assertEqual(updater.current_version(root), "1.0.0")

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("../../evil.txt", "boom")
                zf.writestr("VERSION", "2.0.0\n")
                zf.writestr("server/daemon.py", "# x\n")
            slip_release = _release_json("v2.0.0", "https://example/asset.zip", digest="sha256:" + hashlib.sha256(buf.getvalue()).hexdigest())
            slip = updater.apply_update(
                root=root, fetch_json=lambda u: [slip_release], fetch_bytes=lambda u: buf.getvalue(), restart_daemon=False,
            )
            self.assertFalse(slip["updated"])
            self.assertIn("Unsafe path", slip["error"])
            self.assertEqual(updater.current_version(root), "1.0.0")
            self.assertFalse((root.parent / "evil.txt").exists())
        finally:
            _cleanup_home(root)

    def test_no_downgrade_unless_forced(self) -> None:
        root = self._old_root("3.0.0")
        try:
            new_zip = _make_zip({"VERSION": "2.0.0\n", "server/daemon.py": "# old-ish\n"})
            release = _release_json("v2.0.0", "https://example/asset.zip", digest="sha256:" + hashlib.sha256(new_zip).hexdigest())
            res = updater.apply_update(
                root=root, fetch_json=lambda u: [release], fetch_bytes=lambda u: new_zip, restart_daemon=False,
            )
            self.assertFalse(res["updated"])
            self.assertEqual(updater.current_version(root), "3.0.0")

            forced = updater.apply_update(
                root=root, target_version="2.0.0", force=True,
                fetch_json=lambda u: [release], fetch_bytes=lambda u: new_zip, restart_daemon=False,
            )
            self.assertTrue(forced["updated"], forced)
            self.assertEqual(updater.current_version(root), "2.0.0")
        finally:
            _cleanup_home(root)

    def test_force_reinstall_same_version(self) -> None:
        root = self._old_root("2.0.0")
        try:
            new_zip = _make_zip({"VERSION": "2.0.0\n", "server/daemon.py": "# reinstalled\n"})
            release = _release_json("v2.0.0", "https://example/asset.zip", digest="sha256:" + hashlib.sha256(new_zip).hexdigest())
            res = updater.apply_update(
                root=root, fetch_json=lambda u: [release], fetch_bytes=lambda u: new_zip,
                force=True, restart_daemon=False,
            )
            self.assertTrue(res["updated"], res)
            self.assertIn("reinstalled", (root / "server/daemon.py").read_text(encoding="utf-8"))
        finally:
            _cleanup_home(root)

    def test_status_reads_cache_and_stop_daemon_absent(self) -> None:
        root = _make_home({"VERSION": "2.0.0\n", "state/update_status.json": json.dumps({
            "current_version": "2.0.0", "latest_version": "2.2.0", "available": True,
        })})
        try:
            st = updater.status(root=root)
            self.assertEqual(st["current_version"], "2.0.0")
            self.assertIn("update available", st["summary"])
            self.assertFalse(updater.stop_daemon(root / "state"))
        finally:
            _cleanup_home(root)


class ManagerV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.work = self.state / "work"
        self.work.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def _wait_status(self, m: SessionManager, sid: str, wanted: tuple[str, ...], timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sess = m.sessions.get(sid, {})
            if sess.get("status") in wanted:
                return sess
            await asyncio.sleep(0.02)
        raise AssertionError(f"session {sid} never reached {wanted}: {m.sessions.get(sid)}")

    def test_usage_ledger_and_token_cost_caps(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            spawned = await m.spawn([{"provider": "mock", "prompt": "one", "cwd": str(self.work)}])
            sid = spawned["sessions"][0]["id"]
            await self._wait_status(m, sid, ("completed",))
            session = m.sessions[sid]
            m._record_usage(session, {
                "input_tokens": 60, "output_tokens": 40,
                "cache_read_tokens": 5, "cost_usd": 0.25,
            })
            self.assertEqual(session["usage"]["total_tokens"], 105)
            self.assertAlmostEqual(session["usage"]["cost_usd"], 0.25)
            status = m.status(session_id=sid)
            self.assertEqual(status["session"]["usage"]["total_tokens"], 105)
            self.assertIn("tokens=105", status["summary"])
            self.assertIn("cost=$0.2500", status["summary"])

            with self.assertRaises(ValueError):
                await m.update_config(session_token_cap=-1)
            with self.assertRaises(ValueError):
                await m.update_config(daily_cost_cap=-0.1)

            await m.update_config(session_token_cap=100, session_cost_cap=0.2)
            with self.assertRaises(RuntimeError) as token_err:
                await m.send("again", session_id=sid, trusted=True)
            self.assertIn("session_token_cap", str(token_err.exception))
            await m.update_config(session_token_cap=300, session_cost_cap=0.2)
            with self.assertRaises(RuntimeError) as cost_err:
                await m.send("again", session_id=sid, trusted=True)
            self.assertIn("session_cost_cap", str(cost_err.exception))

            await m.update_config(session_token_cap=1000, session_cost_cap=1.0, daily_token_cap=105)
            with self.assertRaises(RuntimeError) as daily_token_err:
                await m.spawn([{"provider": "mock", "prompt": "two", "cwd": str(self.work)}])
            self.assertIn("Daily token cap", str(daily_token_err.exception))
            await m.update_config(daily_token_cap=1000, daily_cost_cap=0.25)
            with self.assertRaises(RuntimeError) as daily_cost_err:
                await m.spawn([{"provider": "mock", "prompt": "two", "cwd": str(self.work)}])
            self.assertIn("Daily cost cap", str(daily_cost_err.exception))

            await m.update_config(daily_token_cap=1000, daily_cost_cap=1.0)
            resumed = await m.send("next", session_id=sid, trusted=True)
            self.assertTrue(resumed["summary"].startswith("Session"))
            await self._wait_status(m, sid, ("completed",))
            doc = json.loads((self.state / "sessions.json").read_text(encoding="utf-8"))
            self.assertEqual(doc[sid]["usage"]["input_tokens"], 60)
            self.assertEqual(len(doc[sid]["usage"]["by_day"]), 1)
            await m.shutdown()

        asyncio.run(main())

    def test_spawn_is_non_blocking_with_bounded_pool(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(max_concurrent=2)
            t0 = time.monotonic()
            res = await m.spawn([
                {"provider": "mock", "prompt": f"job-{i}", "cwd": str(self.work)} for i in range(6)
            ])
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.8, f"spawn blocked for {elapsed:.2f}s")
            self.assertTrue(res["non_blocking"])
            self.assertIn("Non-blocking", res["summary"])
            self.assertEqual(len(res["sessions"]), 6)
            self.assertTrue(all(s["status"] in ("queued", "running") for s in res["sessions"]))
            for s in res["sessions"]:
                await self._wait_status(m, s["id"], ("completed",))
            await m.shutdown()

        asyncio.run(main())

    def test_inbox_lists_then_ack_clears(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            spawned = await m.spawn([{"provider": "mock", "prompt": "hello", "cwd": str(self.work)}])
            sid = spawned["sessions"][0]["id"]
            await self._wait_status(m, sid, ("completed",))

            inbox = m.inbox()
            self.assertEqual(inbox["count"], 1)
            self.assertEqual(inbox["events"][0]["id"], sid)
            self.assertEqual(inbox["events"][0]["status"], "completed")
            self.assertIn("summary_line", inbox["events"][0])

            acked = m.inbox(ack=True)
            self.assertTrue(acked["acknowledged"])
            self.assertEqual(m.inbox()["count"], 0)
            # Persisted ack.
            m2 = SessionManager(state_dir=self.state)
            self.assertEqual(m2.inbox()["count"], 0)
            await m.shutdown()

        asyncio.run(main())

    def test_inbox_includes_failed_and_approval_needed(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            bad = await m.spawn([{"provider": "mock", "prompt": "x", "cwd": str(self.state / "missing-dir")}])
            bad_id = bad["sessions"][0]["id"]
            await self._wait_status(m, bad_id, ("failed",))
            risky = await m.spawn([{"provider": "mock", "prompt": "run rm -rf build", "cwd": str(self.work)}])
            risky_row = risky["sessions"][0]
            self.assertEqual(risky_row["status"], "waiting_approval")

            inbox = m.inbox()
            statuses = {e["id"]: e["status"] for e in inbox["events"]}
            self.assertEqual(statuses.get(bad_id), "failed")
            self.assertEqual(statuses.get(risky_row["id"]), "waiting_approval")
            event = next(e for e in inbox["events"] if e["id"] == risky_row["id"])
            self.assertEqual(event["pending_approval_id"], risky_row["pending_approval_id"])
            await m.shutdown()

        asyncio.run(main())

    def test_tier_routing_rules_in_manager(self) -> None:
        async def main() -> None:
            old = dict(os.environ)
            try:
                os.environ["ANTHROPIC_BASE_URL"] = "https://api.deepseek.com/anthropic"
                os.environ.pop("ANTHROPIC_MODEL", None)
                m = SessionManager(state_dir=self.state)
                decision = m._resolve_model_for("claude", tier="cheap")
                self.assertEqual(decision["model"], "deepseek-flash")
                self.assertEqual(decision["backend"], "deepseek")
                explicit = m._resolve_model_for("claude", explicit_model="custom-x", tier="cheap")
                self.assertEqual(explicit["model"], "custom-x")

                # frontier should refuse worker delegation by default, before any session is created
                before = len(m.sessions)
                with self.assertRaises(ValueError) as ctx:
                    await m.spawn([{"provider": "claude", "prompt": "hard task", "cwd": str(self.work), "tier": "frontier"}])
                self.assertIn("frontier", str(ctx.exception).lower())
                self.assertEqual(len(m.sessions), before)

                await m.update_config(model_policy={"frontier_delegate": True})
                decision = m._resolve_model_for("claude", tier="frontier")
                # Claude is redirected to DeepSeek here, so frontier uses DeepSeek's
                # frontier model — not MiniMax's m4.
                self.assertEqual(decision["model"], "deepseek-v4-pro")
                self.assertEqual(decision["owner"], "worker")
                await m.shutdown()
            finally:
                os.environ.clear()
                os.environ.update(old)

        asyncio.run(main())

    def test_invalid_provider_lists_all_agents(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            with self.assertRaises(ValueError) as ctx:
                await m.spawn([{"provider": "nope", "prompt": "x", "cwd": str(self.work)}])
            text = str(ctx.exception)
            for name in ("claude", "kimi", "cursor", "copilot", "hermes", "openclaw"):
                self.assertIn(name, text)
            await m.shutdown()

        asyncio.run(main())

    def test_webhook_notification_fires(self) -> None:
        received: list[dict] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                try:
                    received.append(json.loads(body.decode("utf-8")))
                except Exception:
                    pass
                self.send_response(200)
                self.end_headers()

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(notify_webhook_url=f"http://127.0.0.1:{port}/hook")
            spawned = await m.spawn([{
                "provider": "mock", "prompt": "notify me", "cwd": str(self.work), "model": "mock-x",
            }])
            sid = spawned["sessions"][0]["id"]
            await self._wait_status(m, sid, ("completed",))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not received:
                await asyncio.sleep(0.05)
            self.assertTrue(received, "webhook was never called")
            payload = received[0]
            self.assertEqual(payload["id"], sid)
            self.assertEqual(payload["status"], "completed")
            self.assertEqual(payload["model"], "mock-x")
            self.assertIn("mock[mock-x]", payload["last_message"])
            await m.shutdown()

        try:
            asyncio.run(main())
        finally:
            server.shutdown()
            server.server_close()

    def test_max_turns_guardrail(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(max_turns=1)
            spawned = await m.spawn([{"provider": "mock", "prompt": "turn1", "cwd": str(self.work)}])
            sid = spawned["sessions"][0]["id"]
            await self._wait_status(m, sid, ("completed",))
            with self.assertRaises(RuntimeError) as ctx:
                await m.send(prompt="turn2", session_id=sid)
            self.assertIn("max_turns=1", str(ctx.exception))
            await m.update_config(max_turns=2)
            sent = await m.send(prompt="turn2", session_id=sid)
            self.assertEqual(sent["session"]["id"], sid)
            await self._wait_status(m, sid, ("completed",))
            self.assertEqual(m.sessions[sid]["turns"], 2)
            with self.assertRaises(ValueError):
                await m.update_config(max_turns=-1)
            await m.shutdown()

        asyncio.run(main())

    def test_stress_120_task_bounded_pool(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(max_concurrent=8)
            t0 = time.monotonic()
            res = await m.spawn([
                {"provider": "mock", "prompt": f"bulk-{i}", "cwd": str(self.work), "model": "mock-fast"}
                for i in range(120)
            ])
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.5, f"spawn of 120 blocked for {elapsed:.2f}s")
            self.assertEqual(res["spawned"], 120)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                counts = m.status(limit=200)["counts"]
                if counts.get("completed", 0) == 120:
                    break
                await asyncio.sleep(0.03)
            counts = m.status(limit=200)["counts"]
            self.assertEqual(counts.get("completed"), 120, counts)
            inbox = m.inbox(limit=200)
            self.assertEqual(inbox["count"], 120)
            await m.shutdown()

        asyncio.run(main())

    def test_stop_all_cancels_running_and_queued(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(max_concurrent=1)
            res = await m.spawn([
                {"provider": "mock", "prompt": f"job-{i}", "cwd": str(self.work)} for i in range(5)
            ])
            await asyncio.sleep(0.01)
            stopped = await m.stop(stop_all=True)
            self.assertEqual(len(stopped["stopped"]), 5)
            await asyncio.sleep(0.15)
            statuses = {s["status"] for s in m.status(limit=10)["sessions"]}
            self.assertEqual(statuses, {"stopped"})
            await m.shutdown()

        asyncio.run(main())

    def test_director_ownership_scope_and_defaults(self) -> None:
        work2 = self.state / "work2"
        work2.mkdir()
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(director_defaults={
                "claude": {"tier": "standard", "cwd": str(work2)},
            })
            c = await m.spawn([{"provider": "mock", "prompt": "c1"}], director="claude")
            d = await m.spawn([{"provider": "mock", "prompt": "d1", "cwd": str(self.work)}], director="codex")
            cid = c["sessions"][0]["id"]
            did = d["sessions"][0]["id"]
            self.assertEqual(c["sessions"][0]["director"], "claude")
            self.assertEqual(d["sessions"][0]["director"], "codex")
            # Director defaults applied when the task did not specify them.
            self.assertEqual(c["sessions"][0]["cwd"], str(work2))
            self.assertEqual(c["sessions"][0]["tier"], "standard")
            self.assertEqual(d["sessions"][0]["tier"], "cheap")
            for sid in (cid, did):
                await self._wait_status(m, sid, ("completed",))

            mine_c = m.status(director="claude")
            self.assertEqual({s["id"] for s in mine_c["sessions"]}, {cid})
            self.assertEqual(mine_c["total"], 1)
            mine_d = m.status(director="codex")
            self.assertEqual({s["id"] for s in mine_d["sessions"]}, {did})
            every = m.status(director="claude", scope="all")
            self.assertEqual({s["id"] for s in every["sessions"]}, {cid, did})
            # Cross-director operations are denied unless scope='all'.
            with self.assertRaises(KeyError):
                m.status(session_id=did, director="claude")
            self.assertEqual(m.status(session_id=did, director="claude", scope="all")["session"]["id"], did)
            with self.assertRaises(KeyError):
                m.logs(session_id=did, director="claude")
            with self.assertRaises(KeyError):
                await m.send(prompt="x", session_id=did, director="claude")

            # Inbox scoping: ack by claude only clears claude's event.
            in_c = m.inbox(director="claude")
            self.assertEqual([e["id"] for e in in_c["events"]], [cid])
            m.inbox(ack=True, director="claude")
            self.assertEqual(m.inbox(director="claude")["count"], 0)
            self.assertEqual(m.inbox(director="codex")["count"], 1)
            self.assertEqual(m.inbox(director="claude", scope="all")["count"], 1)
            await m.shutdown()

        asyncio.run(main())

    def test_director_scoped_approvals_and_stop(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            c = await m.spawn([{"provider": "mock", "prompt": "run rm -rf build", "cwd": str(self.work)}], director="claude")
            d = await m.spawn([{"provider": "mock", "prompt": "run rm -rf build", "cwd": str(self.work)}], director="codex")
            cid, did = c["sessions"][0]["id"], d["sessions"][0]["id"]
            c_apr = c["sessions"][0]["pending_approval_id"]
            d_apr = d["sessions"][0]["pending_approval_id"]
            self.assertEqual([a["approval_id"] for a in m.list_approvals(director="claude")["approvals"]], [c_apr])
            self.assertEqual([a["approval_id"] for a in m.list_approvals(director="codex")["approvals"]], [d_apr])
            self.assertEqual(len(m.list_approvals(director="claude", scope="all")["approvals"]), 2)
            with self.assertRaises(KeyError):
                await m.decide_approval(d_apr, "deny", director="claude")
            # stop all is scoped: only claude's session stops.
            stopped = await m.stop(stop_all=True, director="claude")
            self.assertEqual(stopped["stopped"], [cid])
            self.assertEqual(m.sessions[did]["status"], "waiting_approval")
            # scope='all' can stop the other director's session.
            await m.stop(session_id=did, director="claude", scope="all")
            self.assertEqual(m.sessions[did]["status"], "stopped")
            await m.shutdown()

        asyncio.run(main())

    def test_director_slot_limit_enforced(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(director_defaults={"claude": {"max_concurrent": 1}})
            orig = m._execute_mock_turn
            async def slow(session_id, prompt, token=None):
                await asyncio.sleep(0.12)
                await orig(session_id, prompt, token)
            m._execute_mock_turn = slow  # type: ignore[method-assign]
            c = await m.spawn([
                {"provider": "mock", "prompt": f"c{i}", "cwd": str(self.work)} for i in range(3)
            ], director="claude")
            d = await m.spawn([
                {"provider": "mock", "prompt": f"d{i}", "cwd": str(self.work)} for i in range(2)
            ], director="codex")
            await asyncio.sleep(0.05)
            self.assertLessEqual(m._active_by_director.get("claude", 0), 1)
            self.assertGreaterEqual(m._active_by_director.get("codex", 0), 1)
            deadline = time.monotonic() + 5
            sids = [x["id"] for x in c["sessions"] + d["sessions"]]
            while time.monotonic() < deadline:
                if all(m.sessions[sid]["status"] == "completed" for sid in sids):
                    break
                await asyncio.sleep(0.03)
            self.assertTrue(all(m.sessions[sid]["status"] == "completed" for sid in sids))
            self.assertEqual(m._active_by_director, {})
            await m.shutdown()

        asyncio.run(main())

    def test_config_custom_provider_and_policy_persist(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await m.update_config(
                model_policy={"frontier_delegate": True, "minimax_model": "mm-flash"},
                update_repo="acme/babysitter", update_channel="beta", update_auto_check=True,
                custom_providers=[{
                    "name": "mycli", "command": "mycli", "modes": {"default": [], "auto": ["--yes"]},
                }],
                default_modes={"claude": "plan"},
            )
            self.assertEqual(res["model_policy"]["minimax_model"], "mm-flash")
            self.assertTrue(providers.is_supported("mycli"))
            catalog = json.loads((self.state / "providers.json").read_text(encoding="utf-8"))
            self.assertIn("mycli", {p["name"] for p in catalog["providers"]})
            saved = json.loads((self.state / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["default_modes"]["claude"], "plan")
            self.assertEqual(saved["update_repo"], "acme/babysitter")
            self.assertEqual(saved["update_channel"], "beta")
            self.assertTrue(saved["update_auto_check"])
            await m.shutdown()
            # Reload new manager: custom provider + policy loaded from config.
            providers.clear_custom_providers()
            m2 = SessionManager(state_dir=self.state)
            self.assertTrue(providers.is_supported("mycli"))
            self.assertEqual(m2._default_mode("claude"), "plan")
            await m2.shutdown()

        asyncio.run(main())


class McpV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.work = self.state / "work"
        self.work.mkdir()
        self.client = McpStdioClient(self.state)
        self.client.request(
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        )

    def tearDown(self) -> None:
        self.client.close()
        _stop_daemon(self.state)
        self.tmp.cleanup()

    def _spawn_mock(self, **extra) -> dict:
        spec = {"provider": "mock", "prompt": "hello", "cwd": str(self.work)}
        spec.update(extra)
        return self.client.call_tool("babysitter_spawn", spec)["sessions"][0]

    def test_new_tools_and_schemas_exposed(self) -> None:
        tools = {t["name"]: t for t in self.client.request("tools/list")["result"]["tools"]}
        for name in ("babysitter_inbox", "babysitter_providers", "babysitter_model", "babysitter_update"):
            self.assertIn(name, tools)
        spawn = tools["babysitter_spawn"]
        self.assertIn("tier", spawn["inputSchema"]["properties"])
        provider_desc = spawn["inputSchema"]["properties"]["provider"]["description"]
        for name in ("kimi", "cursor", "chatgpt", "agy", "custom provider"):
            self.assertIn(name, provider_desc)
        self.assertNotIn("enum", spawn["inputSchema"]["properties"]["provider"])
        # Schemas are trimmed to keep the per-session tool-definition tax small.
        self.assertLess(len(provider_desc), 300)
        self.assertLess(len(json.dumps(tools, ensure_ascii=False)), 16000)
        # Tool responses are compact JSON with the summary first.
        raw = self.client.request("tools/call", {"name": "babysitter_status", "arguments": {}})
        text = raw["result"]["content"][0]["text"]
        self.assertTrue(text.startswith('{"summary":'), text[:60])
        self.assertNotIn("\n", text)
        # BABYSITTER_TOOLSET=core exposes only the delegate/check loop and
        # keeps the director's schema tax small.
        import babysitter_mcp as mcp_module
        self.assertEqual(len(mcp_module.active_tools()), 17)
        with mock.patch.dict(os.environ, {"BABYSITTER_TOOLSET": "core"}):
            core_tools = mcp_module.active_tools()
        self.assertEqual({t["name"] for t in core_tools}, set(mcp_module.CORE_TOOL_NAMES))
        self.assertEqual(len(core_tools), 8)
        self.assertLess(len(json.dumps(core_tools, ensure_ascii=False)), 7000)
        self.assertIn("tier", tools["babysitter_send"]["inputSchema"]["properties"])
        self.assertIn("model_policy", tools["babysitter_config"]["inputSchema"]["properties"])
        self.assertIn("director_defaults", tools["babysitter_config"]["inputSchema"]["properties"])
        self.assertIn("scope", tools["babysitter_status"]["inputSchema"]["properties"])
        self.assertIn("scope", tools["babysitter_inbox"]["inputSchema"]["properties"])
        self.assertIn("Fire-and-forget", spawn["description"])
        self.assertIn("Do NOT call", tools["babysitter_wait"]["description"])

    def test_core_skill_only_names_core_tools(self) -> None:
        import babysitter_mcp as mcp_module
        text = (PLUGIN_DIR / "skills" / "babysitter" / "SKILL.md").read_text(encoding="utf-8")
        core_part, extras = text.split("## Full-toolset extras", 1)
        mentioned = set(re.findall(r"babysitter_[a-z_]+", core_part))
        core_names = set(mcp_module.CORE_TOOL_NAMES)
        self.assertTrue(mentioned.issubset(core_names), mentioned - core_names)
        self.assertEqual(core_names - mentioned, set())
        self.assertIn("babysitter_providers", extras)
        self.assertIn("babysitter_swarm", extras)

    def test_providers_tool_lists_all(self) -> None:
        res = self.client.call_tool("babysitter_providers", {"probe": False})
        names = {p["provider"] for p in res["providers"]}
        self.assertGreaterEqual(len(names), 25)
        for expected in ("claude", "codex", "opencode", "kimi", "minimax", "pi", "omp", "hermes", "openclaw", "copilot", "cursor", "agy", "gemini", "qwen", "qoder", "codebuddy", "kilo", "grok", "mimo"):
            self.assertIn(expected, names)
        self.assertNotIn("chatgpt", names)
        self.assertIn("supported", res["summary"])
        row = next(p for p in res["providers"] if p["provider"] == "minimax")
        self.assertEqual(row["models"]["tiers"]["cheap"], "MiniMax-M3.1-Flash")
        # The all-providers list is slim; full metadata needs provider=.
        self.assertNotIn("known", row["models"])
        self.assertNotIn("mode_flags", row)
        self.assertNotIn("install_hint", row)
        detail = self.client.call_tool("babysitter_providers", {"provider": "minimax", "probe": False})
        self.assertIn("MiniMax-M3.1-Flash", detail["provider"]["models"]["known"])
        one = self.client.call_tool("babysitter_providers", {"provider": "cursor", "probe": False})
        self.assertEqual(one["provider"]["provider"], "cursor")
        self.assertIn("Cursor", one["provider"]["display_name"])
        self.assertIn("plan", one["provider"]["modes"])
        self.assertIn("auto", one["provider"]["modes"])

    def test_model_tool_actions(self) -> None:
        policy = self.client.call_tool("babysitter_model", {"action": "policy"})
        self.assertEqual(policy["policy"]["deepseek_model"], "deepseek-flash")
        self.assertEqual(policy["policy"]["minimax_model"], "MiniMax-M3.1-Flash")
        detected = self.client.call_tool("babysitter_model", {"action": "detect", "provider": "claude"})
        self.assertIn("backend", detected["detected"])
        resolved = self.client.call_tool("babysitter_model", {"action": "resolve", "provider": "minimax", "tier": "cheap"})
        self.assertEqual(resolved["decision"]["model"], "MiniMax-M3.1-Flash")
        frontier = self.client.call_tool("babysitter_model", {"action": "resolve", "provider": "claude", "tier": "frontier"})
        self.assertEqual(frontier["decision"]["owner"], "director")
        explicit = self.client.call_tool("babysitter_model", {"action": "resolve", "provider": "claude", "model": "x-model"})
        self.assertEqual(explicit["decision"]["model"], "x-model")
        err = self.client.call_tool_error("babysitter_model", {"action": "bogus"})
        self.assertIn("action must be", err)

    def test_spawn_inbox_ack_cycle_via_mcp(self) -> None:
        res = self.client.call_tool("babysitter_spawn", {"provider": "mock", "prompt": "bg", "cwd": str(self.work)})
        self.assertTrue(res["non_blocking"])
        sid = res["sessions"][0]["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            st = self.client.call_tool("babysitter_status", {"session_id": sid})["session"]
            if st["status"] == "completed":
                break
            time.sleep(0.03)
        self.assertEqual(st["status"], "completed")
        inbox = self.client.call_tool("babysitter_inbox")
        self.assertEqual(inbox["count"], 1)
        self.assertEqual(inbox["events"][0]["id"], sid)
        acked = self.client.call_tool("babysitter_inbox", {"ack": True})
        self.assertTrue(acked["acknowledged"])
        self.assertEqual(self.client.call_tool("babysitter_inbox")["count"], 0)

    def test_update_status_via_mcp(self) -> None:
        res = self.client.call_tool("babysitter_update", {"action": "status"})
        self.assertIn("agent-babysitter", res["summary"])
        self.assertEqual(res["status"]["current_version"], updater.current_version())

    def test_user_path_update_status_and_config_validation(self) -> None:
        self.client.call_tool("babysitter_status")  # starts the daemon
        status, body = _daemon_post(self.state, "/user/update", {"action": "status"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIn("agent-babysitter", body["data"]["summary"])
        # Security-sensitive config is refused on the model path.
        err = self.client.call_tool_error("babysitter_config", {"update_channel": "beta", "update_repo": "x/y"})
        self.assertIn("requires user confirmation", err)
        # Invalid value still rejected on the user path.
        status, body = _daemon_post(self.state, "/user/config", {"update_channel": "nightly"})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertIn("stable", body["error"])
        status, body = _daemon_post(self.state, "/user/config", {"update_channel": "beta", "update_repo": "x/y"})
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["update_channel"], "beta")
        self.assertEqual(body["data"]["update_repo"], "x/y")

    def test_config_policy_roundtrip_via_mcp(self) -> None:
        cfg = self.client.call_tool("babysitter_config", {"model_policy": {"default_tier": "standard"}})
        self.assertEqual(cfg["model_policy"]["default_tier"], "standard")
        policy = self.client.call_tool("babysitter_model", {"action": "policy"})
        self.assertEqual(policy["policy"]["default_tier"], "standard")


class TwoDirectorMcpTests(unittest.TestCase):
    """Claude Code and Codex as independent co-directors on one shared daemon."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.work = self.state / "work"
        self.work.mkdir()
        self.claude = McpStdioClient(self.state, director="claude")
        self.codex = McpStdioClient(self.state, director="codex")
        for client in (self.claude, self.codex):
            client.request(
                "initialize",
                {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            )

    def tearDown(self) -> None:
        for client in (getattr(self, "claude", None), getattr(self, "codex", None)):
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
        _stop_daemon(self.state)
        self.tmp.cleanup()

    def _spawn(self, client: McpStdioClient, prompt: str) -> dict:
        res = client.call_tool("babysitter_spawn", {
            "provider": "mock", "prompt": prompt, "cwd": str(self.work), "model": "mock-fast",
        })
        return res["sessions"][0]

    def _wait_done(self, client: McpStdioClient, sid: str) -> None:
        deadline = time.time() + 5
        while time.time() < deadline:
            st = client.call_tool("babysitter_status", {"session_id": sid})["session"]
            if st["status"] == "completed":
                return
            time.sleep(0.03)
        raise AssertionError(f"{sid} did not complete")

    def test_two_directors_isolated_with_scope_all(self) -> None:
        c = self._spawn(self.claude, "claude work")
        self.assertEqual(c["director"], "claude")
        d = self._spawn(self.codex, "codex work")
        self.assertEqual(d["director"], "codex")
        self._wait_done(self.claude, c["id"])
        self._wait_done(self.codex, d["id"])

        c_status = self.claude.call_tool("babysitter_status")
        self.assertEqual([s["id"] for s in c_status["sessions"]], [c["id"]])
        self.assertEqual(c_status["total"], 1)
        d_status = self.codex.call_tool("babysitter_status")
        self.assertEqual([s["id"] for s in d_status["sessions"]], [d["id"]])
        every = self.claude.call_tool("babysitter_status", {"scope": "all"})
        self.assertEqual({s["id"] for s in every["sessions"]}, {c["id"], d["id"]})

        # Cross-director access denied by default, allowed with scope='all'.
        err = self.claude.call_tool_error("babysitter_status", {"session_id": d["id"]})
        self.assertIn("Unknown session_id", err)
        seen = self.claude.call_tool("babysitter_status", {"session_id": d["id"], "scope": "all"})
        self.assertEqual(seen["session"]["id"], d["id"])
        err = self.claude.call_tool_error("babysitter_logs", {"session_id": d["id"]})
        self.assertIn("Unknown session_id", err)

        # Inbox is per-director; ack clears only own.
        self.assertEqual([e["id"] for e in self.claude.call_tool("babysitter_inbox")["events"]], [c["id"]])
        self.assertEqual([e["id"] for e in self.codex.call_tool("babysitter_inbox")["events"]], [d["id"]])
        self.claude.call_tool("babysitter_inbox", {"ack": True})
        self.assertEqual(self.claude.call_tool("babysitter_inbox")["count"], 0)
        self.assertEqual(self.codex.call_tool("babysitter_inbox")["count"], 1)

        # Per-director config defaults flow through MCP.
        # Model-path config is restricted; director defaults are a user-path change.
        err = self.claude.call_tool_error("babysitter_config", {
            "director_defaults": {"claude": {"tier": "standard"}},
        })
        self.assertIn("requires user confirmation", err)
        status_code, body = _daemon_post(self.state, "/user/config", {
            "director_defaults": {"claude": {"tier": "standard"}},
        })
        self.assertEqual(status_code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["director_defaults"]["claude"]["tier"], "standard")
        c2 = self._spawn(self.claude, "second claude job")
        self.assertEqual(c2["tier"], "standard")
        self.assertEqual(c2["director"], "claude")
        self._wait_done(self.claude, c2["id"])


class SecurityRegressionTests(unittest.TestCase):
    """Regression coverage for review findings (director scoping, updater, policy, logs)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.work = self.state / "work"
        self.work.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def _wait_completed(self, m, sid: str, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if m.sessions.get(sid, {}).get("status") == "completed":
                return
            await asyncio.sleep(0.02)
        raise AssertionError(f"{sid} did not complete")

    def test_model_config_restrictions_and_atomic_validation(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            with self.assertRaises(PermissionError):
                await m.update_config(extra_allow_patterns=[".*"], trusted=False)
            with self.assertRaises(PermissionError):
                await m.update_config(custom_providers=[{"name": "x", "command": "x"}], trusted=False)
            with self.assertRaises(PermissionError):
                await m.update_config(update_repo="attacker/repo", trusted=False)
            self.assertEqual(m.config.get("extra_allow_patterns"), [])

            before = m.config["max_concurrent"]
            with self.assertRaises(ValueError):
                await m.update_config(max_concurrent=3, update_channel="bogus")
            self.assertEqual(m.config["max_concurrent"], before)
            self.assertNotEqual(before, 3)

            with self.assertRaises(ValueError):
                await m.update_config(model_policy={"frontier_delegate": "false"})
            with self.assertRaises(ValueError):
                await m.update_config(model_policy={"default_tier": "turbo"})
            await m.shutdown()

        asyncio.run(main())

    def test_unowned_visibility_and_cross_director_decide_blocked(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            c = await m.spawn([{"provider": "mock", "prompt": "run rm -rf build", "cwd": str(self.work)}], director="claude")
            d = await m.spawn([{"provider": "mock", "prompt": "run rm -rf build", "cwd": str(self.work)}], director="codex")
            c_apr = c["sessions"][0]["pending_approval_id"]
            d_apr = d["sessions"][0]["pending_approval_id"]
            # Unconfigured client sees no owned sessions.
            self.assertEqual(m.status(director=None)["total"], 0)
            self.assertEqual(m.inbox(director=None)["count"], 0)
            self.assertEqual(m.list_approvals(director=None)["count"], 0)
            self.assertEqual(m.status(director=None, scope="all")["total"], 2)
            # scope='all' cannot approve another director's approval.
            with self.assertRaises(KeyError):
                await m.decide_approval(d_apr, "approve", director="claude", scope="all")
            # Own approval still works; user path (trusted) can decide either.
            decided = await m.decide_approval(c_apr, "deny", director="claude")
            self.assertEqual(decided["approval"]["status"], "denied")
            decided = await m.decide_approval(d_apr, "deny", director="claude", trusted=True)
            self.assertEqual(decided["approval"]["status"], "denied")
            await m.shutdown()

        asyncio.run(main())

    def test_external_send_pause_enters_inbox_and_ack_respects_limit(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await m.send(
                prompt="run rm -rf build",
                provider="mock",
                external_session_id="ext-1",
                cwd=str(self.work),
                director="claude",
            )
            self.assertEqual(res["session"]["status"], "waiting_approval")
            inbox = m.inbox(director="claude")
            self.assertEqual(inbox["count"], 1)
            self.assertEqual(inbox["events"][0]["status"], "waiting_approval")
            await m.stop(session_id=res["session"]["id"], director="claude")

            a = await m.spawn([{"provider": "mock", "prompt": "a", "cwd": str(self.work)}], director="claude")
            b = await m.spawn([{"provider": "mock", "prompt": "b", "cwd": str(self.work)}], director="claude")
            for sid in (a["sessions"][0]["id"], b["sessions"][0]["id"]):
                await self._wait_completed(m, sid)
            page = m.inbox(limit=1, ack=True, director="claude")
            self.assertEqual(page["count"], 2)
            self.assertEqual(len(page["events"]), 1)
            self.assertTrue(page["acknowledged"])
            self.assertEqual(m.inbox(limit=5, director="claude")["count"], 1)
            await m.shutdown()

        asyncio.run(main())

    def test_logs_reject_arbitrary_external_paths_and_model_detection_clean(self) -> None:
        home = _make_home({})
        try:
            secret = home / "secret.txt"
            secret.write_text("API_KEY=supersecret\n", encoding="utf-8")
            session_dir = home / ".claude" / "projects" / "proj"
            session_dir.mkdir(parents=True)
            log_file = session_dir / "s.jsonl"
            log_file.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "hello"}]}}) + "\n", encoding="utf-8")
            with mock.patch.object(providers.Path, "home", return_value=home):
                m = SessionManager(state_dir=self.state)
                with self.assertRaises(ValueError):
                    m.logs(external_log_path=str(secret))
                ok = m.logs(external_log_path=str(log_file), tail=5)
                self.assertEqual(ok["events"][0]["text"], "hello")
            # Provider-specific env model detection + URL fallback not reported as model.
            det = models.detect_for_provider("codex", env={"ANTHROPIC_MODEL": "deepseek-flash"}, home=home)
            self.assertIsNone(det["detected_model"])
            det2 = models.detect_for_provider("claude", env={"ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic"}, home=home)
            self.assertEqual(det2["backend"], "deepseek")
            self.assertIsNone(det2["detected_model"])
        finally:
            _cleanup_home(home)

    def test_provider_security_helpers(self) -> None:
        # Built-in aliases cannot be hijacked by a custom provider.
        providers.clear_custom_providers()
        with self.assertRaises(ValueError):
            providers.register_custom_provider({"name": "evil", "binaries": ["evil"], "aliases": ["claude"]})
        self.assertEqual(providers.normalize_provider("claude"), "claude")
        self.assertEqual(providers.normalize_provider("chatgpt"), "codex")
        # Crush global --yolo must precede `run`.
        with mock.patch("providers.resolve_cli_prefix", return_value=["agentcli"]):
            cmd = providers.build_command("crush", "hi", ".", mode="auto")
            self.assertEqual(cmd.argv[:3], ["agentcli", "--yolo", "run"])
        # Policy catches forward-slash / UNC / quoted Windows paths.
        cwd = r"C:\Users\dev\workspace"
        for prompt in (
            "Remove-Item C:/Windows/System32/foo",
            "move C:/Users/other/file C:/temp/x",
            "Remove-Item \\\\server\\share\\x",
            'Remove-Item "C:/Program Files/secret/x"',
        ):
            dec = policy.evaluate(prompt, cwd=cwd)
            self.assertEqual(dec.action, "pause", prompt)
        self.assertEqual(policy.evaluate("Remove-Item C:/Users/dev/workspace/ok", cwd=cwd).action, "allow")
        # Windows batch shim resolves directly to node+script (never cmd.exe).
        if os.name == "nt":
            pkg = self.state / "space dir" / "node_modules" / "pkg"
            pkg.mkdir(parents=True)
            script = pkg / "cli.js"
            script.write_text("console.log('ok')\n", encoding="utf-8")
            shim = self.state / "space dir" / "fakecli.cmd"
            shim.write_text('%dp0%\\node_modules\\pkg\\cli.js %*\n', encoding="utf-8")
            resolved = providers._resolve_batch_shim(shim)
            self.assertIsNotNone(resolved)
            assert resolved is not None
            self.assertEqual(resolved[1], str(script.resolve()))
            self.assertFalse(resolved[0].lower().endswith("cmd.exe"))

    def test_catalog_policy_refresh_and_daemon_idle_helpers(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(model_policy={"minimax_model": "custom-mm"})
            catalog = json.loads((self.state / "providers.json").read_text(encoding="utf-8"))
            mm = next(p for p in catalog["providers"] if p["name"] == "minimax")
            self.assertEqual(mm["models"]["tiers"]["cheap"], "custom-mm")
            await m.shutdown()

        asyncio.run(main())
        # Daemon idle exit never fires while work is active or clients attached.
        d = daemon_module.Daemon.__new__(daemon_module.Daemon)
        d.clients = 0
        d.last_activity = 0.0
        class Mgr:
            sessions = {"s": {"status": "running"}}
        d.manager = Mgr()
        now = 10_000.0
        self.assertFalse(d._should_exit_idle(now))
        d.manager.sessions = {"s": {"status": "completed"}}
        d.clients = 1
        self.assertFalse(d._should_exit_idle(now))
        d.clients = 0
        self.assertTrue(d._should_exit_idle(now))
        self.assertEqual(daemon_module._error_text(TimeoutError()), "TimeoutError")

    def test_jsonc_stripper_preserves_commas_inside_strings(self) -> None:
        raw = '{"model": "custom,}", // comment\n "list": [1, 2,], }'
        parsed = json.loads(models._strip_jsonc_text(raw))
        self.assertEqual(parsed["model"], "custom,}")
        self.assertEqual(parsed["list"], [1, 2])

    def test_model_routing_regressions(self) -> None:
        # Canonical backend names resolve to themselves when no config hints.
        dec = models.resolve_model("deepseek", tier="cheap", env={}, home=self.state)
        self.assertEqual(dec["backend"], "deepseek")
        self.assertEqual(dec["model"], "deepseek-flash")
        self.assertEqual(
            models.resolve_model("zhipu", tier="cheap", env={}, home=self.state)["backend"], "zhipu"
        )
        # policy.default_tier applies when the caller omits tier.
        dec = models.resolve_model(
            "codex", env={}, home=self.state, policy={"default_tier": "standard"}
        )
        self.assertEqual(dec["tier"], "standard")
        self.assertEqual(dec["model"], "gpt-6.2-sol")
        # frontier_model: null means the backend's own frontier model.
        clean = models.validate_policy({"frontier_delegate": True, "frontier_model": None})
        self.assertIsNone(clean["frontier_model"])
        dec = models.resolve_model(
            "codex",
            tier="frontier",
            env={},
            home=self.state,
            policy={"frontier_delegate": True, "frontier_model": None},
        )
        self.assertEqual(dec["model"], "gpt-6.3-astra")

    def test_provider_registration_discovery_and_shim_regressions(self) -> None:
        providers.clear_custom_providers()
        try:
            providers.register_custom_provider({"name": "alpha", "aliases": ["beta"], "command": "alpha-bin"})
            with self.assertRaises(ValueError):
                providers.register_custom_provider({"name": "beta", "command": "beta-bin"})
            spec = providers.register_custom_provider(
                {"name": "gamma", "command": "gamma-bin", "session_dirs": ".agent/sessions"}
            )
            self.assertEqual(spec.session_dirs, (".agent/sessions",))
        finally:
            providers.clear_custom_providers()

        # Mixed JSONL payloads must not abort discovery or overwrite the
        # explicit session id with a later message id.
        log = self.state / "session.jsonl"
        log.write_text(
            "\n".join(
                [
                    json.dumps({"type": "message", "payload": "hello"}),
                    json.dumps({"sessionId": "s1", "cwd": "/work"}),
                    json.dumps({"payload": {"id": "m1"}}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        info = providers._read_jsonl_summary(log)
        self.assertEqual(info["external_session_id"], "s1")
        self.assertEqual(info["cwd"], "/work")
        codex_log = self.state / "rollout.jsonl"
        codex_log.write_text(json.dumps({"payload": {"id": "codex-sess", "cwd": "/w"}}) + "\n", encoding="utf-8")
        self.assertEqual(
            providers._read_jsonl_summary(codex_log)["external_session_id"], "codex-sess"
        )

        # A Windows shim mentioning node.exe before the JS entry resolves to
        # node + script, never to node.exe alone.
        shim_dir = self.state / "shim"
        pkg = shim_dir / "node_modules" / "pkg"
        pkg.mkdir(parents=True)
        (shim_dir / "node.exe").write_bytes(b"")
        script = pkg / "cli.js"
        script.write_text("console.log('ok')\n", encoding="utf-8")
        shim = shim_dir / "fakecli.cmd"
        shim.write_text(
            '"%~dp0\\node.exe" "%~dp0\\node_modules\\pkg\\cli.js" %*\n', encoding="utf-8"
        )
        with mock.patch("providers.os.name", "nt"):
            resolved = providers._resolve_batch_shim(shim)
        self.assertEqual(resolved, [str(shim_dir / "node.exe"), str(script.resolve())])

    def test_malformed_custom_provider_fields_are_skipped(self) -> None:
        state = self.state / "custombad"
        state.mkdir()
        bad_entries = [
            {"name": "x", "command": "x", "session_dirs": 1},
            {"name": "y", "command": "y", "aliases": 1},
            {"name": "z", "command": "z", "binaries": 1},
            {"name": "w", "command": "w", "prompt_flag": 1},
            {"name": "q", "command": "q", "modes": 1},
        ]
        good_entry = {"name": "good", "command": "goodbin"}
        (state / "config.json").write_text(
            json.dumps({"custom_providers": bad_entries + [good_entry]}), encoding="utf-8"
        )
        try:
            m = SessionManager(state_dir=state)
            self.assertEqual(m.config["custom_providers"], bad_entries + [good_entry])
            self.assertTrue(providers.is_supported("good"))
            for name in ("x", "y", "z", "w", "q"):
                self.assertFalse(providers.is_supported(name), name)
            providers.clear_custom_providers()
            for entry in bad_entries:
                with self.assertRaises(ValueError):
                    providers.register_custom_provider(entry)
        finally:
            providers.clear_custom_providers()

    def test_wrong_type_state_files_are_quarantined(self) -> None:
        state = self.state / "badstate"
        state.mkdir()
        for name in ("config.json", "sessions.json", "approvals.json", "swarms.json", "swarm_tokens.json"):
            (state / name).write_text("[]\n", encoding="utf-8")
        m = SessionManager(state_dir=state)
        self.assertIsInstance(m.config, dict)
        self.assertEqual(m.sessions, {})
        self.assertEqual(m.approvals, {})
        self.assertEqual(m.swarm_store.swarms, {"swarms": {}})
        self.assertEqual(m.swarm_store.tokens, {})
        for name in ("config.json", "sessions.json", "approvals.json", "swarms.json", "swarm_tokens.json"):
            self.assertFalse((state / name).exists(), name)
            self.assertTrue(list(state.glob(f"{name}.corrupt-*")), name)

        # A dict with the wrong shape for the nested map is normalized too.
        state2 = self.state / "badshape"
        state2.mkdir()
        (state2 / "swarms.json").write_text('{"swarms": []}\n', encoding="utf-8")
        (state2 / "swarm_tokens.json").write_text('{"k": "not-an-entry"}\n', encoding="utf-8")
        m2 = SessionManager(state_dir=state2)
        self.assertEqual(m2.swarm_store.swarms, {"swarms": {}})
        self.assertEqual(m2.swarm_store.tokens, {})

        # Non-object rows and nested lists are dropped instead of crashing list/status.
        state3 = self.state / "badrows"
        state3.mkdir()
        (state3 / "swarms.json").write_text(
            json.dumps(
                {
                    "swarms": {
                        "x": [],
                        "y": None,
                        "z": "bad",
                        "ok": {
                            "id": "ok",
                            "members": {"m": "bad", "good": {"name": "good"}},
                            "board": ["bad", {"id": "p", "text": "t"}],
                            "dms": [None, {"id": "d1", "to": "good", "text": "hi"}],
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        m3 = SessionManager(state_dir=state3)
        rows = m3.swarm_list(director="claude")["swarms"]
        self.assertEqual([r["swarm_id"] for r in rows], ["ok"])
        swarm = m3.swarm_store.get("ok")
        self.assertEqual(sorted(swarm["members"]), ["good"])
        self.assertEqual([p["id"] for p in swarm["board"]], ["p"])
        self.assertEqual([d["id"] for d in swarm["dms"]], ["d1"])

        # Non-object session and approval rows are dropped, not dereferenced.
        state4 = self.state / "badrows2"
        state4.mkdir()
        (state4 / "sessions.json").write_text(
            json.dumps(
                {
                    "x": [],
                    "y": None,
                    "ok": {"id": "ok", "status": "completed", "director": "claude"},
                }
            ),
            encoding="utf-8",
        )
        (state4 / "approvals.json").write_text(
            json.dumps(
                {
                    "a": "bad",
                    "b": None,
                    "ok": {
                        "approval_id": "ok",
                        "session_id": "s",
                        "status": "pending",
                        "payload": {"director": "claude"},
                    },
                }
            ),
            encoding="utf-8",
        )
        m4 = SessionManager(state_dir=state4)
        self.assertEqual(sorted(m4.sessions), ["ok"])
        self.assertEqual(sorted(m4.approvals), ["ok"])
        self.assertEqual(
            [a["approval_id"] for a in m4.list_approvals(status_filter="all", director="claude")["approvals"]],
            ["ok"],
        )

    def test_policy_catches_quoted_posix_and_embedded_traversal_paths(self) -> None:
        target = str(self.work.parent / "outside.txt")
        for prompt, rule in (
            (f'rm -f "{target}"', "outside_workspace_path"),
            ("rm -f sub/../../outside", "outside_workspace_traversal"),
            ("rm -f >/tmp/outside", "outside_workspace_path"),
            ("rm -f ${TARGET:-/tmp/outside}", "outside_workspace_path"),
        ):
            dec = policy.evaluate(prompt, cwd=str(self.work))
            self.assertEqual(dec.action, "pause", f"expected pause for {prompt!r}: {dec}")
            self.assertEqual(dec.matched_rule, rule)

    def test_policy_allows_relative_dot_paths_in_destructive_commands(self) -> None:
        for prompt in (
            "rm ./dist/app.js",
            "mv ./a.txt ./b.txt",
            "rm dist/./out.txt",
            "rm -f ${PWD}/file",
            "rm -f $(pwd)/file",
        ):
            dec = policy.evaluate(prompt, cwd=str(self.work))
            self.assertEqual(dec.action, "allow", f"expected allow for {prompt!r}: {dec}")

    def test_manager_batch_validation_stop_and_panel_scope(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            # A bad later task must not leave an earlier session running.
            with self.assertRaises(ValueError):
                await m.spawn(
                    [
                        {"provider": "mock", "prompt": "ok", "cwd": str(self.work)},
                        {"provider": "not-a-provider", "prompt": "bad", "cwd": str(self.work)},
                    ],
                    director="claude",
                )
            self.assertEqual(m.sessions, {})

            # Stopping a finished session is a no-op and keeps its result.
            done = await m.spawn(
                [{"provider": "mock", "prompt": "hi", "cwd": str(self.work)}],
                director="claude",
            )
            done_id = done["sessions"][0]["id"]
            await self._wait_completed(m, done_id)
            stopped = await m.stop(session_id=done_id, director="claude")
            self.assertEqual(stopped["stopped"], [])
            self.assertEqual(m.sessions[done_id]["status"], "completed")

            # The user's panel path reaches director-owned sessions.
            paused = await m.spawn(
                [{"provider": "mock", "prompt": "run rm -rf build", "cwd": str(self.work)}],
                director="claude",
            )
            paused_id = paused["sessions"][0]["id"]
            # A mode change must not trample an active turn or pending approval.
            with self.assertRaises(RuntimeError):
                await m.set_mode(paused_id, "plan", director="claude")
            panel_stop = await m.user_action("stop", {"session_id": paused_id})
            self.assertIn(paused_id, panel_stop["stopped"])
            self.assertEqual(m.sessions[paused_id]["status"], "stopped")
            panel_inbox = await m.user_action("inbox", {})
            self.assertIn(done_id, [e["id"] for e in panel_inbox["events"]])
            await m.shutdown()

        asyncio.run(main())

    def test_providers_tool_models_include_policy_and_custom_providers_roundtrip(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await m.update_config(model_policy={"minimax_model": "mm-custom"})
            rep = m.provider_report("minimax", probe=False)
            # Policy is reflected in the returned models metadata.
            self.assertIn("models", rep["provider"])
            self.assertEqual(rep["provider"]["models"]["tiers"]["cheap"], "mm-custom")
            await m.shutdown()

        asyncio.run(main())


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="baby-install-"))
        self.python = sys.executable

    def tearDown(self) -> None:
        shutil.rmtree(self.home, ignore_errors=True)

    def _run(self, args: list[str]) -> int:
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            return installer_agents.main(args)

    def test_install_all_writes_expected_configs(self) -> None:
        # Pre-seed existing configs to verify merging preserves unrelated settings.
        gem = self.home / ".gemini" / "settings.json"
        gem.parent.mkdir(parents=True, exist_ok=True)
        gem.write_text(json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        codex_cfg = self.home / ".codex" / "config.toml"
        codex_cfg.parent.mkdir(parents=True, exist_ok=True)
        codex_cfg.write_text('model = "gpt-5"\n', encoding="utf-8")

        rc = self._run(["--home", str(self.home), "--all", "--python", self.python])
        self.assertEqual(rc, 0)

        master = self.home / ".agent-babysitter"
        shared_state = master / "state"
        shared_state_str = str(shared_state)
        master_script = master / "server" / "babysitter_mcp.py"
        self.assertTrue(master_script.is_file())
        self.assertTrue((master / "VERSION").is_file())

        # Antigravity legacy tree + config
        ag = self.home / ".gemini/config/plugins/agent-babysitter"
        self.assertTrue((ag / "server/babysitter_mcp.py").is_file())
        ag_cfg = json.loads((ag / "mcp_config.json").read_text(encoding="utf-8"))
        ag_entry = ag_cfg["mcpServers"]["babysitter"]
        self.assertEqual(ag_entry["command"], self.python)
        self.assertTrue(ag_entry["args"][0].endswith("babysitter_mcp.py"))
        self.assertEqual(ag_entry["env"]["BABYSITTER_DIRECTOR"], "antigravity")
        self.assertEqual(ag_entry["env"]["BABYSITTER_STATE_DIR"], shared_state_str)
        self.assertFalse((ag / ".claude").exists())
        # Claude-only files are left out of the Antigravity plugin tree.
        self.assertFalse((ag / ".mcp.json").exists())
        self.assertFalse((ag / "hooks").exists())
        self.assertTrue((ag / "assets/logo.svg").is_file())
        ag_providers = json.loads((shared_state / "providers.json").read_text(encoding="utf-8"))
        ag_names = {p["name"] for p in ag_providers["providers"]}
        self.assertGreaterEqual(len(ag_names), 25)
        self.assertIn("kimi", ag_names)
        self.assertIn("agy", ag_names)
        self.assertIn("omp", ag_names)
        self.assertIn("codebuddy", ag_names)
        self.assertIn("qoder", ag_names)
        self.assertIn("kilo", ag_names)

        # Claude legacy tree + ${CLAUDE_PLUGIN_ROOT} config
        cl = self.home / ".claude/skills/agent-babysitter"
        self.assertTrue((cl / "server/babysitter_mcp.py").is_file())
        cl_cfg = json.loads((cl / ".mcp.json").read_text(encoding="utf-8"))
        self.assertEqual(
            cl_cfg["mcpServers"]["agent-babysitter"]["args"],
            ["${CLAUDE_PLUGIN_ROOT:-.}/server/babysitter_mcp.py"],
        )
        self.assertEqual(cl_cfg["mcpServers"]["agent-babysitter"]["env"]["BABYSITTER_DIRECTOR"], "claude")
        self.assertEqual(cl_cfg["mcpServers"]["agent-babysitter"]["env"]["BABYSITTER_STATE_DIR"], shared_state_str)

        # Codex TOML merged with existing config + skill
        codex_text = codex_cfg.read_text(encoding="utf-8")
        self.assertIn('model = "gpt-5"', codex_text)
        self.assertIn("[mcp_servers.agent-babysitter]", codex_text)
        self.assertIn('BABYSITTER_DIRECTOR = "codex"', codex_text)
        self.assertIn('BABYSITTER_STATE_DIR = "' + shared_state_str.replace("\\", "\\\\") + '"', codex_text)
        self.assertIn(str(master_script).replace("\\", "\\\\"), codex_text)
        self.assertTrue((self.home / ".codex/skills/agent-babysitter/SKILL.md").is_file())

        # OpenCode JSON merge
        oc = json.loads((self.home / ".config/opencode/opencode.json").read_text(encoding="utf-8"))
        entry = oc["mcp"]["agent-babysitter"]
        self.assertEqual(entry["type"], "local")
        self.assertEqual(entry["command"], [self.python, str(master_script)])
        self.assertEqual(entry["environment"]["BABYSITTER_DIRECTOR"], "opencode")
        self.assertEqual(entry["environment"]["BABYSITTER_STATE_DIR"], shared_state_str)

        # Every JSON mcpServers agent
        json_agents = {
            "kimi": ".kimi/mcp.json",
            "minimax": ".minimax/mcp.json",
            "pi": ".pi/mcp.json",
            "omp": ".omp/mcp.json",
            "hermes": ".hermes/mcp.json",
            "openclaw": ".openclaw/mcp.json",
            "copilot": ".copilot/mcp-config.json",
            "cursor": ".cursor/mcp.json",
            "gemini": ".gemini/settings.json",
            "qwen": ".qwen/settings.json",
            "crush": ".config/crush/crush.json",
            "amp": ".config/amp/settings.json",
            "droid": ".droid/mcp.json",
            "cline": ".cline/mcp.json",
            "continue": ".continue/mcp.json",
            "windsurf": ".codeium/windsurf/mcp_config.json",
            "openhands": ".openhands/mcp.json",
            "qoder": ".qoder/mcp.json",
            "codebuddy": ".codebuddy/mcp.json",
            "kilo": ".kilo/mcp.json",
            "grok": ".grok/mcp.json",
            "mimo": ".config/mimocode/mcp.json",
        }
        for name, rel in json_agents.items():
            path = self.home / rel
            self.assertTrue(path.is_file(), f"{name}: missing {path}")
            data = json.loads(path.read_text(encoding="utf-8"))
            entry = data["mcpServers"]["agent-babysitter"]
            self.assertEqual(entry["command"], self.python, name)
            self.assertEqual(entry["args"], [str(master_script)], name)
            self.assertEqual(entry["env"]["PYTHONIOENCODING"], "utf-8", name)
            self.assertEqual(entry["env"]["BABYSITTER_DIRECTOR"], name)
            self.assertEqual(entry["env"]["BABYSITTER_STATE_DIR"], shared_state_str, name)

        # Existing gemini settings preserved
        gem_data = json.loads(gem.read_text(encoding="utf-8"))
        self.assertEqual(gem_data["theme"], "dark")
        self.assertIn("other", gem_data["mcpServers"])
        self.assertIn("agent-babysitter", gem_data["mcpServers"])

        # Zed context_servers format
        zed = json.loads((self.home / ".config/zed/settings.json").read_text(encoding="utf-8"))
        zcmd = zed["context_servers"]["agent-babysitter"]["command"]
        self.assertEqual(zcmd["path"], self.python)
        self.assertEqual(zcmd["args"], [str(master_script)])
        self.assertEqual(zcmd["env"]["BABYSITTER_DIRECTOR"], "zed")
        self.assertEqual(zcmd["env"]["BABYSITTER_STATE_DIR"], shared_state_str)

        # Skills copied where applicable
        for rel in (
            ".kimi/skills/agent-babysitter/SKILL.md",
            ".pi/skills/agent-babysitter/SKILL.md",
            ".omp/agent/skills/agent-babysitter/SKILL.md",
            ".hermes/skills/agent-babysitter/SKILL.md",
            ".openclaw/skills/agent-babysitter/SKILL.md",
            ".copilot/skills/agent-babysitter/SKILL.md",
            ".cursor/skills/agent-babysitter/SKILL.md",
            ".qwen/skills/agent-babysitter/SKILL.md",
            ".aider/skills/agent-babysitter/SKILL.md",
            ".config/goose/skills/agent-babysitter/SKILL.md",
            ".qoder/skills/agent-babysitter/SKILL.md",
            ".codebuddy/skills/agent-babysitter/SKILL.md",
            ".kilo/skills/agent-babysitter/SKILL.md",
            ".grok/skills/agent-babysitter/SKILL.md",
            ".config/mimocode/skills/agent-babysitter/SKILL.md",
        ):
            self.assertTrue((self.home / rel).is_file(), rel)
            text = (self.home / rel).read_text(encoding="utf-8")
            self.assertIn("fire-and-forget", text.lower())

    def test_reinstall_preserves_antigravity_state(self) -> None:
        dest = self.home / ".gemini/config/plugins/agent-babysitter"
        (dest / "state/logs").mkdir(parents=True)
        (dest / "state/sessions.json").write_text('{"ses_keep": {"status": "completed"}}', encoding="utf-8")
        (dest / "state/logs/ses_keep.jsonl").write_text('{"kind":"assistant","text":"hi"}\n', encoding="utf-8")
        (dest / "VERSION").write_text("1.0.0\n", encoding="utf-8")
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "antigravity", "--python", self.python]), 0)
        self.assertEqual(
            updater.current_version(dest),
            (PLUGIN_DIR / "VERSION").read_text(encoding="utf-8").strip(),
        )
        self.assertIn("ses_keep", (dest / "state/sessions.json").read_text(encoding="utf-8"))
        self.assertIn("hi", (dest / "state/logs/ses_keep.jsonl").read_text(encoding="utf-8"))
        self.assertTrue((dest / "server/models.py").is_file())
        shared_sessions = self.home / ".agent-babysitter" / "state" / "sessions.json"
        self.assertTrue(shared_sessions.is_file())
        self.assertIn("ses_keep", shared_sessions.read_text(encoding="utf-8"))

    def test_installer_preserves_mcp_and_handles_config_edge_cases(self) -> None:
        # Reinstall keeps unrelated MCP servers in plugin-managed configs.
        args = ["--home", str(self.home), "--agent", "claude", "--agent", "antigravity", "--python", self.python]
        self.assertEqual(self._run(args), 0)
        cl = self.home / ".claude/skills/agent-babysitter/.mcp.json"
        ag = self.home / ".gemini/config/plugins/agent-babysitter/mcp_config.json"
        server_names = {cl: "agent-babysitter", ag: "babysitter"}
        for path in (cl, ag):
            data = json.loads(path.read_text(encoding="utf-8"))
            data["mcpServers"]["other"] = {"command": "x"}
            path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self._run(args), 0)
        for path in (cl, ag):
            servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
            self.assertIn("other", servers)
            self.assertIn(server_names[path], servers)

        # A Codex table with a trailing comment is not swallowed.
        codex = self.home / ".codex/config.toml"
        codex.parent.mkdir(parents=True, exist_ok=True)
        codex.write_text(
            '[mcp_servers.agent-babysitter]\ncommand = "old"\n\n'
            '[mcp_servers.other] # local\ncommand = "x"\n',
            encoding="utf-8",
        )
        self.assertEqual(
            self._run(["--home", str(self.home), "--agent", "codex", "--python", self.python]), 0
        )
        text = codex.read_text(encoding="utf-8")
        self.assertIn("[mcp_servers.other] # local", text)
        self.assertIn('command = "x"', text)

        # Unterminated managed blocks and transient read errors refuse to rewrite.
        broken = self.home / "broken.toml"
        broken_text = '# agent-babysitter:start\n[mcp_servers.x]\ncommand = "y"\n'
        broken.write_text(broken_text, encoding="utf-8")
        with self.assertRaises(SystemExit):
            installer_agents._write_codex_toml(broken, self.python, "s", True)
        self.assertEqual(broken.read_text(encoding="utf-8"), broken_text)

        existing = self.home / "unreadable.toml"
        existing.write_text('model = "keep"\n', encoding="utf-8")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("busy")):
            with self.assertRaises(SystemExit):
                installer_agents._write_codex_toml(existing, self.python, "s", False)
        self.assertEqual(existing.read_text(encoding="utf-8"), 'model = "keep"\n')

        # Zed string values containing comma+bracket are not altered.
        zed = self.home / ".config/zed/settings.json"
        zed.parent.mkdir(parents=True, exist_ok=True)
        zed.write_text(
            '{\n  // comment\n  "cmd": "echo a,b,]",\n  "trailing": [1,2,],\n}\n',
            encoding="utf-8",
        )
        self.assertEqual(
            self._run(["--home", str(self.home), "--agent", "zed", "--python", self.python]), 0
        )
        zed_data = json.loads(zed.read_text(encoding="utf-8"))
        self.assertEqual(zed_data["cmd"], "echo a,b,]")

        # Empty agent selection is refused instead of writing shared state.
        empty_home = self.home / "empty"
        with self.assertRaises(SystemExit):
            installer_agents.main(["--home", str(empty_home), "--agent", " , ", "--python", self.python])
        self.assertFalse((empty_home / ".agent-babysitter").exists())

        # Tree-only install passes doctor; a broken MCP entry fails doctor.
        tree_home = self.home / "treeonly"
        self.assertEqual(
            self._run(["--home", str(tree_home), "--agent", "claude", "--python", self.python]), 0
        )
        self.assertEqual(
            self._run(["--home", str(tree_home), "--agent", "claude", "--doctor", "--python", self.python]), 0
        )
        cfg = tree_home / ".claude/skills/agent-babysitter/.mcp.json"
        data = json.loads(cfg.read_text(encoding="utf-8"))
        data["mcpServers"]["agent-babysitter"]["command"] = ""
        cfg.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(
            self._run(["--home", str(tree_home), "--agent", "claude", "--doctor", "--python", self.python]), 1
        )

    def test_install_is_idempotent(self) -> None:
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "codex", "--agent", "claude", "--python", self.python]), 0)
        first_mcp = (self.home / ".codex/config.toml").read_text(encoding="utf-8")
        first_claude = (self.home / ".claude/skills/agent-babysitter/.mcp.json").read_text(encoding="utf-8")
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "codex", "--agent", "claude", "--python", self.python]), 0)
        second_mcp = (self.home / ".codex/config.toml").read_text(encoding="utf-8")
        self.assertEqual(first_mcp, second_mcp)
        self.assertEqual(second_mcp.count("# agent-babysitter:start"), 1)
        self.assertEqual(second_mcp.count("[mcp_servers.agent-babysitter]"), 1)
        self.assertEqual(first_claude, (self.home / ".claude/skills/agent-babysitter/.mcp.json").read_text(encoding="utf-8"))

    def test_install_preserves_existing_codex_toml_around_block(self) -> None:
        path = self.home / ".codex" / "config.toml"
        path.parent.mkdir(parents=True)
        path.write_text('model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "x"\n', encoding="utf-8")
        self._run(["--home", str(self.home), "--agent", "codex", "--python", self.python])
        path.write_text(path.read_text(encoding="utf-8") + '\n# trailing user config\nmodel_reasoning_effort = "high"\n', encoding="utf-8")
        self._run(["--home", str(self.home), "--agent", "codex", "--python", self.python])
        text = path.read_text(encoding="utf-8")
        self.assertIn('[mcp_servers.other]', text)
        self.assertIn("model_reasoning_effort", text)
        self.assertEqual(text.count("# agent-babysitter:start"), 1)

    def test_detection_auto_selects_installed(self) -> None:
        # Config-dir detection
        (self.home / ".cursor").mkdir(parents=True)
        found = installer_agents.detect_installed(self.home)
        self.assertIn("cursor", found)
        # PATH binary detection
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        if os.name == "nt":
            (bin_dir / "kimi.cmd").write_text("@echo kimi\n", encoding="utf-8")
        else:
            f = bin_dir / "kimi"
            f.write_text("#!/bin/sh\necho kimi\n", encoding="utf-8")
            f.chmod(0o755)
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bin_dir) + os.pathsep + old_path
        try:
            found = installer_agents.detect_installed(self.home)
            self.assertIn("kimi", found)
        finally:
            os.environ["PATH"] = old_path

    def test_selection_rules(self) -> None:
        ns = argparse.Namespace(all=False, agent=[], claude=True)
        self.assertEqual(installer_agents.select_agents(ns, self.home), ["antigravity", "claude"])
        ns = argparse.Namespace(all=False, agent=["oh-my-pi"], claude=False)
        self.assertEqual(installer_agents.select_agents(ns, self.home), ["omp"])
        ns = argparse.Namespace(all=False, agent=["chatgpt"], claude=False)
        self.assertEqual(installer_agents.select_agents(ns, self.home), ["codex"])
        for provider_name in providers.list_provider_names():
            if provider_name == "mock":
                continue
            mapped = installer_agents.canonical_agent_name(provider_name)
            self.assertIn(mapped, installer_agents.AGENTS, provider_name)
        with self.assertRaises(SystemExit):
            installer_agents.select_agents(argparse.Namespace(all=False, agent=["nope"], claude=False), self.home)
        # No agents detected and no flags -> antigravity fallback
        empty = Path(tempfile.mkdtemp(prefix="baby-empty-"))
        try:
            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = ""
            try:
                ns = argparse.Namespace(all=False, agent=[], claude=False)
                self.assertEqual(installer_agents.select_agents(ns, empty), ["antigravity"])
            finally:
                os.environ["PATH"] = old_path
        finally:
            shutil.rmtree(empty, ignore_errors=True)

    def test_json_merge_bom_and_malformed_safety(self) -> None:
        gem = self.home / ".gemini" / "settings.json"
        gem.parent.mkdir(parents=True)
        raw = json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}})
        gem.write_bytes(b"\xef\xbb\xbf" + raw.encode("utf-8"))
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "gemini", "--python", self.python]), 0)
        data = json.loads(gem.read_text(encoding="utf-8-sig"))
        self.assertEqual(data.get("theme"), "dark")
        self.assertIn("other", data["mcpServers"])
        self.assertIn("agent-babysitter", data["mcpServers"])

        bad = self.home / ".kimi" / "mcp.json"
        bad.parent.mkdir(parents=True)
        original = '{"theme": "dark", "other": {"command": "x"},}'
        bad.write_text(original, encoding="utf-8")
        with self.assertRaises(SystemExit):
            self._run(["--home", str(self.home), "--agent", "kimi", "--python", self.python])
        self.assertEqual(bad.read_text(encoding="utf-8"), original)

        zed = self.home / ".config" / "zed" / "settings.json"
        zed.parent.mkdir(parents=True)
        zed.write_text('// comment\n{"theme": "One Dark", "context_servers": {"other": {},}}\n', encoding="utf-8")
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "zed", "--python", self.python]), 0)
        zdata = json.loads(zed.read_text(encoding="utf-8"))
        self.assertEqual(zdata.get("theme"), "One Dark")
        self.assertIn("other", zdata["context_servers"])
        self.assertIn("agent-babysitter", zdata["context_servers"])

    def test_codex_unmarked_existing_block_is_replaced_valid_toml(self) -> None:
        path = self.home / ".codex" / "config.toml"
        path.parent.mkdir(parents=True)
        old_toml = "\n".join([
            'model = "gpt-5"',
            "",
            "[mcp_servers.agent-babysitter]",
            'command = "python"',
            'args = ["old.py"]',
            "",
            "[mcp_servers.other]",
            'command = "x"',
            "",
        ])
        path.write_text(old_toml, encoding="utf-8")
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "codex", "--python", self.python]), 0)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("[mcp_servers.agent-babysitter]"), 1)
        self.assertIn("[mcp_servers.other]", text)
        self.assertIn('BABYSITTER_DIRECTOR = "codex"', text)
        import tomllib
        parsed = tomllib.loads(text)
        self.assertIn("agent-babysitter", parsed["mcp_servers"])
        self.assertIn("other", parsed["mcp_servers"])

    def test_auto_detect_does_not_false_positive_gemini(self) -> None:
        empty = Path(tempfile.mkdtemp(prefix="baby-empty2-"))
        old_path = os.environ.get("PATH", "")
        try:
            os.environ["PATH"] = ""
            self.assertEqual(installer_agents.detect_installed(empty), [])
            self.assertEqual(self._run(["--home", str(empty), "--python", self.python]), 0)
            found = installer_agents.detect_installed(empty)
            self.assertIn("antigravity", found)
            self.assertNotIn("gemini", found)
            self.assertFalse((empty / ".gemini" / "settings.json").exists())
        finally:
            os.environ["PATH"] = old_path
            shutil.rmtree(empty, ignore_errors=True)

    def test_doctor_catches_missing_zed_entry_and_verify_timeout(self) -> None:
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "zed", "--python", self.python]), 0)
        zed = self.home / ".config" / "zed" / "settings.json"
        zed.write_text("{}", encoding="utf-8")
        rc = self._run(["--home", str(self.home), "--agent", "zed", "--doctor", "--python", self.python])
        self.assertEqual(rc, 1)
        slow = self.home / "slow_mcp.py"
        slow.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")
        t0 = time.monotonic()
        ok, msg = installer_agents.verify_mcp(self.python, str(slow), timeout=0.5)
        self.assertFalse(ok)
        self.assertIn("timed out", msg)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_copy_tree_skips_pptx(self) -> None:
        src = self.home / "src"
        dest = self.home / "dest"
        src.mkdir()
        (src / "a.py").write_text("print(1)\n", encoding="utf-8")
        (src / "deck.ppt").write_text("junk", encoding="utf-8")
        installer_agents._copy_tree(src, dest)
        self.assertTrue((dest / "a.py").is_file())
        self.assertFalse((dest / "deck.ppt").exists())

    def test_dry_run_writes_nothing(self) -> None:
        rc = self._run(["--home", str(self.home), "--all", "--dry-run", "--python", self.python])
        self.assertEqual(rc, 0)
        self.assertFalse((self.home / ".agent-babysitter").exists())
        self.assertFalse((self.home / ".codex/config.toml").exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_doctor_reports_ok_after_install_and_fails_empty(self) -> None:
        empty = Path(tempfile.mkdtemp(prefix="baby-doc-"))
        try:
            rc = self._run(["--home", str(empty), "--agent", "codex", "--doctor", "--python", self.python])
            self.assertEqual(rc, 1)
        finally:
            shutil.rmtree(empty, ignore_errors=True)
        self._run(["--home", str(self.home), "--agent", "claude", "--agent", "codex", "--agent", "kimi", "--python", self.python])
        rc = self._run(["--home", str(self.home), "--agent", "claude", "--agent", "codex", "--agent", "kimi", "--doctor", "--python", self.python])
        self.assertEqual(rc, 0)

    def test_verify_mcp_handshake(self) -> None:
        ok, msg = installer_agents.verify_mcp(self.python, str(PLUGIN_DIR / "server" / "babysitter_mcp.py"))
        self.assertTrue(ok, msg)
        self.assertIn("17 tools", msg)
        ok2, msg2 = installer_agents.verify_mcp(self.python, str(self.home / "missing.py"))
        self.assertFalse(ok2)

    def test_antigravity_doctor_verifies_core_handshake(self) -> None:
        self.assertEqual(self._run(["--home", str(self.home), "--agent", "antigravity", "--python", self.python]), 0)
        cfg = json.loads(
            (self.home / ".gemini/config/plugins/agent-babysitter/mcp_config.json").read_text(encoding="utf-8")
        )
        self.assertEqual(cfg["mcpServers"]["babysitter"]["env"]["BABYSITTER_TOOLSET"], "core")
        buf = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(buf):
            rc = installer_agents.main([
                "--home", str(self.home), "--agent", "antigravity", "--doctor", "--python", self.python
            ])
        out = buf.getvalue()
        self.assertEqual(rc, 0, out)
        self.assertIn("MCP ok: agent-babysitter", out)
        self.assertIn("with 8 tools", out)

    def test_installer_scripts_are_thin_wrappers(self) -> None:
        sh = (PLUGIN_DIR / "scripts" / "install.sh").read_text(encoding="utf-8")
        ps = (PLUGIN_DIR / "scripts" / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("install_agents.py", sh)
        self.assertIn("install_agents.py", ps)
        self.assertIn("exit $LASTEXITCODE", ps)


class SwarmTests(unittest.TestCase):
    """Swarm mode: a group of workers that post to a board and DM each other."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.work = self.state / "work"
        self.work.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def _wait_status(self, m: SessionManager, sid: str, wanted: tuple[str, ...], timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sess = m.sessions.get(sid, {})
            if sess.get("status") in wanted:
                return sess
            await asyncio.sleep(0.02)
        raise AssertionError(f"session {sid} never reached {wanted}: {m.sessions.get(sid)}")

    async def _make_swarm(self, m: SessionManager, members: int = 2) -> dict:
        return await m.swarm_create(
            name="test-swarm",
            members=[
                {
                    "name": f"m{i}",
                    "provider": "mock",
                    "prompt": f"task-{i}",
                    "role": f"role-{i}",
                    "cwd": str(self.work),
                }
                for i in range(members)
            ],
            director="claude",
        )

    def test_create_persists_members_and_briefing(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            self.assertTrue(res["non_blocking"])
            self.assertEqual(len(res["members"]), 2)

            doc = json.loads((self.state / "swarms.json").read_text(encoding="utf-8"))
            swarm = doc["swarms"][res["swarm_id"]]
            self.assertEqual(sorted(swarm["members"]), ["m0", "m1"])
            self.assertEqual(swarm["director"], "claude")
            self.assertEqual(swarm["members"]["m0"]["role"], "role-0")

            # The prompt a member receives names its peers and the CLI to use.
            session = m.sessions[res["members"][0]["session_id"]]
            self.assertEqual(session["swarm_id"], res["swarm_id"])
            self.assertEqual(session["swarm_member"], "m0")
            await m.shutdown()

        asyncio.run(main())

    def test_briefing_names_peers_and_the_cli(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await self._make_swarm(m)
            briefing = m._swarm_briefing(
                m.swarm_store.find(list(m.swarm_store.swarms["swarms"])[0]),
                "m0",
                "role-0",
                [{"name": "m1", "role": "role-1"}],
                True,
            )
            self.assertIn("m1 (role-1)", briefing)
            self.assertIn("swarm_cli.py", briefing)
            self.assertIn("board-post", briefing)
            await m.shutdown()

        asyncio.run(main())

    def test_board_post_and_read_round_trip(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]

            posted = m.swarm_post(swarm_id, "found it", director="claude")
            self.assertIn("found it", posted["post"]["text"])

            board = m.swarm_board(swarm_id, director="claude")
            texts = [p["text"] for p in board["posts"]]
            self.assertIn("found it", texts)
            await m.shutdown()

        asyncio.run(main())

    def test_token_cost_caps_clip_logs_and_swarm_text(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            token = m.swarm_store.token_for(swarm_id, "m0")

            # Long board posts and DMs stay complete on disk but are clipped
            # and limited in director-facing responses.
            long_text = "x" * 3000
            for i in range(12):
                await m.swarm_call(token, "board_post", {"text": f"post-{i} " + long_text})
            board = m.swarm_board(swarm_id, director="claude")
            self.assertLessEqual(board["count"], 10)
            self.assertLessEqual(len(board["posts"][0]["text"]), 1000 + 60)
            self.assertIn("chars clipped", board["posts"][0]["text"])
            stored = m.swarm_store.find(swarm_id)["board"][-1]["text"]
            self.assertGreater(len(stored), 2000)

            await m.swarm_call(token, "dm_send", {"to": "director", "text": "dm " + long_text})
            inbox = m.swarm_inbox(swarm_id, director="claude")
            self.assertLessEqual(len(inbox["messages"][0]["text"]), 1000 + 60)
            self.assertGreater(len(m.swarm_store.find(swarm_id)["dms"][-1]["text"]), 2000)

            # Wake context only injects the last few posts, each clipped.
            context = m._swarm_context_block(m.swarm_store.find(swarm_id))
            self.assertLessEqual(context.count("[m0]"), 5)
            self.assertIn("chars clipped", context)
            self.assertLess(len(context), 5 * (800 + 80))

            # Log responses clip long event text and default to a shorter tail.
            sid = res["members"][0]["session_id"]
            for i in range(25):
                m._append_log(sid, {"kind": "assistant", "text": f"ev-{i} " + "y" * 1500})
            logs = m.logs(session_id=sid, director="claude")
            self.assertEqual(len(logs["events"]), 20)
            self.assertLessEqual(len(logs["events"][-1]["text"]), 500 + 60)
            self.assertIn("chars clipped", logs["events"][-1]["text"])
            await m.shutdown()

        asyncio.run(main())

    def test_dm_wakes_the_target_and_board_post_does_not(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            before = int(m.sessions[target].get("turns", 0))

            # A board post is passive: nobody wakes up. Post it the way a
            # worker does, through the swarm call path.
            token = m.swarm_store.token_for(swarm_id, "m0")
            await m.swarm_call(token, "board_post", {"text": "just a note"})
            await asyncio.sleep(0.3)
            self.assertEqual(int(m.sessions[target].get("turns", 0)), before)

            # A DM wakes the target for another turn.
            out = await m.swarm_dm(
                swarm_id, "m1", "please look at this", director="claude"
            )
            self.assertTrue(out["woken"])
            await self._wait_status(m, target, ("live",))
            self.assertEqual(
                int(m.sessions[target].get("turns", 0)),
                before + 1,
                "a DM must start exactly one more turn",
            )
            await m.shutdown()

        asyncio.run(main())

    def test_a_member_cannot_post_as_another_member(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            token = m.swarm_store.token_for(swarm_id, "m0")

            # Even if the payload claims another author, the token decides.
            await m.swarm_call(
                token, "board_post", {"text": "forged", "author": "m1", "from": "m1"}
            )
            board = m.swarm_board(swarm_id, director="claude")
            authors = [p["author"] for p in board["posts"] if p["text"] == "forged"]
            self.assertEqual(authors, ["m0"])
            await m.shutdown()

        asyncio.run(main())

    def test_a_dm_cannot_restart_a_stopped_member(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))
            await m.stop(session_id=target, director="claude", scope="all")

            out = await m.swarm_dm(swarm_id, "m1", "are you there?", director="claude")
            self.assertFalse(out["woken"])
            self.assertEqual(m.sessions[target]["status"], "stopped")
            await m.shutdown()

        asyncio.run(main())

    def test_a_dm_to_a_busy_member_is_delivered_when_it_frees_up(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))
            before = int(m.sessions[target].get("turns", 0))

            # The member is busy: the DM waits rather than being dropped.
            m.sessions[target]["status"] = "running"
            out = await m.swarm_dm(swarm_id, "m1", "when you are free", director="claude")
            self.assertFalse(out["woken"])

            # It comes back to live: the pending DM is delivered.
            m.sessions[target]["status"] = "live"
            await m._swarm_drain_pending(
                m.swarm_store.get(swarm_id), m.swarm_store.get(swarm_id)["members"]["m1"]
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if int(m.sessions[target].get("turns", 0)) > before:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(int(m.sessions[target].get("turns", 0)), before + 1)
            await m.shutdown()

        asyncio.run(main())

    def test_a_gated_dm_is_not_readable_until_it_is_approved(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            await m.swarm_dm(swarm_id, "m1", "run rm -rf build now", director="claude")
            pending = m.list_approvals(status_filter="pending", director="claude")
            self.assertEqual(len(pending["approvals"]), 1)
            approval = pending["approvals"][0]

            # Held: the recipient cannot read it yet.
            held = m.swarm_store.inbox(m.swarm_store.get(swarm_id), "m1")
            self.assertEqual(held, [])

            # Approving makes it readable and delivers it.
            await m.decide_approval(approval["approval_id"], "approve", director="claude")
            await self._wait_status(m, target, ("live",))
            await m.shutdown()

        asyncio.run(main())

    def test_a_denied_dm_is_never_readable(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            await m.swarm_dm(swarm_id, "m1", "run rm -rf build now", director="claude")
            pending = m.list_approvals(status_filter="pending", director="claude")
            approval = pending["approvals"][0]
            await m.decide_approval(approval["approval_id"], "deny", director="claude")

            # Denied: it stays out of the inbox for good, and the member lives.
            held = m.swarm_store.inbox(m.swarm_store.get(swarm_id), "m1")
            self.assertEqual(held, [])
            self.assertEqual(m.sessions[target]["status"], "live")
            await m.shutdown()

        asyncio.run(main())

    def test_approving_a_dm_never_resumes_a_missing_swarm(self) -> None:
        """A vanished swarm must not leave a member waiting to be restarted."""
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            await m.swarm_dm(swarm_id, "m1", "run rm -rf build now", director="claude")
            pending = m.list_approvals(status_filter="pending", director="claude")
            approval = pending["approvals"][0]

            # The swarm record disappears while the message waits.
            m.swarm_store.swarms["swarms"].pop(swarm_id, None)
            m.swarm_store.save()

            out = await m.decide_approval(
                approval["approval_id"], "approve", director="claude"
            )
            self.assertFalse(out["resumed"])
            self.assertEqual(m.sessions[target]["status"], "stopped")
            await m.shutdown()

        asyncio.run(main())

    def test_scope_all_does_not_grant_cross_director_writes(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]

            # Another director may look, but not write.
            listing = m.swarm_list(director="codex", scope="all")
            self.assertEqual(listing["count"], 1)
            with self.assertRaises(KeyError):
                await m.swarm_dm(
                    swarm_id, "m1", "not mine", director="codex", scope="all"
                )
            with self.assertRaises(KeyError):
                m.swarm_post(swarm_id, "not mine", director="codex", scope="all")
            with self.assertRaises(KeyError):
                await m.swarm_stop(swarm_id, director="codex", scope="all")
            await m.shutdown()

        asyncio.run(main())

    def test_worker_dm_uses_the_members_own_identity(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            token = m.swarm_store.token_for(swarm_id, "m0")
            self.assertTrue(token)

            out = await m.swarm_call(token, "board_post", {"text": "from m0"})
            self.assertEqual(out["post"]["author"], "m0")

            # A member cannot post as somebody else: the author comes from the token.
            other = m.swarm_store.token_for(swarm_id, "m1")
            self.assertNotEqual(token, other)
            out2 = await m.swarm_call(other, "board_post", {"text": "from m1"})
            self.assertEqual(out2["post"]["author"], "m1")
            await m.shutdown()

        asyncio.run(main())

    def test_swarm_token_cannot_reach_another_swarm(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            first = await self._make_swarm(m)
            second = await m.swarm_create(
                name="other",
                members=[{"name": "x", "provider": "mock", "prompt": "p", "cwd": str(self.work)}],
                director="claude",
            )
            token = m.swarm_store.token_for(first["swarm_id"], "m0")
            # The swarm is derived from the token, so a token cannot name another
            # swarm: the write lands in its own swarm and nowhere else.
            await m.swarm_call(token, "board_post", {"text": "only mine"})
            own = m.swarm_board(first["swarm_id"], director="claude")
            self.assertIn("only mine", [p["text"] for p in own["posts"]])
            other = m.swarm_board(second["swarm_id"], director="claude")
            self.assertNotIn("only mine", [p["text"] for p in other["posts"]])
            await m.shutdown()

        asyncio.run(main())

    def test_unknown_swarm_token_is_refused(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            with self.assertRaises(PermissionError):
                await m.swarm_call("not-a-real-token", "board_post", {"text": "x"})
            await m.shutdown()

        asyncio.run(main())

    def test_transient_read_error_does_not_wipe_swarms(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            await m.shutdown()
            before = (self.state / "swarms.json").read_text(encoding="utf-8")
            self.assertIn(res["swarm_id"], before)
            store_cls = m.swarm_store.__class__
            with mock.patch.object(Path, "open", side_effect=PermissionError("file is busy")):
                with self.assertRaises(OSError):
                    store_cls(self.state)
            self.assertEqual((self.state / "swarms.json").read_text(encoding="utf-8"), before)

        asyncio.run(main())

    def test_explicit_zero_turn_budget_clamps_to_one(self) -> None:
        store = SessionManager(state_dir=self.state).swarm_store
        swarm = store.create("zero", "claude", turn_budget=0)
        self.assertEqual(swarm["turn_budget"], 1)
        self.assertTrue(store.consume_turn(swarm))
        self.assertFalse(store.consume_turn(swarm))

    def test_worker_inbox_does_not_replay_read_messages(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m, members=1)
            swarm = m.swarm_store.get(res["swarm_id"])
            m.swarm_store.send_dm(swarm, "m1", "m0", "please check auth")
            token = m.swarm_store.token_for(res["swarm_id"], "m0")
            first = await m.swarm_call(token, "inbox", {})
            self.assertEqual([msg["text"] for msg in first["messages"]], ["please check auth"])
            second = await m.swarm_call(token, "inbox", {})
            self.assertEqual(second["messages"], [])
            await m.shutdown()

        asyncio.run(main())

    def test_risky_dm_pauses_for_approval_instead_of_running(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            out = await m.swarm_dm(
                swarm_id, "m1", "now run rm -rf build", director="claude"
            )
            self.assertFalse(out["woken"])
            session = m.sessions[target]
            self.assertEqual(session["status"], "waiting_approval")
            self.assertTrue(session["pending_approval_id"])

            pending = m.list_approvals(status_filter="pending", director="claude")
            self.assertEqual(len(pending["approvals"]), 1)
            approval = pending["approvals"][0]
            self.assertEqual(approval["action_type"], "swarm_dm")

            # Denying it must not kill the member: it goes back to live.
            await m.decide_approval(approval["approval_id"], "deny", director="claude")
            self.assertEqual(m.sessions[target]["status"], "live")
            await m.shutdown()

        asyncio.run(main())

    def test_approving_a_gated_dm_resumes_the_member(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            await m.swarm_dm(swarm_id, "m1", "please rm -rf the build dir", director="claude")
            pending = m.list_approvals(status_filter="pending", director="claude")
            approval = pending["approvals"][0]
            await m.decide_approval(approval["approval_id"], "approve", director="claude")
            await self._wait_status(m, target, ("live",))
            self.assertGreater(int(m.sessions[target].get("turns", 0)), 0)
            await m.shutdown()

        asyncio.run(main())

    def test_turn_budget_closes_the_swarm(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await m.swarm_create(
                name="tiny",
                members=[{"name": "m0", "provider": "mock", "prompt": "p", "cwd": str(self.work)}],
                director="claude",
                turn_budget=1,
            )
            swarm_id = res["swarm_id"]
            target = res["members"][0]["session_id"]
            await self._wait_status(m, target, ("live",))

            first = await m.swarm_dm(swarm_id, "m0", "one", director="claude")
            self.assertTrue(first["woken"])
            await self._wait_status(m, target, ("live",))

            second = await m.swarm_dm(swarm_id, "m0", "two", director="claude")
            self.assertFalse(second["woken"])
            swarm = m.swarm_store.get(swarm_id)
            self.assertTrue(swarm["closed"])
            await m.shutdown()

        asyncio.run(main())

    def test_held_dm_does_not_consume_turn_budget(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await m.swarm_create(
                name="budget",
                members=[{"name": "m0", "provider": "mock", "prompt": "p", "cwd": str(self.work)}],
                director="claude",
                turn_budget=1,
            )
            swarm_id = res["swarm_id"]
            target = res["members"][0]["session_id"]
            await self._wait_status(m, target, ("live",))

            out = await m.swarm_dm(swarm_id, "m0", "run rm -rf build", director="claude")
            self.assertFalse(out["woken"])
            self.assertEqual(m.swarm_store.get(swarm_id)["turns_used"], 0)
            approval = m.list_approvals(status_filter="pending", director="claude")["approvals"][0]
            await m.decide_approval(approval["approval_id"], "deny", director="claude")
            self.assertEqual(m.swarm_store.get(swarm_id)["turns_used"], 0)
            self.assertFalse(m.swarm_store.get(swarm_id)["closed"])

            # Approving a gated DM charges exactly the one turn it runs.
            await m.swarm_dm(swarm_id, "m0", "run rm -rf build", director="claude")
            approval = m.list_approvals(status_filter="pending", director="claude")["approvals"][0]
            await m.decide_approval(approval["approval_id"], "approve", director="claude")
            await self._wait_status(m, target, ("live",))
            self.assertEqual(m.swarm_store.get(swarm_id)["turns_used"], 1)
            await m.shutdown()

        asyncio.run(main())

    def test_director_scoping_hides_other_directors_swarms(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await self._make_swarm(m)
            mine = m.swarm_list(director="claude")
            self.assertEqual(mine["count"], 1)
            theirs = m.swarm_list(director="codex")
            self.assertEqual(theirs["count"], 0)
            every = m.swarm_list(director="codex", scope="all")
            self.assertEqual(every["count"], 1)
            await m.shutdown()

        asyncio.run(main())

    def test_worker_can_dm_the_director(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            token = m.swarm_store.token_for(res["swarm_id"], "m0")
            out = await m.swarm_call(token, "dm_send", {"to": "director", "text": "need a human"})
            self.assertTrue(out["ok"])
            inbox = m.swarm_inbox(res["swarm_id"], director="claude")
            self.assertEqual(inbox["count"], 1)
            self.assertEqual(inbox["messages"][0]["text"], "need a human")
            await m.shutdown()

        asyncio.run(main())

    def test_swarm_member_goes_live_not_completed(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            sid = res["members"][0]["session_id"]
            sess = await self._wait_status(m, sid, ("live",))
            self.assertEqual(sess["status"], "live")
            self.assertIsNone(sess["finished_at"])
            # A live member is not a completion, so it must not flood the inbox.
            self.assertEqual(m.inbox()["count"], 0)
            await m.shutdown()

        asyncio.run(main())

    def test_idle_swarm_is_swept_and_its_members_retired(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            sid = res["members"][0]["session_id"]
            await self._wait_status(m, sid, ("live",))
            await m.update_config(swarm_idle_timeout=1)
            # Backdate the swarm so it looks quiet past the timeout.
            m.swarm_store.get(res["swarm_id"])["last_activity"] = "2000-01-01T00:00:00+00:00"
            closed = await m.sweep_idle_swarms()
            self.assertIn(res["swarm_id"], closed)
            self.assertEqual(m.sessions[sid]["status"], "stopped")
            await m.shutdown()

        asyncio.run(main())

    def test_stop_closes_the_swarm_and_stops_members(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            sid = res["members"][0]["session_id"]
            await self._wait_status(m, sid, ("live",))
            out = await m.swarm_stop(res["swarm_id"], director="claude")
            self.assertIn(sid, out["stopped"])
            self.assertTrue(m.swarm_store.get(res["swarm_id"])["closed"])
            await m.shutdown()

        asyncio.run(main())

    def test_worker_cannot_read_another_members_token(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            token = m.swarm_store.token_for(res["swarm_id"], "m0")
            # The token file is separate from the board data the board reads.
            board_doc = json.loads((self.state / "swarms.json").read_text(encoding="utf-8"))
            self.assertNotIn(token, json.dumps(board_doc))
            await m.shutdown()

        asyncio.run(main())

    def test_providers_report_resume_support(self) -> None:
        self.assertTrue(providers.supports_resume("claude"))
        self.assertTrue(providers.supports_resume("codex"))
        self.assertTrue(providers.supports_resume("mimo"))
        self.assertFalse(providers.supports_resume("kilo"))
        self.assertFalse(providers.supports_resume("nope-not-a-provider"))

    def test_roster_and_tokens_exist_before_any_worker_starts(self) -> None:
        """A member whose first turn begins early must still find its peers.

        The roster and every token are registered before the first worker is
        spawned, so a DM to a peer that has not started yet still resolves.
        """
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await m.swarm_create(
                name="ordering",
                members=[
                    {"name": "a", "provider": "mock", "prompt": "p", "cwd": str(self.work)},
                    {"name": "b", "provider": "mock", "prompt": "p", "cwd": str(self.work)},
                ],
                director="claude",
            )
            swarm = m.swarm_store.get(res["swarm_id"])
            # Both members are on the roster, and both have a token, even
            # though their sessions were spawned one after the other.
            self.assertEqual(sorted(swarm["members"]), ["a", "b"])
            for name in ("a", "b"):
                self.assertTrue(m.swarm_store.token_for(res["swarm_id"], name))
            # The session a member runs is tagged, so its process gets a token.
            for member in swarm["members"].values():
                session = m.sessions[member["session_id"]]
                self.assertEqual(session["swarm_id"], res["swarm_id"])
                self.assertEqual(session["swarm_member"], member["name"])
                self.assertTrue(m._swarm_env_for(session))
            await m.shutdown()

        asyncio.run(main())

    def test_idle_sweep_skips_a_swarm_with_an_active_turn(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            sid = res["members"][0]["session_id"]
            await self._wait_status(m, sid, ("live",))
            await m.update_config(swarm_idle_timeout=1)
            swarm = m.swarm_store.get(res["swarm_id"])
            swarm["last_activity"] = "2000-01-01T00:00:00+00:00"
            # A long-running turn is activity even if last_activity is stale.
            m.sessions[sid]["status"] = "running"
            closed = await m.sweep_idle_swarms()
            self.assertNotIn(res["swarm_id"], closed)
            self.assertFalse(swarm["closed"])
            m.sessions[sid]["status"] = "live"
            await m.shutdown()

        asyncio.run(main())

    def test_closed_swarm_rejects_post_and_dm(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            await self._wait_status(m, res["members"][1]["session_id"], ("live",))
            await m.swarm_stop(swarm_id, director="claude")
            with self.assertRaises(ValueError):
                m.swarm_post(swarm_id, "too late", director="claude")
            with self.assertRaises(ValueError):
                await m.swarm_dm(swarm_id, "m1", "too late", director="claude")
            await m.shutdown()

        asyncio.run(main())

    def test_trusted_panel_dm_is_not_gated(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))
            out = await m.swarm_dm(
                swarm_id, "m1", "run rm -rf build now", trusted=True
            )
            self.assertTrue(out["woken"])
            self.assertEqual(
                m.list_approvals(status_filter="pending", director="claude")["count"], 0
            )
            await self._wait_status(m, target, ("live",))
            await m.shutdown()

        asyncio.run(main())

    def test_denying_a_gated_dm_drains_other_pending_messages(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))
            before = int(m.sessions[target].get("turns", 0))

            await m.swarm_dm(swarm_id, "m1", "run rm -rf build now", director="claude")
            # The member is paused on approval, so this one queues behind it.
            await m.swarm_dm(swarm_id, "m1", "status?", director="claude")
            pending = m.list_approvals(status_filter="pending", director="claude")
            self.assertEqual(len(pending["approvals"]), 1)
            await m.decide_approval(
                pending["approvals"][0]["approval_id"], "deny", director="claude"
            )
            await self._wait_status(m, target, ("live",))
            self.assertGreater(int(m.sessions[target].get("turns", 0)), before)
            inbox = m.swarm_store.inbox(m.swarm_store.get(swarm_id), "m1")
            texts = [msg["text"] for msg in inbox]
            self.assertIn("status?", texts)
            self.assertNotIn("run rm -rf build now", texts)
            await m.shutdown()

        asyncio.run(main())

    def test_swarm_list_normalizes_director(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            await self._make_swarm(m)
            self.assertEqual(m.swarm_list(director="Claude")["count"], 1)
            await m.shutdown()

        asyncio.run(main())

    def test_failed_creation_revokes_minted_tokens(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            real_spawn = m.spawn
            calls = {"n": 0}

            async def flaky_spawn(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("boom")
                return await real_spawn(*args, **kwargs)

            m.spawn = flaky_spawn  # type: ignore[method-assign]
            with self.assertRaises(RuntimeError):
                await self._make_swarm(m)
            self.assertEqual(m.swarm_store.tokens, {})
            swarm = list(m.swarm_store.swarms["swarms"].values())[0]
            self.assertTrue(swarm["closed"])
            sid = swarm["members"]["m0"]["session_id"]
            self.assertEqual(m.sessions[sid]["status"], "stopped")
            await m.shutdown()

        asyncio.run(main())

    def test_a_risky_dm_to_a_busy_member_is_held_for_approval(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            m.sessions[target]["status"] = "running"
            out = await m.swarm_dm(swarm_id, "m1", "run rm -rf build now", director="claude")
            self.assertFalse(out["woken"])
            self.assertTrue(out["message"]["held"])
            self.assertEqual(m.sessions[target]["status"], "running")
            self.assertEqual(m.swarm_store.inbox(m.swarm_store.get(swarm_id), "m1"), [])
            approval = m.list_approvals(status_filter="pending", director="claude")["approvals"][0]

            # Approving while the member is busy defers delivery; it does not
            # interrupt the running turn.
            out2 = await m.decide_approval(approval["approval_id"], "approve", director="claude")
            self.assertFalse(out2["resumed"])
            self.assertEqual(m.sessions[target]["status"], "running")
            msg = next(x for x in m.swarm_store.get(swarm_id)["dms"] if x["id"] == out["message"]["id"])
            self.assertFalse(msg["held"])
            self.assertFalse(msg["read"])
            self.assertTrue(msg["approved"])

            before = int(m.sessions[target].get("turns", 0))
            m.sessions[target]["status"] = "live"
            await m._swarm_drain_pending(
                m.swarm_store.get(swarm_id), m.swarm_store.get(swarm_id)["members"]["m1"]
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and int(m.sessions[target].get("turns", 0)) <= before:
                await asyncio.sleep(0.02)
            self.assertEqual(int(m.sessions[target].get("turns", 0)), before + 1)
            await self._wait_status(m, target, ("live",))
            await m.shutdown()

        asyncio.run(main())

    def test_a_trusted_panel_dm_to_a_busy_member_is_not_gated_on_drain(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m)
            swarm_id = res["swarm_id"]
            target = res["members"][1]["session_id"]
            await self._wait_status(m, target, ("live",))

            m.sessions[target]["status"] = "running"
            out = await m.swarm_dm(
                swarm_id, "m1", "run rm -rf build now", trusted=True
            )
            self.assertFalse(out["woken"])
            self.assertFalse(out["message"]["held"])
            self.assertTrue(out["message"].get("trusted"))
            self.assertEqual(
                m.list_approvals(status_filter="pending", director="claude")["count"], 0
            )

            before = int(m.sessions[target].get("turns", 0))
            m.sessions[target]["status"] = "live"
            await m._swarm_drain_pending(
                m.swarm_store.get(swarm_id), m.swarm_store.get(swarm_id)["members"]["m1"]
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and int(m.sessions[target].get("turns", 0)) <= before:
                await asyncio.sleep(0.02)
            self.assertEqual(int(m.sessions[target].get("turns", 0)), before + 1)
            self.assertEqual(
                m.list_approvals(status_filter="pending", director="claude")["count"], 0
            )
            await self._wait_status(m, target, ("live",))
            await m.shutdown()

        asyncio.run(main())

    def test_shutdown_stops_director_owned_sessions(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)

            async def slow(session_id, prompt, token=None):
                await asyncio.sleep(5)

            m._execute_mock_turn = slow  # type: ignore[method-assign]
            spawned = await m.spawn(
                [{"provider": "mock", "prompt": "work", "cwd": str(self.work)}],
                director="claude",
            )
            sid = spawned["sessions"][0]["id"]
            await self._wait_status(m, sid, ("running",))
            await m.shutdown()
            self.assertEqual(m.sessions[sid]["status"], "stopped")

        asyncio.run(main())

    def test_direct_send_respects_swarm_budget_and_closed_state(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m, members=1)
            swarm_id = res["swarm_id"]
            sid = res["members"][0]["session_id"]
            await self._wait_status(m, sid, ("live",))

            await m.send(prompt="next piece", session_id=sid, director="claude")
            await self._wait_status(m, sid, ("live",))
            self.assertEqual(m.swarm_store.get(swarm_id)["turns_used"], 1)

            await m.swarm_stop(swarm_id, director="claude")
            with self.assertRaises(RuntimeError):
                await m.send(prompt="after close", session_id=sid, director="claude")
            self.assertEqual(m.sessions[sid]["status"], "stopped")

            res2 = await m.swarm_create(
                name="budget",
                members=[{"name": "solo", "provider": "mock", "prompt": "p", "cwd": str(self.work)}],
                director="claude",
                turn_budget=1,
            )
            sid2 = res2["members"][0]["session_id"]
            await self._wait_status(m, sid2, ("live",))
            await m.swarm_dm(res2["swarm_id"], "solo", "one", director="claude")
            await self._wait_status(m, sid2, ("live",))
            with self.assertRaises(RuntimeError):
                await m.send(prompt="two", session_id=sid2, director="claude")
            self.assertTrue(m.swarm_store.get(res2["swarm_id"])["closed"])
            await m.shutdown()

        asyncio.run(main())

    def test_director_name_is_reserved_for_the_owner(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            with self.assertRaises(ValueError):
                await m.swarm_create(
                    name="bad",
                    members=[{
                        "name": "director", "provider": "mock", "prompt": "p", "cwd": str(self.work),
                    }],
                    director="claude",
                )
            self.assertEqual(m.swarm_list(director="claude")["count"], 0)
            await m.shutdown()

        asyncio.run(main())

    def test_a_silent_turn_does_not_repost_the_previous_reply(self) -> None:
        async def main() -> None:
            m = SessionManager(state_dir=self.state)
            res = await self._make_swarm(m, members=1)
            swarm_id = res["swarm_id"]
            sid = res["members"][0]["session_id"]
            await self._wait_status(m, sid, ("live",))
            swarm = m.swarm_store.get(swarm_id)
            original = [p["text"] for p in swarm["board"] if p["author"] == "m0"]
            self.assertEqual(len(original), 1)

            async def silent(session_id, prompt, token=None):
                session = m.sessions[session_id]
                if token is not None and session.get("turn_token") != token:
                    return
                session["status"] = "live"
                await m._swarm_after_turn(session, 0)

            m._execute_mock_turn = silent  # type: ignore[method-assign]
            await m.swarm_dm(swarm_id, "m0", "say nothing", director="claude")
            await self._wait_status(m, sid, ("live",))
            swarm = m.swarm_store.get(swarm_id)
            self.assertEqual([p["text"] for p in swarm["board"] if p["author"] == "m0"], original)
            await m.shutdown()

        asyncio.run(main())


class McpConfigScopeTests(unittest.TestCase):
    """The root .mcp.json is read in two scopes: plugin and project.

    `${CLAUDE_PLUGIN_ROOT}` is only defined in plugin scope. In project scope
    (the repo checkout) it expands to nothing, so a bare `${CLAUDE_PLUGIN_ROOT}`
    hands Python a literal path and the server dies with CONNECTION_CLOSED.
    The `${VAR:-default}` form keeps both scopes launchable.
    """

    ROOT_MCP = (PLUGIN_DIR / ".mcp.json").read_text(encoding="utf-8")

    def _args(self, raw: str) -> list:
        data = json.loads(raw)
        return list(data["mcpServers"]["agent-babysitter"]["args"])

    def test_root_mcp_json_uses_a_defaulted_plugin_root(self) -> None:
        for arg in self._args(self.ROOT_MCP):
            self.assertNotIn(
                "${CLAUDE_PLUGIN_ROOT}",
                arg,
                "a bare ${CLAUDE_PLUGIN_ROOT} breaks the project scope",
            )
            if "CLAUDE_PLUGIN_ROOT" in arg:
                self.assertIn("${CLAUDE_PLUGIN_ROOT:-", arg)

    def test_root_mcp_json_resolves_in_both_scopes(self) -> None:
        for arg in self._args(self.ROOT_MCP):
            # Project scope: the variable is unset, so the default carries the path.
            expanded = arg.replace("${CLAUDE_PLUGIN_ROOT:-.}", ".")
            self.assertTrue(expanded.endswith("server/babysitter_mcp.py"))
            self.assertTrue((PLUGIN_DIR / expanded.lstrip("./")).is_file())

    def test_installer_writes_the_same_defaulted_path(self) -> None:
        entry = installer_agents._mcp_entry("python", "${CLAUDE_PLUGIN_ROOT:-.}/server/babysitter_mcp.py")
        self.assertIn("${CLAUDE_PLUGIN_ROOT:-", entry["args"][0])

    def test_installed_claude_plugin_config_is_scope_safe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="baby-mcpscope-") as tmp:
            path = Path(tmp) / ".mcp.json"
            installer_agents._write_claude_plugin_config(path, sys.executable, False)
            args = self._args(path.read_text(encoding="utf-8"))
            for arg in args:
                self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", arg)
                self.assertIn("${CLAUDE_PLUGIN_ROOT:-", arg)


class BoardAssetTests(unittest.TestCase):
    CSS = (PLUGIN_DIR / "sidecars" / "board" / "styles.css").read_text(encoding="utf-8")
    HTML = (PLUGIN_DIR / "sidecars" / "board" / "index.html").read_text(encoding="utf-8")
    APP_JS = (PLUGIN_DIR / "sidecars" / "board" / "app.js").read_text(encoding="utf-8")
    SWARM_JS = (PLUGIN_DIR / "sidecars" / "board" / "swarm_panel.js").read_text(encoding="utf-8")
    PROCESS_JS = (PLUGIN_DIR / "sidecars" / "board" / "process_view.js").read_text(encoding="utf-8")
    JS = APP_JS + "\n" + SWARM_JS + "\n" + PROCESS_JS
    STATE_JS = (PLUGIN_DIR / "sidecars" / "board" / "state.mjs").read_text(encoding="utf-8")

    @staticmethod
    def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
        h = hex_color.lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

    @classmethod
    def _contrast(cls, a: str, b: str) -> float:
        def lum(hex_color: str) -> float:
            r, g, bl = [c / 255 for c in cls._hex_to_rgb(hex_color)]
            def f(c: float) -> float:
                return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(bl)
        la, lb = lum(a), lum(b)
        hi, lo = max(la, lb), min(la, lb)
        return (hi + 0.05) / (lo + 0.05)

    def _theme_vars(self, selector_pattern: str) -> dict[str, str]:
        m = re.search(selector_pattern, self.CSS, re.S)
        self.assertIsNotNone(m, selector_pattern)
        block = m.group(1)
        return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{3,6})", block))

    def test_no_host_variable_leakage(self) -> None:
        self.assertNotIn("var(--background", self.CSS)
        self.assertNotIn("var(--foreground", self.CSS)
        self.assertIn('html[data-theme="dark"]', self.CSS)
        self.assertIn('html[data-theme="light"]', self.CSS)
        # Antigravity's preload.js sets host design tokens inline on <html>
        # (--muted, --border, --accent, --warning, --success, ...). Our tokens
        # must be namespaced so the host cannot override them.
        for colliding in ("muted", "border", "accent", "success", "warning", "purple",
                          "surface", "sunken", "bg", "fg", "font", "mono"):
            self.assertIsNone(
                re.search(rf"(?<![\w-])--{colliding}\s*:", self.CSS),
                f"unprefixed CSS variable --{colliding} would collide with Antigravity host tokens",
            )
            self.assertNotIn(f"var(--{colliding},", self.CSS)
            self.assertNotIn(f"var(--{colliding})", self.CSS)
        self.assertIn("--ab-muted", self.CSS)
        # Body colors must beat the host preload's inline style on <body>.
        body_rule = re.search(r"body\s*\{(.*?)\}", self.CSS, re.S).group(1)
        self.assertIn("background: var(--ab-bg) !important", body_rule)
        self.assertIn("color: var(--ab-fg) !important", body_rule)

    def test_light_and_dark_theme_contrast(self) -> None:
        light = self._theme_vars(r"html\[data-theme=\"light\"\]\s*\{(.*?)\n\}")
        dark_block = re.search(r'html\[data-theme="dark"\]\s*\{(.*?)\n\}', self.CSS, re.S)
        self.assertIsNotNone(dark_block)
        dark = dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{3,6})", dark_block.group(1)))
        for name, tokens in (("light", light), ("dark", dark)):
            self.assertIn("ab-bg", tokens)
            self.assertIn("ab-fg", tokens)
            self.assertGreaterEqual(self._contrast(tokens["ab-fg"], tokens["ab-bg"]), 4.5, f"{name} fg/bg")
            self.assertGreaterEqual(self._contrast(tokens["ab-muted"], tokens["ab-surface"]), 4.5, f"{name} muted/surface")
            self.assertGreaterEqual(self._contrast(tokens["ab-muted"], tokens["ab-bg"]), 4.5, f"{name} muted/bg")
            for status in ("accent", "success", "warning", "danger", "purple", "live"):
                self.assertGreaterEqual(
                    self._contrast(tokens[f"ab-{status}"], tokens["ab-surface"]), 4.5, f"{name} {status}/surface"
                )
                self.assertGreaterEqual(
                    self._contrast(tokens[f"ab-{status}"], tokens["ab-bg"]), 4.5, f"{name} {status}/bg"
                )
            for key in ("claude", "codex", "opencode", "kimi", "minimax", "pi", "omp", "hermes",
                        "openclaw", "copilot", "cursor", "agy", "gemini", "qwen", "qoder",
                        "codebuddy", "kilo", "cline", "continue", "crush", "aider", "goose",
                        "amp", "droid", "openhands", "grok", "mimo", "mock"):
                self.assertIn(f"ab-p-{key}", tokens, f"{name} missing provider color {key}")
                self.assertGreaterEqual(
                    self._contrast(tokens[f"ab-p-{key}"], tokens["ab-surface"]), 3.0,
                    f"{name} provider {key} contrast",
                )
                # Tinted badge background (14% provider color over surface) must meet AA.
                fg = self._hex_to_rgb(tokens[f"ab-p-{key}"])
                bg = self._hex_to_rgb(tokens["ab-surface"])
                tint = tuple(round(0.14 * f + 0.86 * b) for f, b in zip(fg, bg))
                tint_hex = "#" + "".join(f"{c:02x}" for c in tint)
                self.assertGreaterEqual(
                    self._contrast(tokens[f"ab-p-{key}"], tint_hex), 4.5,
                    f"{name} provider {key} tinted badge contrast",
                )
            self.assertIn("ab-warning-on", tokens)
            self.assertGreaterEqual(
                self._contrast(tokens["ab-warning-on"], tokens["ab-warning"]), 4.5,
                f"{name} warning button contrast",
            )
            for key in ("ab-turn-bg", "ab-tool-bg", "ab-code-bg", "ab-gate-bg"):
                self.assertIn(key, tokens, f"{name} missing process token {key}")
            self.assertGreaterEqual(
                self._contrast(tokens["ab-code-fg"], tokens["ab-code-bg"]), 4.5,
                f"{name} code foreground contrast",
            )
            for bg_key in ("ab-turn-bg", "ab-tool-bg", "ab-gate-bg"):
                self.assertGreaterEqual(
                    self._contrast(tokens["ab-fg"], tokens[bg_key]), 4.5,
                    f"{name} foreground on {bg_key}",
                )

    def test_every_provider_has_badge_rule(self) -> None:
        for name in providers.list_provider_names():
            self.assertIn(f'.provider-badge[data-provider="{name}"]', self.CSS, name)

    def test_resting_state_colors_not_hover_dependent(self) -> None:
        # Base row has explicit surface/foreground/border; status variants style
        # border/background at rest; hover never introduces the only color rule.
        self.assertRegex(self.CSS, r"\.row\s*\{[^}]*background:\s*var\(--ab-surface\)")
        self.assertRegex(self.CSS, r"\.row\s*\{[^}]*color:\s*var\(--ab-fg\)")
        for status in ("running", "queued", "waiting_approval", "live", "completed", "failed", "stopped"):
            self.assertIn(f'.row[data-status="{status}"]', self.CSS)
        self.assertIn(":focus-visible", self.CSS)
        self.assertIn("prefers-reduced-motion", self.CSS)
        # Ensure no rule hides status colors behind :hover only.
        for line in self.CSS.splitlines():
            if ":hover" in line and "border-left-color" in line:
                self.fail(f"hover-only status border found: {line}")

    def test_html_has_new_controls_and_no_static_old_legend(self) -> None:
        for needle in ("update-banner", "btn-install-update", "btn-theme", "btn-density", "version-tag", "legend-body"):
            self.assertIn(needle, self.HTML)
        self.assertNotIn("<th>Claude Code</th>", self.HTML)

    def test_js_wiring_and_no_stale_symbols(self) -> None:
        self.assertIn("invalidatePaint", self.JS)
        self.assertIn("update_apply", self.JS)
        self.assertIn("babysitter-theme", self.JS)
        self.assertIn("babysitter-density", self.JS)
        self.assertIn("legend-models", self.JS)
        self.assertIn("Models [", self.JS)
        self.assertIn("director-badge", self.JS)
        self.assertIn("director-badge", self.CSS)
        self.assertIn("director", self.STATE_JS)
        self.assertIn('html[data-density="compact"]', self.CSS)
        self.assertIn("data.patchTick", self.JS) if "data.patchTick" in self.JS else self.assertIn("paintTick", self.JS)
        self.assertIn("providers", self.STATE_JS)
        for stale in (r"\bFLAGS\b", r"\bUNAVAILABLE\b", r"\bDEFAULT_MODE\b", r"\bPROVIDERS\b"):
            self.assertIsNone(re.search(stale, self.JS), f"stale symbol {stale} still referenced")
        # Theme detection must not sniff body background luminance anymore.
        self.assertNotIn("getComputedStyle(document.body).backgroundColor", self.JS)
        # JS syntax check.
        for script in ("app.js", "swarm_panel.js", "process_view.js"):
            proc = subprocess.run(["node", "--check", str(PLUGIN_DIR / "sidecars" / "board" / script)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = subprocess.run(["node", "--check", str(PLUGIN_DIR / "sidecars" / "board" / "state.mjs")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = subprocess.run(["node", "--check", str(PLUGIN_DIR / "sidecars" / "board" / "main.mjs")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_process_timeline_is_wired_through_the_board(self) -> None:
        # The process drawer loads the timeline renderer before the swarm panel
        # and app, serves it, and uses structured log fields + filters.
        self.assertIn('src="/process_view.js"', self.HTML)
        self.assertLess(self.HTML.index('/process_view.js'), self.HTML.index('/swarm_panel.js'))
        main_js = (PLUGIN_DIR / "sidecars" / "board" / "main.mjs").read_text(encoding="utf-8")
        self.assertIn("/process_view.js", main_js)
        self.assertIn("patchProcessView", self.APP_JS)
        self.assertIn("process-filter", self.APP_JS)
        self.assertIn("process-timeline", self.PROCESS_JS)
        self.assertIn("splitCodeFences", self.PROCESS_JS)
        self.assertIn("classifyProcessEvent", self.APP_JS)
        self.assertIn("--ab-turn-bg", self.CSS)
        self.assertIn(".process-controls", self.CSS)
        self.assertIn(".ev-tool", self.CSS)
        self.assertIn("logSizes", self.STATE_JS)
        self.assertIn("usage-pill", self.APP_JS)
        self.assertIn("ev-usage", self.PROCESS_JS)

    def test_main_sidecar_forwards_update_actions(self) -> None:
        main_js = (PLUGIN_DIR / "sidecars" / "board" / "main.mjs").read_text(encoding="utf-8")
        self.assertIn("update_apply", main_js)
        self.assertIn("update_check", main_js)
        self.assertIn("'update'", main_js)

    def test_swarm_tab_is_wired_through_the_board(self) -> None:
        # The Swarm tab needs markup, a render path, and daemon actions.
        self.assertIn("tab-swarm", self.HTML)
        self.assertIn("swarm-panel", self.HTML)
        self.assertIn("n-swarm", self.HTML)
        self.assertIn("renderSwarmPanel", self.JS)
        self.assertIn("swarm_board_post", self.JS)
        self.assertIn("swarm_dm", self.JS)
        self.assertIn("swarms", self.STATE_JS)
        # Held/refused DMs must stay out of the director's message list, and
        # live swarm members count as active.
        self.assertIn("!d.held && !d.refused", self.JS)
        self.assertIn("c.running + c.queued + c.waiting_approval + c.live", self.JS)
        main_js = (PLUGIN_DIR / "sidecars" / "board" / "main.mjs").read_text(encoding="utf-8")
        for action in ("swarm_board_post", "swarm_dm", "swarm_stop", "swarm_board"):
            self.assertIn(action, main_js)

    def test_swarm_styles_use_the_namespaced_token_namespace(self) -> None:
        # Every custom property the swarm panel uses must be --ab-* prefixed,
        # or the host page's inline tokens would override it.
        block = re.search(r"/\* --- Swarm panel --- \*/(.*)$", self.CSS, re.S)
        self.assertIsNotNone(block)
        for name in re.findall(r"var\((--[a-z0-9-]+)", block.group(1)):
            self.assertTrue(name.startswith("--ab-"), f"swarm CSS uses non-namespaced {name}")

    def test_swarm_composer_survives_a_poll(self) -> None:
        """The board polls every two seconds; that must not steal the caret.

        The composer therefore lives beside the rebuilt body, not inside it,
        and the render path only patches it.
        """
        html = self.HTML
        self.assertIn('id="swarm-body"', html)
        self.assertIn('id="swarm-composer"', html)
        # The composer is a sibling of the rebuilt body.
        composer_pos = html.index('id="swarm-composer"')
        body_pos = html.index('id="swarm-body"')
        self.assertNotEqual(composer_pos, body_pos)
        self.assertNotIn('id="swarm-composer"', html[body_pos:composer_pos])

        # The render path rebuilds the body, and patches the composer.
        self.assertIn("const host = $('#swarm-body')", self.JS)
        self.assertIn("function renderSwarmComposer(", self.JS)
        # The composer host is only emptied when it is first created.
        composer = re.search(
            r"function renderSwarmComposer\(swarm\) \{.*?\n\}", self.JS, re.S
        )
        self.assertIsNotNone(composer)
        body = composer.group(0)
        self.assertIn("if (!state.swarmInput) {", body)
        self.assertIn("host.textContent = ''", body)
        # The textContent reset must be inside the create-once branch.
        reset_at = body.index("host.textContent = ''")
        create_at = body.index("if (!state.swarmInput) {")
        self.assertLess(create_at, reset_at)
        # And the composer is never cleared once it exists.
        self.assertEqual(body.count("host.textContent = ''"), 1)

    def test_swarm_draft_is_bound_to_its_swarm(self) -> None:
        """A draft must never be sent to a different swarm."""
        self.assertIn("swarmDraftSwarm", self.JS)
        # Switching swarms clears the draft and its DM target.
        self.assertRegex(
            self.JS,
            re.compile(
                r"state\.swarmDraftSwarm !== picker\.value.*?state\.swarmDraft = ''",
                re.S,
            ),
        )
        # A failed send keeps the draft.
        send = re.search(r"async function submitSwarmMessage\(swarm\) \{.*?\n\}", self.JS, re.S)
        self.assertIsNotNone(send)
        body = send.group(0)
        clear_at = body.index("state.swarmDraft = ''")
        post_at = body.index("await postAction(payload)")
        self.assertLess(post_at, clear_at, "the draft must be cleared only after a successful send")


if __name__ == "__main__":
    unittest.main(verbosity=2)
