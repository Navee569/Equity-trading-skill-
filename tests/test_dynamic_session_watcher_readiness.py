"""NSE session watcher liveness and protective-readiness regression.

No external API calls, broker orders or live credentials. All market proofs
are synthetic and any loss of evidence remains fail-closed.
"""
from datetime import datetime, timedelta
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from india_trader import (market_session_runtime as live, swing_protection,
                          positional_protection, overnight_paper as ov)
from india_trader.core import IST
from india_trader.overnight_paper import OvernightError
from tests.test_dynamic_nse_execution_sessions import fake_schedule, fake_status

OPEN = datetime(2026, 11, 8, 14, 25, 20, tzinfo=IST)
CLOSED = datetime(2026, 11, 8, 15, 16, 20, tzinfo=IST)
WEEKDAY = datetime(2026, 11, 5, 11, 0, 20, tzinfo=IST)


class NseWatcherLivenessTests(TestCase):
    @skipUnless(os.name == "nt", "Windows sharing-lock retry")
    def test_transient_session_write_lock_is_retried(self):
        target = self.root / live.STATE
        target.parent.mkdir(parents=True)
        target.write_text("{}", encoding="utf-8")
        real_replace = os.replace
        attempts = []
        def briefly_locked(source, destination):
            attempts.append(1)
            if len(attempts) < 3:
                raise PermissionError("temporary sharing lock")
            return real_replace(source, destination)
        with patch.object(live.os, "replace", side_effect=briefly_locked):
            live._write(target, {"version": 1, "status": "OPEN_VERIFIED"})
        self.assertEqual(len(attempts), 3)
        self.assertEqual(live._read(target)["status"], "OPEN_VERIFIED")

    def test_watcher_keeps_retrying_after_failed_status_write(self):
        output = StringIO()
        with patch.object(live, "once", side_effect=PermissionError("locked")), \
             patch.object(live.time_module, "sleep", side_effect=KeyboardInterrupt), \
             redirect_stdout(output):
            self.assertEqual(live.main(["run", "--root", str(self.root)]), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "UNAVAILABLE")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def snapshot(self, at, state="NORMAL_OPEN"):
        return live.once(self.root, now=at,
                         schedule=fake_schedule(at), token="synthetic-token",
                         status_fetcher=lambda _: fake_status(at, state=state))

    def test_exchange_closed_but_watcher_heartbeat_is_healthy(self):
        denied = self.snapshot(CLOSED, state="NORMAL_CLOSE")
        self.assertEqual(denied["status"], "NOT_AUTHORIZED")
        health = live.watcher_health(self.root, now=CLOSED)
        self.assertEqual(health["liveness"], "ALIVE")
        self.assertFalse(health["continuous_window_verified"])
        self.assertFalse(health["orders_possible"])

    def test_watcher_heartbeat_fails_when_absent_or_expired(self):
        with self.assertRaisesRegex(ValueError, "MISSING"):
            live.watcher_health(self.root, now=OPEN)
        self.snapshot(OPEN)
        self.assertTrue(live.watcher_health(
            self.root, now=OPEN)["continuous_window_verified"])
        with self.assertRaisesRegex(ValueError, "STALE"):
            live.watcher_health(self.root, now=OPEN + timedelta(seconds=76))

    def test_health_cli_reports_liveness_not_market_authorization(self):
        self.snapshot(CLOSED, state="NORMAL_CLOSE")
        with patch("india_trader.market_session_runtime._clock",
                   return_value=CLOSED):
            self.assertEqual(live.main([
                "health", "--root", str(self.root)]), 0)
            self.assertEqual(live.main([
                "status", "--root", str(self.root)]), 2)

    def test_known_special_session_outage_degrades_swing_readiness(self):
        ov.initialize(self.root, "swing", 100_000, now=OPEN)
        self.snapshot(OPEN, state="NORMAL_CLOSE")
        result = swing_protection.once(self.root, now=OPEN)
        self.assertEqual(result["status"], "MARKET_CLOSED")
        observed = swing_protection.health(self.root, now=OPEN)
        self.assertEqual(observed["liveness"], "ALIVE")
        self.assertEqual(observed["readiness"], "DEGRADED")
        self.assertEqual(observed["readiness_reason"],
                         "EXPECTED_NSE_SESSION_WITHOUT_LIVE_PROOF")
        with self.assertRaisesRegex(OvernightError, "NOT_READY"):
            swing_protection.readiness(self.root, now=OPEN)

    def test_known_special_session_outage_degrades_positional_readiness(self):
        ov.initialize(self.root, "positional", 100_000, now=OPEN)
        self.snapshot(OPEN, state="NORMAL_CLOSE")
        result = positional_protection.once(self.root, now=OPEN)
        self.assertEqual(result["status"], "MARKET_CLOSED")
        observed = positional_protection.health(self.root, now=OPEN)
        self.assertEqual(observed["readiness"], "DEGRADED")

    def test_normal_weekday_without_live_proof_not_marked_off_session(self):
        ov.initialize(self.root, "swing", 100_000, now=WEEKDAY)
        with patch("india_trader.market_scanner._system_clock",
                   return_value=WEEKDAY):
            result = swing_protection.once(self.root, now=WEEKDAY)
            self.assertEqual(result["status"], "MARKET_CLOSED")
            observed = swing_protection.health(self.root, now=WEEKDAY)
        self.assertEqual(observed["readiness"], "DEGRADED")
        self.assertTrue(observed["expected_session_unverified"])

    def test_docker_checks_watcher_health_not_open_market(self):
        compose = Path("compose.yaml").read_text(encoding="utf-8")
        self.assertIn('"session-runtime", "run"', compose)
        self.assertIn('"session-runtime", "health"', compose)


if __name__ == "__main__":
    from unittest import main
    main()
