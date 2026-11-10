"""Fail-closed NIFTY 500-only policy across the three trading strategies.

These tests intentionally do NOT install the permissive legacy replay helper.
No network, brokerage orders, or genuine market credentials are involved.
"""
from contextlib import redirect_stderr
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.market_engine import main as scanner_main
from india_trader import overnight_universe
from india_trader import overnight_paper as ov
from tests.test_step8_overnight import swing_report, NAME, SIGNAL_TIME


class Nifty500OnlyPolicy(TestCase):
    def test_overnight_history_does_not_use_retired_nse_master(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "trader/universe.txt"
            old.parent.mkdir(parents=True)
            old.write_text("NOTINDEX.NS|Legacy NSE|IN0000000001\n")
            with patch("india_trader.overnight_universe.load_nifty500_master",
                       return_value={"RELIANCE.NS": "INE002A01018",
                                     "TCS.NS": "INE467B01029"}):
                self.assertEqual(overnight_universe._members(root, SIGNAL_TIME),
                                 ["RELIANCE.NS", "TCS.NS"])

    def test_explicit_offindex_intraday_stock_is_not_eligible_for_new_signal(self):
        with TemporaryDirectory() as tmp:
            state = str(Path(tmp) / "trader/state/market-engine.json")
            with (patch("india_trader.nifty500_universe.load_nifty500_master",
                        return_value={"RELIANCE.NS": "INE002A01018"}),
                  redirect_stderr(StringIO())):
                self.assertEqual(scanner_main([
                    "once", "--symbols", "NOTINDEX.NS", "--state", state]), 2)

    def test_offindex_swing_research_buy_refused_at_stage(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ov.initialize(root, "swing", 500000, now=SIGNAL_TIME)
            report = swing_report()
            with patch("india_trader.nifty500_universe.current_nifty500_master",
                       return_value={"OTHER.NS": "IN0000000001"}):
                with self.assertRaisesRegex(ov.OvernightError,
                                            "NIFTY500_MEMBERSHIP_REQUIRED"):
                    ov.stage(root, "swing", report, now=SIGNAL_TIME)
            ledger = (root / "trader/state/overnight/swing/ledger.json").read_text()
            self.assertNotIn('"status": "STAGED"', ledger)

    def test_absent_current_index_refuses_staging_without_network(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ov.initialize(root, "swing", 500000, now=SIGNAL_TIME)
            with self.assertRaisesRegex(ov.OvernightError,
                                        "NIFTY500_CURRENT_MEMBERSHIP_UNAVAILABLE"):
                ov.stage(root, "swing", swing_report(), now=SIGNAL_TIME)

    def test_existing_staged_swing_buy_cannot_settle_after_index_removal(self):
        from tests.test_step8_overnight import NextDayFeed, SETTLE_TIME
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ov.initialize(root, "swing", 500000, now=SIGNAL_TIME)
            with patch("india_trader.nifty500_universe.current_nifty500_master",
                       return_value={NAME: "INE002A01018"}):
                staged = ov.stage(root, "swing", swing_report(), now=SIGNAL_TIME)
                self.assertEqual(staged["status"], "STAGED")
            ledger = root / "trader/state/overnight/swing/ledger.json"
            before = ledger.read_bytes()
            with patch("india_trader.nifty500_universe.current_nifty500_master",
                       return_value={}):
                result = ov.settle(root, "swing", now=SETTLE_TIME,
                                   manager=NextDayFeed())
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["reason"], "NIFTY500_MEMBERSHIP_REQUIRED")
            self.assertEqual(ledger.read_bytes(), before)

    def test_removed_index_buy_does_not_block_protective_batch_sell(self):
        from tests.test_step8_overnight import NextDayFeed, SETTLE_TIME
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ov.initialize(root, "swing", 500000, now=SIGNAL_TIME)
            with patch("india_trader.nifty500_universe.current_nifty500_master",
                       return_value={NAME: "INE002A01018"}):
                result = ov.stage(root, "swing", swing_report(), now=SIGNAL_TIME)
                self.assertEqual(result["status"], "STAGED")
            ledger = root / "trader/state/overnight/swing/ledger.json"
            state = json.loads(ledger.read_text())
            batch = next(b for b in state["overnight_batches"]
                         if b["status"] == "STAGED")
            self.assertEqual(len(batch["actions"]), 1)
            bought = batch["actions"][0]
            batch["actions"].append({**bought, "side": "SELL",
                                     "source_action": "EOD_PROTECTIVE_REMAINDER"})
            ledger.write_text(json.dumps(state))
            seen = []
            def mock_model(_working, _broker, action, _quote, *_args):
                seen.append(action["side"])
            with (patch("india_trader.nifty500_universe.current_nifty500_master",
                        return_value={}),
                  patch("india_trader.overnight_paper._model_one",
                        side_effect=mock_model)):
                settled = ov.settle(root, "swing", now=SETTLE_TIME,
                                    manager=NextDayFeed())
            self.assertEqual(settled["status"], "SETTLED")
            self.assertEqual(seen, ["SELL"])
            self.assertEqual(
                [(item["ticker"], item["reason"]) for item in settled["skipped"]],
                [(NAME, "NIFTY500_MEMBERSHIP_REQUIRED")])
            final = json.loads(ledger.read_text())
            self.assertEqual(final["positions"], [])
            self.assertEqual(final["overnight_batches"][0]["status"], "SETTLED")

    def test_overnight_settings_cannot_advertise_whole_nse_stock_selection(self):
        ui = (Path(__file__).resolve().parents[1] /
              "frontend/src/OvernightSettings.tsx").read_text(encoding="utf-8")
        self.assertIn("NIFTY 500 members", ui)
        self.assertIn("Official NIFTY 500 historical research", ui)
        self.assertNotIn("full-NSE", ui)
        self.assertNotIn("entire verified NSE equity universe", ui)
        self.assertNotIn("NSE master dynamically", ui)

    def test_production_workers_do_not_bootstrap_full_nse_master(self):
        root = Path(__file__).resolve().parents[1]
        for relative in ("india_trader/deployment.py",
                         "india_trader/overnight_universe.py",
                         "india_trader/intraday_sources.py", "compose.yaml",
                         "START_EQUITY_TRADING_SKILL.bat"):
            with self.subTest(path=relative):
                src = (root / relative).read_text(encoding="utf-8")
                self.assertNotIn("nse_universe_refresh", src)
                self.assertNotIn("trader/universe.txt", src)


if __name__ == "__main__":
    from unittest import main
    main()
