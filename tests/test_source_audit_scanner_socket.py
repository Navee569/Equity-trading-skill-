"""Manual scanner must follow current index scope without a second quote socket."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader import market_engine
from india_trader.core import DataError
from tests.test_nifty500_upstox_only import mapped


class OneSocketManualScannerTests(TestCase):
    def test_manual_run_updates_same_day_index_without_watched_name_socket(self):
        original = mapped(500)
        corrected = dict(original)
        corrected.pop("STK0000.NS")
        corrected["STK0999.NS"] = "IN0000000999"
        observed = []

        def cycle(engine):
            observed.append((tuple(engine.symbols),
                             dict(engine.state["candidates"]),
                             list(engine.state["signals"])))
            return {"status": "MONITORING", "orders_possible": False}

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trader/state/market-engine.json"
            with (patch("india_trader.nifty500_universe.load_nifty500_master",
                        return_value=original),
                  patch("india_trader.nifty500_universe.current_nifty500_master",
                        return_value=corrected) as membership,
                  patch("india_trader.market_stream_bridge.MarketStreamBridge",
                        side_effect=AssertionError("second WebSocket forbidden")) as socket,
                  patch.object(market_engine.ContinuousMarketEngine, "cycle",
                               autospec=True, side_effect=cycle),
                  redirect_stdout(StringIO())):
                rc = market_engine.main([
                    "run", "--state", str(path), "--max-cycles", "1"])
        self.assertEqual(rc, 0)
        self.assertEqual(membership.call_count, 1)
        socket.assert_not_called()
        self.assertEqual(len(observed), 1)
        names, _, _ = observed[0]
        self.assertEqual(len(names), 500)
        self.assertIn("STK0999.NS", names)
        self.assertNotIn("STK0000.NS", names)

    def test_missing_current_index_aborts_scan_without_stale_signals(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trader/state/market-engine.json"
            with (patch("india_trader.nifty500_universe.load_nifty500_master",
                        return_value=mapped(500)),
                  patch("india_trader.nifty500_universe.current_nifty500_master",
                        side_effect=DataError("NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE")),
                  patch.object(market_engine.ContinuousMarketEngine, "cycle",
                               autospec=True) as cycle,
                  redirect_stderr(StringIO()) as errors):
                rc = market_engine.main([
                    "run", "--state", str(path), "--max-cycles", "1"])
        self.assertEqual(rc, 2)
        cycle.assert_not_called()
        self.assertIn("NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE",
                      errors.getvalue())
