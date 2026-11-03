"""Saved-snapshot, offline Codex CLI unattended failure drills."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from india_trader.ai_provider import AIProviderError, CodexCLIAdapter
from tests.a8_snapshot import SCHEMA, SPEC, prompt_and_expected


class A8CodexUnattendedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.prompt, self.expected = prompt_and_expected()

    def _adapter(self, exec_run, login_status="Logged in using ChatGPT"):
        def run(command, **options):
            if command[1:3] == ["login", "status"]:
                return subprocess.CompletedProcess(command, 0, login_status, "")
            return exec_run(command, **options)
        return CodexCLIAdapter(Path(self.temp.name), executable="codex.exe", run=run)

    def _invoke(self, adapter):
        return adapter.invoke(SPEC, self.prompt, SCHEMA, 2000)

    def test_saved_snapshot_success_is_read_only_and_structured(self):
        observed = {}

        def exec_run(command, **options):
            observed.update(command=command, options=options)
            Path(command[command.index("--output-last-message") + 1]).write_text(
                json.dumps(self.expected), encoding="utf-8")
            stream = json.dumps({"type": "turn.completed", "usage": {
                "input_tokens": 99, "output_tokens": 20}})
            return subprocess.CompletedProcess(command, 0, stream, "")

        with patch.dict(os.environ, {"UPSTOX_ANALYTICS_TOKEN": "secret",
                                     "CODEX_API_KEY": "secret"}):
            response = self._invoke(self._adapter(exec_run))
        self.assertEqual(response["answer"], self.expected)
        self.assertEqual(response["usage"]["source"], "CODEX_EVENT")
        command, options = observed["command"], observed["options"]
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        self.assertIn("--ephemeral", command)
        self.assertIn("--output-schema", command)
        self.assertIn("--json", command)
        self.assertNotIn("UPSTOX_ANALYTICS_TOKEN", options["env"])
        self.assertNotIn("CODEX_API_KEY", options["env"])
        self.assertEqual(options["input"], self.prompt)

    def test_logged_out_status_stops_before_exec(self):
        def unexpected_exec(*_args, **_kwargs):
            self.fail("exec should not run when CLI is logged out")

        adapter = self._adapter(unexpected_exec, "Not logged in to ChatGPT")
        with self.assertRaises(AIProviderError) as raised:
            self._invoke(adapter)
        self.assertEqual(raised.exception.category, "CHATGPT_LOGIN_REQUIRED")

    def test_usage_limit_is_not_used_as_an_answer(self):
        def limited(command, **_options):
            stream = json.dumps({"type": "turn.failed", "error": {
                "message": "usage_limit_reached"}})
            return subprocess.CompletedProcess(command, 1, stream, "")

        with self.assertRaises(AIProviderError) as raised:
            self._invoke(self._adapter(limited))
        self.assertEqual(raised.exception.category, "AI_USAGE_LIMIT")

    def test_timeout_is_bounded_and_leaves_no_answer(self):
        def timed_out(command, **options):
            self.assertEqual(options["timeout"], SPEC["timeout_seconds"])
            raise subprocess.TimeoutExpired(command, options["timeout"])

        with self.assertRaises(AIProviderError) as raised:
            self._invoke(self._adapter(timed_out))
        self.assertEqual(raised.exception.category, "AI_TIMEOUT")

    def test_schema_invalid_output_is_rejected(self):
        for invalid in ({"ticker": self.expected["ticker"], "bars_seen": "5",
                         "orders_possible": False},
                        {**self.expected, "extra": "untrusted"},
                        {"ticker": self.expected["ticker"], "bars_seen": 5,
                         "orders_possible": True}):
            with self.subTest(invalid=invalid):
                def invalid_answer(command, **_options):
                    Path(command[command.index("--output-last-message") + 1]).write_text(
                        json.dumps(invalid), encoding="utf-8")
                    return subprocess.CompletedProcess(command, 0,
                        json.dumps({"type": "turn.completed"}), "")

                with self.assertRaises(AIProviderError) as raised:
                    self._invoke(self._adapter(invalid_answer))
                self.assertEqual(raised.exception.category, "AI_SCHEMA_INVALID_OUTPUT")

    def test_failed_turn_event_rejected_even_with_zero_exit(self):
        def failed_turn(command, **_options):
            Path(command[command.index("--output-last-message") + 1]).write_text(
                json.dumps(self.expected), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0,
                json.dumps({"type": "turn.failed", "error": {
                    "message": "rate limit"}}), "")

        with self.assertRaises(AIProviderError) as raised:
            self._invoke(self._adapter(failed_turn))
        self.assertEqual(raised.exception.category, "AI_USAGE_LIMIT")

    def test_default_relative_runtime_becomes_absolute_for_codex_cd(self):
        runtime = Path("trader/state/a8-relative-runtime-test")
        adapter = CodexCLIAdapter(runtime, executable="codex.exe",
                                  run=lambda *_args, **_kwargs: None)
        self.assertTrue(adapter.runtime_dir.is_absolute())


if __name__ == "__main__":
    unittest.main()
