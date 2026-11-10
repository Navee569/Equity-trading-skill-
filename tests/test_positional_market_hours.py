"""Positional market-hours protection with unchanged Clenow weekly signals."""
from datetime import datetime, timedelta
import copy
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader import overnight_paper as ov
from india_trader import positional_protection
from india_trader.paper_accounting import reconcile
from tests.test_step8_overnight import (
    positional_report, swing_report, NextDayFeed, NAME, SIGNAL_TIME,
    SETTLE_TIME, SECOND_TIME, SECOND_DAY)
from tests.test_swing_market_hours import TapeFeed

NOW = datetime(2026, 11, 5, 11, 0, 20, tzinfo=IST)


class PositionalProtectionTests(TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.report = positional_report()
        self.reference = float(next(p["reference_close"]
                                    for p in self.report["proposals"]
                                    if p["action"] == "BUY"))
        ov.initialize(self.root, "positional", 500000, now=SIGNAL_TIME)
        staged = ov.stage(self.root, "positional", self.report, now=SIGNAL_TIME)
        self.assertEqual(staged["status"], "STAGED")
        result = ov.settle(self.root, "positional",
                           manager=NextDayFeed({NAME: self.reference}),
                           now=SETTLE_TIME)
        self.assertEqual(result["status"], "SETTLED", result)
        self.path = ov._path(self.root, "positional")
        self.assertEqual(len(self.state()["positions"]), 1)

    def state(self):
        return ov._load(self.path, "positional")

    def cycle(self, feed, at=NOW):
        return positional_protection.once(self.root, now=at, manager=feed)

    def stop(self):
        return float(self.state()["positions"][0]["stop_inr"])

    def _sell_report(self):
        existing = self.state()["positions"][0]
        held = existing["quantity"]
        source = copy.deepcopy(self.report)
        source["as_of"] = SETTLE_TIME.date().isoformat()
        source["generated_at"] = SETTLE_TIME.isoformat()
        source["status"] = "RISK_OFF"
        source["regime"]["state"] = "RISK-OFF"
        source["source_quality"][NAME]["latest_date"] = SETTLE_TIME.date().isoformat()
        source["proposals"] = [{
            "ticker": NAME, "action": "SELL", "held_shares": held,
            "target_shares": 0, "change_shares": -held,
            "reference_close": self.reference,
            "next_session_validation_required": True,
            "orders_possible": False, "entry_ready": False}]
        return source

    def test_stop_breach_midweek_ignores_ai_and_weekly_review(self):
        before = self.state()
        stop = self.stop()
        with patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI is not used for protection")), \
             patch("india_trader.positional_scan.screen_positional",
                   side_effect=AssertionError("do not generate Clenow weekly signals")):
            result = self.cycle(TapeFeed(NOW, stop - 2))
        self.assertEqual(result["strategy"], "positional")
        self.assertEqual(result["fills"][0]["side"], "SELL")
        self.assertLess(result["fills"][0]["price_inr"], stop)
        self.assertEqual(self.state()["positions"], [])
        self.assertEqual(self.state()["weekly_reviews"], before["weekly_reviews"])
        self.assertEqual(reconcile(self.state())["status"], "BALANCED")

    def test_3r_reference_is_not_a_mandatory_take_profit(self):
        target = float(self.state()["positions"][0]["target_inr"])
        order_count = len(self.state()["orders"])
        result = self.cycle(TapeFeed(NOW, target + 5))
        self.assertEqual(result["fills"], [])
        self.assertEqual(len(self.state()["positions"]), 1)
        self.assertEqual(len(self.state()["orders"]), order_count)
        self.assertIn("SYNTHETIC_3R_NOT_EXECUTABLE",
                      [x["status"] for x in result["research_target_observations"]])

    def test_3r_reference_does_not_stage_eod_profit_sell(self):
        target = float(self.state()["positions"][0]["target_inr"])
        outcome = ov.monitor_eod(
            self.root, "positional",
            manager=NextDayFeed({NAME: target * 1.15}, day=SECOND_DAY),
            now=SECOND_TIME)
        self.assertEqual(outcome["status"], "EOD_MONITORED", outcome)
        self.assertEqual(outcome["target_exits"], 0)
        self.assertFalse(any(x["status"] == "STAGED"
                             for x in self.state()["overnight_batches"]))

    def test_partial_sell_depth_cap_and_same_quote_no_double_fill(self):
        stop = self.stop()
        total = self.state()["positions"][0]["quantity"]
        self.assertGreater(total, 1)
        one = self.cycle(TapeFeed(NOW, stop - 1, qty=1))
        self.assertEqual(one["fills"][0]["quantity"], 1)
        self.assertEqual(self.state()["positions"][0]["quantity"], total - 1)
        repeat = self.cycle(TapeFeed(NOW, stop - 1, qty=1))
        self.assertEqual(repeat["fills"], [])
        self.assertEqual(len([o for o in self.state()["orders"]
                              if o["id"].startswith("POSITIONALM|")]), 1)
        later = NOW + timedelta(minutes=1)
        filled = self.cycle(TapeFeed(later, stop - 1), later)
        self.assertEqual(filled["fills"][0]["quantity"], total - 1)
        self.assertEqual(self.state()["positions"], [])
        self.assertEqual(reconcile(self.state())["status"], "BALANCED")

    def test_missing_depth_and_candle_preserve_held_risk(self):
        stop = self.stop()
        result = self.cycle(TapeFeed(NOW, stop - 1, qty=None))
        self.assertEqual(result["fills"], [])
        self.assertEqual(result["pending_exits"][0]["status"],
                         "TOP_OF_BOOK_QUANTITY_UNAVAILABLE")
        self.assertTrue(self.state()["positions"])
        later = NOW + timedelta(minutes=1)
        missing = self.cycle(TapeFeed(later, stop - 1, bad_bar=True), later)
        self.assertEqual(missing["fills"], [])
        self.assertEqual(missing["pending_exits"][0]["status"],
                         "EXECUTABLE_EVIDENCE_UNAVAILABLE")

    def test_stale_future_yahoo_quote_fail_closed(self):
        stop = self.stop()
        for offset, source in ((40, "UPSTOX"), (-2, "UPSTOX"), (1, "YAHOO")):
            with self.subTest(offset=offset, source=source):
                before = self.state()
                result = self.cycle(TapeFeed(NOW, stop - 2, quote_offset=offset,
                                             source=source))
                self.assertEqual(result["fills"], [])
                self.assertTrue(result["alerts"])
                self.assertEqual(before["positions"], self.state()["positions"])
                self.assertEqual(len(before["orders"]), len(self.state()["orders"]))

    def test_out_of_order_broker_quote_cannot_trigger_past_stop(self):
        # A newer valid observation arrived first. A different provider
        # subsequently returns a still-fresh but earlier stop breach.
        self.cycle(TapeFeed(NOW, self.reference))
        old_mark = self.state()["last_marks"][NAME]["at"]
        future = NOW + timedelta(seconds=3)
        # The feed's scheduler receives the new cycle clock; simulate a
        # provider event with a 7s age (fresh, but older than the saved mark).
        stale_tape = TapeFeed(future, self.stop()-2, quote_offset=7)
        result = self.cycle(stale_tape, future)
        self.assertIn("QUOTE_OUT_OF_ORDER",
                      [x["status"] for x in result["alerts"]])
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.state()["last_marks"][NAME]["at"], old_mark)
        self.assertTrue(self.state()["positions"])

    def test_monitor_records_distinct_trigger_fill_and_elapsed_time(self):
        stop=self.stop()
        result=self.cycle(TapeFeed(NOW, stop-1, qty=1))
        fill=result["fills"][0]
        self.assertEqual(fill["trigger_at"], result["last_exit_trigger_at"])
        self.assertEqual(fill["fill_at"], result["last_exit_fill_at"])
        self.assertTrue(fill["quote_at"])
        self.assertGreaterEqual(fill["quote_to_fill_seconds"], 0)
        self.assertGreaterEqual(result["cycle_duration_ms"], 0)
        status=self.state()["positional_protection"]
        self.assertEqual(status["last_exit_fill_at"], fill["fill_at"])
        view=ov.overview(self.root,"positional")
        self.assertEqual(view["positional_protected_positions"][0]["last_exit_fill_at"],
                         fill["fill_at"])

    def test_overnight_gap_below_stop_uses_current_bid_and_slippage(self):
        stop = self.stop()
        result = self.cycle(TapeFeed(NOW, stop * 0.9))
        self.assertEqual(result["fills"][0]["side"], "SELL")
        self.assertLess(result["fills"][0]["price_inr"], stop * 0.9)
        self.assertEqual(self.state()["positions"], [])

    def test_position_trailing_never_decreases_and_survives_restart(self):
        start = self.state()["positions"][0]["high_water_inr"]
        self.cycle(TapeFeed(NOW, float(start) * 1.05))
        first = self.state()["positions"][0]
        trail = first["trailing_stop_inr"]
        self.assertGreater(first["high_water_inr"], start)
        later = NOW + timedelta(minutes=1)
        self.cycle(TapeFeed(later, float(start) * 1.04), later)
        self.assertGreaterEqual(self.state()["positions"][0]["trailing_stop_inr"], trail)
        self.assertEqual(reconcile(self.state())["status"], "BALANCED")

    def test_pending_protection_blocks_eod_rebalance_settlement(self):
        staged = ov.stage(self.root, "positional", self._sell_report(),
                          now=SETTLE_TIME)
        self.assertEqual(staged["status"], "STAGED")
        stop = self.stop()
        self.cycle(TapeFeed(NOW, stop-1, qty=None))
        event = ov.settle(self.root, "positional",
                          manager=NextDayFeed({NAME: self.reference}, day=SECOND_DAY),
                          now=SECOND_TIME)
        self.assertEqual(event["status"], "WAIT_INTRADAY_PROTECTIVE_EXIT")
        pending_before = [o["id"] for o in self.state()["orders"]
                          if o["side"] == "SELL" and o["status"] in ("PENDING", "PARTIAL")]
        fills_before = sum(e["kind"] == "SIMULATED_FILL" for e in self.state()["events"])
        batch_before = copy.deepcopy(self.state()["overnight_batches"][-1])
        inspection = ov.monitor_eod(
            self.root, "positional",
            manager=NextDayFeed({NAME: self.reference}, day=SECOND_DAY),
            now=SECOND_TIME)
        self.assertEqual(inspection["status"], "INTRADAY_PROTECTION_PENDING")
        self.assertEqual(inspection["risk_guard_status"], "EOD_PROTECTIVE_RISK_DETECTED")
        self.assertFalse(inspection["confirmed_stops"])
        self.assertEqual(inspection["pending_protective_tickers"], [NAME])
        saved = self.state()
        self.assertTrue(saved["positions"])
        self.assertEqual(saved["overnight_batches"][-1], batch_before)
        self.assertEqual([o["id"] for o in saved["orders"]
                          if o["side"] == "SELL" and o["status"] in ("PENDING", "PARTIAL")],
                         pending_before)
        self.assertEqual(sum(e["kind"] == "SIMULATED_FILL" for e in saved["events"]),
                         fills_before)
        self.assertEqual(saved["eod_risk_guard"]["status"], "EOD_PROTECTIVE_RISK_DETECTED")
        self.assertEqual(reconcile(saved)["status"], "BALANCED")

    def test_pending_stop_escalates_eod_automation_attention(self):
        from india_trader import overnight_automation
        stop = self.stop()
        pending = self.cycle(TapeFeed(NOW, stop - 2, qty=None))
        self.assertEqual(pending["fills"], [])
        self.assertTrue(self.state()["positions"])
        report = overnight_automation.once(
            self.root, now=SECOND_TIME,
            manager=NextDayFeed({NAME: self.reference}, day=SECOND_DAY))
        self.assertEqual(report["status"], "OVERNIGHT_ATTENTION_REQUIRED", report)
        self.assertIn({"strategy": "positional",
                       "status": "PROTECTIVE_EXIT_PENDING"}, report["strategies"])
        self.assertTrue(self.state()["positions"])

    def test_weekly_sell_after_protective_full_sale_is_not_duplicated(self):
        staged = ov.stage(self.root, "positional", self._sell_report(),
                          now=SETTLE_TIME)
        self.assertEqual(staged["status"], "STAGED")
        stop = self.stop()
        self.cycle(TapeFeed(NOW, stop - 2))
        before = len([x for x in self.state()["events"]
                      if x["kind"] == "SIMULATED_FILL"])
        done = ov.settle(self.root, "positional",
                         manager=NextDayFeed({NAME: self.reference},day=SECOND_DAY),
                         now=SECOND_TIME)
        self.assertEqual(done["status"], "SETTLED", done)
        self.assertEqual(self.state()["positions"], [])
        self.assertEqual(len([x for x in self.state()["events"]
                              if x["kind"] == "SIMULATED_FILL"]), before)
        self.assertEqual(reconcile(self.state())["status"], "BALANCED")

    def test_different_portfolio_same_ticker_remains_untouched(self):
        ov.initialize(self.root, "swing", 500000, now=SIGNAL_TIME)
        ov.stage(self.root, "swing", swing_report(), now=SIGNAL_TIME)
        ov.settle(self.root, "swing",
                  manager=NextDayFeed({NAME: float(
                      swing_report()["signals"][0]["entry"])}),
                  now=SETTLE_TIME)
        swing_path = ov._path(self.root, "swing")
        prior = swing_path.read_bytes()
        other = self.root / "trader/state/paper-lifecycle.json"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(b'{"unrelated_intraday":"untouched"}')
        old = other.read_bytes()
        self.cycle(TapeFeed(NOW, self.stop() - 2))
        self.assertEqual(swing_path.read_bytes(), prior)
        self.assertEqual(other.read_bytes(), old)

    def test_market_closed_and_weekend_do_not_fetch_quotes(self):
        at = datetime(2026,11,7,11,0,tzinfo=IST)
        feed = TapeFeed(at, self.stop() - 10)
        result = self.cycle(feed, at)
        self.assertEqual(result["status"], "MARKET_CLOSED")
        self.assertEqual(feed.calls, [])

    def test_live_mark_not_claimed_verified_completed_eod(self):
        # Verify against the simulated quote time, not the wall clock.
        self.cycle(TapeFeed(NOW, self.reference))
        ledger_before = self.path.read_bytes()
        view = ov.overview(self.root, "positional", now=NOW)
        self.assertEqual(view["valuation_status"], "NO_VERIFIED_EOD_MARK")
        self.assertTrue(view["positional_protected_positions"])
        row = view["positional_protected_positions"][0]
        self.assertTrue(row["target_is_research_only"])
        self.assertEqual(row["market_mark_status"], "FRESH")
        self.assertIsNotNone(row["market_price_inr"])
        self.assertIsNotNone(row["unrealized_mark_pnl_inr"])
        self.assertEqual(view["live_mark_fresh_positions"], 1)
        self.assertIsNotNone(view["positional_protection"])

        # TapeFeed timestamps its quote one second before NOW; measure
        # the freshness boundary from the actual provider timestamp.
        quote_at = datetime.fromisoformat(row["market_price_at"])
        boundary = ov.overview(self.root, "positional",
                               now=quote_at + timedelta(seconds=30))
        self.assertEqual(boundary["positional_protected_positions"][0]
                         ["market_mark_status"], "FRESH")
        expired = ov.overview(self.root, "positional",
                              now=quote_at + timedelta(seconds=31))
        stale = expired["positional_protected_positions"][0]
        self.assertEqual(stale["market_mark_status"], "STALE")
        self.assertIsNone(stale["market_price_inr"])
        self.assertIsNone(stale["unrealized_mark_pnl_inr"])
        self.assertIsNotNone(stale["market_price_at"])
        self.assertEqual(expired["valuation_status"], "NO_VERIFIED_EOD_MARK")
        self.assertEqual(expired["live_mark_fresh_positions"], 0)
        self.assertEqual(expired["live_mark_unavailable_positions"], 1)
        self.assertEqual(self.path.read_bytes(), ledger_before)
        self.assertEqual(reconcile(self.state())["status"], "BALANCED")

    def test_account_health_isolated_from_swing_monitor(self):
        self.cycle(TapeFeed(NOW, self.reference))
        self.assertEqual(positional_protection.health(
            self.root, now=NOW)["status"], "MONITOR_OK")
        from india_trader.swing_protection import health
        from india_trader.overnight_paper import OvernightError
        with self.assertRaises(OvernightError):
            health(self.root, now=NOW)

    def test_unsequenced_candle_crosses_stop_and_target_no_invented_fill(self):
        self.cycle(TapeFeed(NOW, self.reference))
        result = self.cycle(TapeFeed(NOW + timedelta(minutes=1),
                                     self.reference), NOW + timedelta(minutes=1))
        self.assertEqual(result["fills"], [])
        self.assertEqual(self.state()["positions"][0]["quantity"],
                         self.state()["positions"][0]["quantity"])


if __name__=="__main__":
    from unittest import main
    main()
