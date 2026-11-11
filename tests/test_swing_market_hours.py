"""Deterministic Swing market-hours protection checks; paper-only fixtures."""
from datetime import datetime, timedelta
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import tempfile

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader import overnight_paper as ov
from india_trader import swing_protection
from india_trader.paper_accounting import reconcile
from tests.test_step8_overnight import (
    swing_report, NAME, SIGNAL_TIME, SETTLE_TIME, NextDayFeed,
)


NOW = datetime(2026, 11, 5, 11, 0, 20, tzinfo=IST)


class ProtectionWorkerRecoveryTests(TestCase):
    def test_transient_failure_does_not_stop_swing_or_positional_monitor(self):
        for strategy in ("swing", "positional"):
            with self.subTest(strategy=strategy):
                output, errors = StringIO(), StringIO()
                with patch.object(swing_protection, "once", side_effect=[
                        PermissionError("temporary file lock"),
                        {"status": "MONITOR_OK", "strategy": strategy,
                         "orders_possible": False}]) as run_cycle, \
                     patch.object(swing_protection.clock_time, "sleep",
                                  side_effect=[None, KeyboardInterrupt]), \
                     redirect_stdout(output), redirect_stderr(errors):
                    result = swing_protection.main([
                        "run", "--strategy", strategy, "--interval", "15"])
                self.assertEqual(result, 0)
                self.assertEqual(run_cycle.call_count, 2)
                self.assertIn("MONITOR_FAILED", errors.getvalue())
                self.assertIn("MONITOR_OK", output.getvalue())


class TapeFeed:
    def __init__(self, now, price, *, qty=200000, volume=200000,
                 quote_offset=1, bad_bar=False, source="UPSTOX"):
        self.now = now
        self.price = float(price)
        self.qty = qty
        self.volume = volume
        self.quote_offset = quote_offset
        self.bad_bar = bad_bar
        self.source = source
        self.calls = []

    def fetch_quote(self, ticker, require_fresh, max_age_seconds):
        self.calls.append(("quote", ticker))
        assert require_fresh and ticker == NAME
        return {"ticker": ticker, "provider": self.source,
                "entry_ready": self.source in ("UPSTOX", "FYERS"),
                "price": self.price, "bid": self.price-.05,
                "ask": self.price+.05,
                "bid_quantity": self.qty, "ask_quantity": self.qty,
                "time": (self.now-timedelta(seconds=self.quote_offset)).isoformat()}

    def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
        self.calls.append(("candles", ticker))
        assert ticker == NAME and range_ == "1d" and interval == 1
        assert require_entry_ready and allow_yahoo is False
        if self.bad_bar:
            raise ValueError("offline missing completed minute")
        start = self.now.replace(second=0, microsecond=0)-timedelta(minutes=1)
        return {"provider": "UPSTOX", "entry_ready": True,
                "bars": [{"timestamp": start.isoformat(), "volume": self.volume,
                          "high": self.price+.1, "low": self.price-.1,
                          "close": self.price}]}


