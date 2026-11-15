"""Paper-only audit acceptance checks with synthetic market data."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.intraday_decisions import append, path_for, recent
from india_trader.paper_lifecycle import PaperLifecycle
from india_trader.paper_accounting import reconcile
from india_trader.sector_risk import SectorError
from datetime import timedelta
from tests.test_paper_lifecycle import DAY, FakeManager, FakeSectors, decision, signal


class DecisionAuditTests(unittest.TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "paper.json"
        self.engine = self.root / "engine.json"
        self.committee = self.root / "committee.json"
        self.engine.write_text(json.dumps({"day": DAY.date().isoformat(),
                                           "signals": [signal()], "orders_possible": False}))
        self.committee.write_text(json.dumps({"day": DAY.date().isoformat(),
                                              "decisions": [decision()],
                                              "last_run": {"status": "DECISIONS_RECORDED"},
                                              "orders_possible": False}))
        from india_trader.paper_lifecycle import load_config
        self.cfg = load_config(Path("examples/paper_lifecycle_config.json"))
        self.cfg["ai_debate_enabled"] = True  # Explicit legacy AI4 decisions.

    def cycle(self, manager=None, sectors=None, now=DAY):
        return PaperLifecycle(self.cfg, self.state, manager or FakeManager(),
                              sector_resolver=sectors or FakeSectors()).cycle(
                                  now, self.engine, self.committee)

    def rows(self):
        return recent(path_for(self.state))

    def test_success_records_each_gate_once_and_duplicate_does_not_buy(self):
        first = self.cycle()
        second = self.cycle()
        self.assertEqual(len(first["fills"]), 1)
        self.assertEqual(second["fills"], [])
        statuses = [row["status"] for row in self.rows()]
        self.assertEqual(statuses, ["REPLAY_PASSED", "FRESH_DATA_PASSED",
                                    "CONFIRMATION_PASSED", "SECTOR_PASSED",
                                    "RISK_PASSED", "PAPER_BUY_SUBMITTED", "BUY_FILLED"])
        self.assertEqual(self.rows()[-1]["order_id"],
                         json.loads(self.state.read_text())["orders"][0]["id"])
        self.assertEqual(self.rows()[0]["strategy_version"],
                         "intra-orb-legacy-v1")
        self.assertEqual(self.rows()[0]["contract_schema_version"], 1)

    def test_append_rejects_incomplete_or_tampered_contract_metadata(self):
        signal_row = signal()
        with self.assertRaises(ValueError):
            append(path_for(self.state), {
                "signal_id": signal_row["id"], "ticker": signal_row["ticker"],
                "processed_at": DAY.isoformat(), "stage": "RISK",
                "status": "BLOCKED", "reason": "test",
                "strategy_version": "intra-orb-legacy-v1",
            })
        with self.assertRaises(ValueError):
            append(path_for(self.state), {
                "signal_id": signal_row["id"], "ticker": signal_row["ticker"],
                "processed_at": DAY.isoformat(), "stage": "RISK",
                "status": "BLOCKED", "reason": "test",
                "strategy_id": "INTRA_ORB", "strategy_version": "intra-orb-legacy-v1",
                "risk_policy_version": "intra-risk-legacy-v1",
                "cost_policy_version": "intra-cost-legacy-v1",
                "exit_policy_version": "tampered",
                "contract_schema_version": 1,
            })
        self.assertFalse(path_for(self.state).exists())

    def test_missing_sector_is_explicit_and_blocks_retries(self):
        class Missing(FakeSectors):
            def resolve(self, ticker, now):
                raise SectorError("SECTOR_NOT_MAPPED")
        first = self.cycle(sectors=Missing())
        second = self.cycle(sectors=Missing())
        self.assertEqual(first["fills"], [])
        self.assertEqual(second["fills"], [])
        self.assertEqual(self.rows()[-1]["reason"], "SECTOR_NOT_MAPPED")
        self.assertEqual(len(self.rows()), 4)
        self.assertEqual(len(json.loads(self.state.read_text())["blocked_signal_ids"]), 1)

    def test_waiting_for_next_completed_bar_retries_and_fills_once(self):
        early = DAY.replace(minute=40, second=50)
        manager = FakeManager()
        self.assertEqual(self.cycle(manager, now=early)["fills"], [])
        self.assertEqual(self.rows()[-1]["reason"],
                         "NEXT_COMPLETED_ONE_MINUTE_BAR_REQUIRED")
        later = self.cycle(manager, now=DAY)
        self.assertEqual(len(later["fills"]), 1)
        self.assertEqual(len(json.loads(self.state.read_text())["orders"]), 1)

    def test_unconfirmed_breakout_expires_without_buy(self):
        class NoBreakout(FakeManager):
            def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
                result = super().fetch_candles(ticker, range_, interval,
                                               require_entry_ready, allow_yahoo)
                if interval == 1:
                    result["bars"][-1]["close"] = 100
                return result
        self.cfg["ai_debate_enabled"] = False
        self.committee.unlink()
        with patch("india_trader.paper_lifecycle.fetch_chart", return_value=([], "offline")), \
             patch("india_trader.paper_lifecycle.run_machine", return_value={
                 "mc": {"pool_sessions": 30, "p_stop": 0.2}, "source": "offline"}):
            rejected = self.cycle(NoBreakout())
            expired = self.cycle(NoBreakout(), now=DAY + timedelta(minutes=4))
        self.assertEqual(rejected["fills"], [])
        self.assertEqual(expired["fills"], [])
        self.assertIn("CONFIRMATION_NOT_MET", [row["status"] for row in self.rows()])
        self.assertEqual(self.rows()[-1]["status"], "EXPIRED")
        self.assertEqual(json.loads(self.state.read_text())["orders"], [])

    def test_replay_failure_is_recorded_without_order(self):
        self.cfg["ai_debate_enabled"] = False
        self.committee.unlink()
        with patch("india_trader.paper_lifecycle.fetch_chart", side_effect=OSError("offline")):
            result = self.cycle()
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.rows()[-1]["status"], "REPLAY_UNAVAILABLE")
        self.assertEqual(json.loads(self.state.read_text())["orders"], [])

    def test_append_rejects_unapproved_secret_field(self):
        with self.assertRaises(ValueError):
            append(path_for(self.state), {"signal_id": "x", "ticker": "X.NS",
                                          "processed_at": DAY.isoformat(), "stage": "RISK",
                                          "status": "BLOCKED", "reason": "test",
                                          "access_token": "secret"})
        self.assertFalse(path_for(self.state).exists())

    def test_buy_then_target_stop_or_time_exit_reconciles_without_network(self):
        for quote, exit_time, reason in ((110, DAY + timedelta(minutes=1), "TARGET"),
                                         (99, DAY + timedelta(minutes=1), "STOP_OR_TRAIL"),
                                         (103, DAY.replace(hour=15, minute=10), "TIME_FLAT")):
            with self.subTest(reason=reason):
                self.state.unlink(missing_ok=True)
                path_for(self.state).unlink(missing_ok=True)
                manager = FakeManager()
                with patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
                    bought = self.cycle(manager)
                    self.assertEqual(len(bought["fills"]), 1)
                    self.assertEqual(bought["fills"][0]["side"], "BUY")
                    manager.price = quote
                    sold = PaperLifecycle(self.cfg, self.state, manager,
                                          sector_resolver=FakeSectors()).cycle(
                                              exit_time, self.engine, self.committee)
                self.assertEqual(len(sold["fills"]), 1)
                self.assertEqual(sold["fills"][0]["side"], "SELL")
                saved = json.loads(self.state.read_text())
                reconcile(saved)
                self.assertEqual(saved["positions"], [])
                self.assertEqual(saved["trades"][0]["reason"], reason)
                fills = [event for event in saved["events"]
                         if event["kind"] == "SIMULATED_FILL"]
                self.assertEqual(len(fills), 2)
                self.assertTrue(all(event["fee_inr"] > 0 for event in fills))
                self.assertAlmostEqual(saved["cash_inr"],
                                       saved["initial_capital_inr"] + saved["realized_pnl_inr"],
                                       places=2)
                self.assertAlmostEqual(saved["realized_pnl_inr"],
                                       saved["trades"][0]["net_pnl_inr"], places=2)
                self.assertEqual(len([order for order in saved["orders"]
                                      if order["side"] == "BUY"]), 1)


if __name__ == "__main__":
    unittest.main()
