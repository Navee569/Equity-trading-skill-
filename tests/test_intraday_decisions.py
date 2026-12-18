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

    def test_gemini_order_outcomes_use_the_actual_readable_journal_schema(self):
        from contextlib import ExitStack
        from copy import deepcopy
        from unittest.mock import MagicMock
        from india_trader.intraday_orb_execution import entry_one
        from india_trader.orb_gemini import PROFILE
        from tests.test_orb_gemini_stage4 import five_bars
        from tests.test_orb_gemini_stage4_broker_ledger import ledger, quote, AT, SOURCE, TICKER, settings as broker_settings, BrokerPaperLedgerRegressions
        for outcome in ("FILLED", "PARTIAL", "PENDING", "CANCELLED", "REAL_FILLED"):
            with self.subTest(outcome=outcome), ExitStack() as stack:
                path_for(self.state).unlink(missing_ok=True)
                cfg = deepcopy(self.cfg)
                cfg["intraday_strategy_version"] = PROFILE
                lifecycle = PaperLifecycle(cfg, self.state, FakeManager(),
                                           sector_resolver=FakeSectors())
                state = ledger()
                raw = {"id": "2026-11-16|TEST1.NS|orb|2026-11-16T09:30:00+05:30",
                       "ticker": TICKER, "trigger_at": AT.replace(minute=35).isoformat(),
                       "recorded_at": AT.isoformat(), "strategy_version": PROFILE,
                       "expires_at": AT.replace(minute=40).isoformat(),
                       "opening_range_high": 101, "opening_range_low": 100,
                       "session_open_price": 101, "initial_stop_inr": 100.5}
                clean = {**raw, "candidate_id": raw["id"], "instrument_id": "NSE:TEST1-EQ",
                         "sector": "TECHNOLOGY", "prior_close": 100.5}
                watch = {"research_date": SOURCE, "index_sha256": "a"*64,
                         "market": {"nifty500_close": 1010}}
                selected = {"sector": "TECHNOLOGY", "prev_close": 100.5}
                event = {"as_of": SOURCE, "captured_at": AT.isoformat()}
                expected = {"trigger_at": raw["trigger_at"], "or_high": 101,
                            "or_low": 100, "session_open_price": 101, "stop_inr": 100.5,
                            "atr14_5m": .55, "signal_close": 101.5,
                            "at": AT.replace(minute=30).isoformat(),
                            "expires_at": raw["expires_at"],
                            "volume_multiple": 1.6, "strategy_version": PROFILE}
                broker = MagicMock()
                broker.position.return_value = None
                broker.pending.return_value = []
                broker.available_cash.return_value = 100000
                def submit(order, clock):
                    state["orders"].append(order)
                    return order
                def fill(order, *args):
                    order["status"] = outcome
                    return {"quantity": 100 if outcome == "FILLED" else 10, "side": "BUY"} if outcome in ("FILLED", "PARTIAL") else None
                broker.submit.side_effect = submit
                broker.fill.side_effect = fill
                if outcome == "REAL_FILLED":
                    from india_trader.auto_paper_broker import LocalPaperBroker
                    real_broker = LocalPaperBroker(state, broker_settings())
                    stack.enter_context(BrokerPaperLedgerRegressions().source_patches())
                    broker.submit.side_effect = real_broker.submit
                    broker.fill.side_effect = real_broker.fill
                stack.enter_context(patch.object(lifecycle, "_broker", return_value=broker))
                stack.enter_context(patch.object(lifecycle.manager, "fetch_candles", return_value={
                    "provider": "UPSTOX", "entry_ready": True, "bars": five_bars()}))
                prefix = "india_trader.intraday_orb_execution."
                for name, value in (("_root", self.root), ("_selected", (watch, selected)),
                        ("_approved_quote", {}), ("_market_index", {"provider": "UPSTOX", "at": AT.isoformat(), "price": 1000, "official_previous_close": 1010}),
                        ("current_nifty500_master", {TICKER: "isin"}),
                        ("_verified_snapshot", {"verified_at": AT, "quote": quote(),
                            "bar": {"volume": 10000}, "bar_start": expected["at"]}),
                        ("first_signal", expected), ("risk_room", (100, "READY")),
                        ("anticipated_fees", {"total_inr": 0})):
                    stack.enter_context(patch(prefix + name, return_value=value))
                stack.enter_context(patch(prefix + "_save"))
                stack.enter_context(patch("india_trader.swing_nse_events.check", return_value=(True, [])))
                stack.enter_context(patch("india_trader.swing_nse_events.collect", return_value=event))
                stack.enter_context(patch("india_trader.orb_macro_blackout.entry_clear",
                                          return_value={"status": "CLEAR_FOR_ENTRY_RESEARCH", "date": AT.date().isoformat()}))
                report = {"fills": [], "entry_wait": [], "entry_blocked": []}
                entry_one(lifecycle, state, clean, raw, AT, report)
                rows = self.rows()
                self.assertEqual(len(rows), 1)
                expected_status = {"FILLED": "BUY_FILLED", "PARTIAL": "BUY_FILLED", "REAL_FILLED": "BUY_FILLED", "PENDING": "BUY_PENDING",
                                   "CANCELLED": "BUY_CANCELLED"}[outcome]
                self.assertEqual(rows[0]["status"], expected_status, repr((rows, report, broker.mock_calls)))
                self.assertEqual(rows[0]["order_id"], state["orders"][0]["id"])
                self.assertEqual(rows[0]["strategy_version"], PROFILE)
                from india_trader.orb_signal_evidence import load as load_source
                archived = load_source(self.root, AT.date(), rows[0]["orb_execution_evidence_sha256"])
                self.assertEqual(archived["ticker"], TICKER)
                self.assertTrue(archived["bars"])
                if outcome in ("FILLED", "PARTIAL", "REAL_FILLED"):
                    self.assertEqual(rows[0]["fill_quantity"], 10 if outcome == "PARTIAL" else 100)
                    self.assertEqual(report["entry_wait"], [])
                else:
                    self.assertNotIn("fill_quantity", rows[0])
                saved_order = state["orders"][0]
                self.assertGreater(saved_order["reserve_per_share_inr"],
                                   saved_order["max_fill_price_inr"])
                self.assertLessEqual(saved_order["reserved_inr"], state["cash_inr"])
                self.assertEqual(state["seen_signals"], [raw["id"]])
                broker.submit.assert_called_once()
                broker.fill.assert_called_once()
                if outcome == "REAL_FILLED":
                    self.assertEqual(state["positions"][0]["quantity"], 100)
                    self.assertLess(state["cash_inr"], 100000)
                    self.assertEqual(len([e for e in state["events"]
                                          if e["kind"] == "SIMULATED_FILL"]), 1)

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