class SwingProtectionTests(TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.report = swing_report()
        self.entry = float(self.report["signals"][0]["entry"])
        ov.initialize(self.root, "swing", 500000, now=SIGNAL_TIME)
        self.assertEqual(ov.stage(self.root, "swing", self.report, now=SIGNAL_TIME)["status"], "STAGED")
        outcome = ov.settle(self.root, "swing",
                            manager=NextDayFeed({NAME: self.entry}), now=SETTLE_TIME)
        self.assertEqual(outcome["status"], "SETTLED", outcome)
        self.path = ov._path(self.root, "swing")
        self.assertEqual(len(ov._load(self.path, "swing")["positions"]), 1)

    def _state(self):
        return ov._load(self.path, "swing")

    def _cycle(self, feed, now=NOW):
        return swing_protection.once(self.root, now=now, manager=feed)

    def test_stop_breach_executes_without_ai_and_uses_bid_below_stop(self):
        pos = self._state()["positions"][0]
        price = float(pos["stop_inr"])-2
        with patch("india_trader.ai_committee.AICommittee.review",
                   side_effect=AssertionError("AI must not run")):
            result = self._cycle(TapeFeed(NOW, price))
        self.assertEqual(result["status"], "MONITOR_OK", result)
        self.assertEqual(result["fills"][0]["side"], "SELL")
        self.assertLess(result["fills"][0]["price_inr"], float(pos["stop_inr"]))
        self.assertEqual(self._state()["positions"], [])
        self.assertEqual(reconcile(self._state())["status"], "BALANCED")

    def test_target_hit_before_recovery_is_recorded(self):
        target = float(self._state()["positions"][0]["target_inr"])
        initial = self._cycle(TapeFeed(NOW, target+1))
        self.assertEqual(initial["fills"][0]["side"], "SELL")
        second = self._cycle(TapeFeed(NOW+timedelta(minutes=1), self.entry),
                             NOW+timedelta(minutes=1))
        self.assertEqual(second["fills"], [])
        self.assertEqual(self._state()["positions"], [])

    def test_source_t1_sells_half_and_moves_remainder_stop_to_breakeven(self):
        position = self._state()["positions"][0]
        self.assertIn("t1_inr", position)
        self.assertGreater(position["t1_plan_quantity"], 0)
        before = position["quantity"]
        t1 = float(position["t1_inr"])
        result = self._cycle(TapeFeed(NOW, t1+1))
        self.assertEqual(result["fills"][0]["quantity"], before//2)
        remaining = self._state()["positions"][0]
        self.assertEqual(remaining["quantity"], before-before//2)
        self.assertEqual(remaining["t1_filled_quantity"], before//2)
        self.assertGreaterEqual(remaining["trailing_stop_inr"],
                                remaining["average_cost_inr"])
        later = NOW+timedelta(minutes=1)
        t2 = float(remaining["target_inr"])
        final = self._cycle(TapeFeed(later, t2+1), later)
        self.assertEqual(final["fills"][0]["quantity"], remaining["quantity"])
        self.assertEqual(self._state()["positions"], [])

    def test_stop_supersedes_unfilled_t1_exit(self):
        position = self._state()["positions"][0]
        t1 = float(position["t1_inr"])
        stop = float(position["stop_inr"])
        pending = self._cycle(TapeFeed(NOW, t1+1, qty=None))
        self.assertEqual(pending["fills"], [])
        self.assertEqual(self._state()["orders"][-1]["reason"], "TARGET_T1")
        later = NOW+timedelta(minutes=1)
        result = self._cycle(TapeFeed(later, stop-1), later)
        self.assertEqual(result["fills"][0]["side"], "SELL")
        self.assertEqual(self._state()["orders"][-2]["status"], "CANCELLED")
        self.assertEqual(self._state()["positions"], [])

    def test_missing_depth_stages_intent_but_does_not_sell(self):
        stop = float(self._state()["positions"][0]["stop_inr"])
        result = self._cycle(TapeFeed(NOW, stop-1, qty=None))
        self.assertEqual(result["fills"], [])
        self.assertEqual(len(self._state()["positions"]), 1)
        self.assertEqual(len(result["pending_exits"]), 1)
        self.assertEqual(result["pending_exits"][0]["status"],
                         "TOP_OF_BOOK_QUANTITY_UNAVAILABLE")
        self.assertEqual(reconcile(self._state())["status"], "BALANCED")

    def test_restart_resumes_same_pending_sell_once(self):
        stop = float(self._state()["positions"][0]["stop_inr"])
        self._cycle(TapeFeed(NOW, stop-1, qty=None))
        before = len(self._state()["orders"])
        later = NOW+timedelta(minutes=1)
        settled = self._cycle(TapeFeed(later, stop-1, qty=100000), later)
        self.assertEqual(settled["fills"][0]["side"], "SELL")
        self.assertEqual(len(self._state()["orders"]), before)
        self.assertEqual(self._state()["positions"], [])
        repeat = self._cycle(TapeFeed(later, stop-1, qty=100000), later)
        self.assertEqual(repeat["fills"], [])

    def test_partial_exit_remainder_is_retained(self):
        stop = float(self._state()["positions"][0]["stop_inr"])
        initial_qty = self._state()["positions"][0]["quantity"]
        self.assertGreater(initial_qty, 1)
        first = self._cycle(TapeFeed(NOW, stop-1, qty=1))
        self.assertEqual(first["fills"][0]["quantity"], 1)
        self.assertEqual(self._state()["positions"][0]["quantity"], initial_qty-1)
        same = self._cycle(TapeFeed(NOW, stop-1, qty=1))
        self.assertEqual(same["fills"], [])
        later = NOW+timedelta(minutes=1)
        second = self._cycle(TapeFeed(later, stop-1, qty=100000), later)
        self.assertEqual(second["fills"][0]["quantity"], initial_qty-1)
        self.assertEqual(self._state()["positions"], [])

    def test_feed_outage_keeps_position_and_does_not_invent_fill(self):
        stop = float(self._state()["positions"][0]["stop_inr"])
        result = self._cycle(TapeFeed(NOW, stop-1, bad_bar=True))
        self.assertEqual(result["fills"], [])
        self.assertEqual(len(result["pending_exits"]), 1)
        self.assertEqual(self._state()["positions"][0]["quantity"],
                         result["pending_exits"][0]["remaining"])

    def test_stale_future_and_unofficial_quotes_fail_closed(self):
        stop = float(self._state()["positions"][0]["stop_inr"])
        for offset, provider in ((40, "UPSTOX"), (-5, "UPSTOX"), (1, "YAHOO")):
            with self.subTest(offset=offset, provider=provider):
                initial_orders = len(self._state()["orders"])
                result = self._cycle(TapeFeed(NOW, stop-1, quote_offset=offset,
                                              source=provider))
                self.assertEqual(result["fills"], [])
                self.assertGreater(len(result["alerts"]), 0)
                self.assertEqual(len(self._state()["orders"]), initial_orders)

    def test_quote_before_position_entry_does_not_trigger_exit(self):
        state = self._state()
        state["positions"][0]["opened_at"] = (NOW + timedelta(minutes=1)).isoformat()
        ov._save(self.path, state)
        stop = float(state["positions"][0]["stop_inr"])
        result = self._cycle(TapeFeed(NOW, stop-3))
        self.assertEqual(result["fills"], [])
        self.assertEqual(len(self._state()["positions"]), 1)
        self.assertIn("QUOTE_BEFORE_POSITION_ENTRY",
                      [item["status"] for item in result["alerts"]])

    def test_weekend_does_not_fetch_or_fill(self):
        saturday = datetime(2026, 11, 7, 11, 0, tzinfo=IST)
        feed = TapeFeed(saturday, 1)
        result = self._cycle(feed, saturday)
        self.assertEqual(result["status"], "MARKET_CLOSED")
        self.assertEqual(feed.calls, [])

    def test_swing_and_intraday_account_isolation(self):
        stop = float(self._state()["positions"][0]["stop_inr"])
        other = self.root/"trader/state/paper-lifecycle.json"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text('{"opaque": "intraday state"}', encoding="utf-8")
        snapshot = other.read_bytes()
        self._cycle(TapeFeed(NOW, stop-1))
        self.assertEqual(other.read_bytes(), snapshot)

    def test_live_quote_is_not_misreported_as_verified_eod(self):
        pos = self._state()["positions"][0]
        self._cycle(TapeFeed(NOW, self.entry))
        view = ov.overview(self.root, "swing")
        self.assertEqual(view["swing_protected_positions"][0]["ticker"], NAME)
        self.assertEqual(view["valuation_status"], "NO_VERIFIED_EOD_MARK")
        self.assertIsNotNone(view["swing_protection"])

    def test_health_records_monitor_status_without_broker_orders(self):
        self._cycle(TapeFeed(NOW, self.entry))
        hb = swing_protection.health(self.root, now=NOW)
        self.assertEqual(hb["status"], "MONITOR_OK")
        self.assertFalse(hb["orders_possible"])


if __name__ == "__main__":
    from unittest import main
    main()
