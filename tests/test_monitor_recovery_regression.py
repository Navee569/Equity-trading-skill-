"""Regression checks for failure recovery in the held-position monitor."""
from contextlib import contextmanager
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import json
import tempfile
import time

from india_trader import swing_protection as sp
from india_trader.paper_lifecycle import LifecycleError
from india_trader.market_data_manager import FeedUnavailable

BUSY = "another paper lifecycle cycle holds the state lock"


class MonitorRecoveryRegression(TestCase):
    def test_acquisition_retries_but_transaction_is_entered_once(self):
        calls = []
        @contextmanager
        def lock(path):
            calls.append(path)
            if len(calls) < 3:
                raise LifecycleError(BUSY)
            yield
        with patch.object(sp, "_state_lock", lock), patch.object(sp.clock_time, "sleep"):
            with sp._protection_lock(Path("ledger.json")):
                calls.append("BODY")
        self.assertEqual(calls.count("BODY"), 1)
        self.assertEqual(len(calls), 4)

    def test_body_failure_is_never_replayed_as_acquisition_contention(self):
        calls = []
        @contextmanager
        def lock(path):
            calls.append("LOCK")
            yield
        with patch.object(sp, "_state_lock", lock):
            with self.assertRaises(LifecycleError):
                with sp._protection_lock(Path("ledger.json")):
                    calls.append("BODY")
                    raise LifecycleError(BUSY)
        self.assertEqual(calls, ["LOCK", "BODY"])

    def test_non_contention_lock_error_is_not_retried(self):
        @contextmanager
        def lock(path):
            raise LifecycleError("INVALID_LEDGER")
            yield
        with patch.object(sp, "_state_lock", lock), patch.object(sp.clock_time, "sleep") as wait:
            with self.assertRaises(LifecycleError):
                with sp._protection_lock(Path("ledger.json")):
                    self.fail("unacquired lock")
        wait.assert_not_called()

    def test_failure_is_durable_degraded_sanitized_and_retains_exit_timing(self):
        for strategy in ("swing", "positional"):
            with self.subTest(strategy=strategy), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = sp._status_path(root, strategy)
                path.parent.mkdir(parents=True)
                prior = {"last_exit_fill_at": "2026-12-14T10:00:00+05:30"}
                path.write_text(json.dumps(prior))
                try:
                    raise PermissionError("PRIVATE_CREDENTIAL_DO_NOT_LOG")
                except PermissionError as exc:
                    result = sp._record_failure(root, strategy, exc, consecutive=2,
                                                started=time.monotonic())
                self.assertEqual(result["status"], "MONITOR_DEGRADED")
                self.assertIsNone(result["positions_seen"])
                self.assertFalse(result["monitor_checks_completed"])
                self.assertEqual(result["last_exit_fill_at"], prior["last_exit_fill_at"])
                self.assertEqual(result["consecutive_failures"], 2)
                self.assertEqual(result["failure_history"], "RECORDED")
                history = list((root / "trader/state/monitor-failures" / strategy).glob("*.jsonl"))
                self.assertEqual(len(history), 1)
                self.assertNotIn("PRIVATE_CREDENTIAL", history[0].read_text())
                self.assertNotIn("PRIVATE_CREDENTIAL", path.read_text())

    def test_quote_diagnostics_whitelist_codes_and_omit_private_payloads(self):
        exc = FeedUnavailable([{"source": "UPSTOX", "status": "FAILED",
            "reason": "INVALID_DATA", "validation_code": "QUOTE_STALE_OR_SESSION_UNVERIFIED",
            "age_seconds": 107.8, "allowed_age_seconds": 30,
            "authorization": "PRIVATE_CREDENTIAL", "detail": "PRIVATE_CREDENTIAL"},
            {"source": "PRIVATE_CREDENTIAL", "status": "FAILED"}, None])
        result = sp._data_failure_details(exc)
        self.assertNotIn("PRIVATE_CREDENTIAL", json.dumps(result))
        attempt = result["provider_attempts"][0]
        self.assertEqual(attempt["age_seconds"], 107.8)
        self.assertEqual(attempt["validation_code"], "QUOTE_STALE_OR_SESSION_UNVERIFIED")
        self.assertEqual(len(result["provider_attempts"]), 1)
