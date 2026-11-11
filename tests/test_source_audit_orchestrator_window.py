"""Orchestrator must follow verified special/continuous NSE cash trading windows."""
from datetime import datetime, time, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader import orchestrator
from india_trader.core import IST


class DynamicNseOrchestratorAudit(TestCase):
    def test_special_continuous_window_never_uses_fixed_cas_close(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            window = (time(14, 20), time(15, 15))
            with patch("india_trader.market_scanner.session",
                       return_value=window) as proof:
                def phase(hour, minute):
                    clock = datetime(
                        2026, 11, 8, hour, minute, tzinfo=IST)
                    return orchestrator._session(
                        clock.astimezone(timezone.utc), root=root)
                self.assertEqual(phase(14, 19), "WAIT")
                self.assertEqual(phase(14, 20), "OPEN")
                self.assertEqual(phase(15, 14), "OPEN")
                self.assertEqual(phase(15, 15), "CLOSED")
                self.assertEqual(phase(15, 20), "CLOSED")
                self.assertTrue(all(
                    item.kwargs["root"] == root
                    for item in proof.call_args_list))

    def test_missing_exchange_proof_never_authorizes_open(self):
        with TemporaryDirectory() as tmp:
            at = datetime(2026, 11, 10, 10, 30, tzinfo=IST)
            with patch("india_trader.market_scanner.session",
                       return_value=None):
                self.assertEqual(orchestrator._session(at, root=tmp),
                                 "CLOSED")

    def test_verified_early_special_session_does_not_wait_until_0915(self):
        with patch("india_trader.market_scanner.session",
                   return_value=(time(8, 30), time(9, 0))):
            at = datetime(2026, 11, 10, 8, 45, tzinfo=IST)
            self.assertEqual(orchestrator._session(at), "OPEN")
