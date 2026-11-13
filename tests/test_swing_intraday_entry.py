"""Opt-in next-session Swing paper-entry model; deterministic read-only fixtures."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from tests.nifty500_fixture import allow_synthetic_nifty500
from india_trader.core import IST
from india_trader import overnight_paper as ov, swing_protection
from india_trader.overnight_settings import DEFAULT, validate
from india_trader.entry_control import control_path, set_control
from india_trader.paper_accounting import reconcile
from tests.test_step8_overnight import swing_report, NAME, SIGNAL_TIME, SETTLE_TIME


NEXT = datetime(2026, 11, 4, 9, 41, 50, tzinfo=IST)


class IntradayTape:
    def __init__(self, at, price, *, depth=100000, volume=1000000,
                 provider="UPSTOX"):
        self.at = at
        self.price = float(price)
        self.depth = depth
        self.volume = volume
        self.provider = provider
        self.calls = []

    def fetch_quote(self, ticker, require_fresh, max_age_seconds):
        assert ticker == NAME and require_fresh
        self.calls.append(("quote", ticker))
        return {"ticker": ticker, "provider": self.provider,
                "entry_ready": self.provider in ("UPSTOX", "FYERS"),
                "price": self.price, "bid": self.price-.05,
                "ask": self.price+.05, "time": (self.at-timedelta(seconds=1)).isoformat(),
                "bid_quantity": self.depth, "ask_quantity": self.depth}

    def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
        assert ticker == NAME and range_ == "1d" and interval == 1
        assert require_entry_ready and allow_yahoo is False
        self.calls.append(("candle", ticker))
        start = self.at.replace(second=0, microsecond=0)-timedelta(minutes=1)
        return {"provider": "UPSTOX", "entry_ready": True,
                "bars": [{"timestamp": start.isoformat(), "volume": self.volume,
                          "high": self.price+.1, "low": self.price-.1,
                          "close": self.price}]}


class SwingEntryModelTests(TestCase):
    def setUp(self):
        allow_synthetic_nifty500(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.report = swing_report()
        self.signal = self.report["signals"][0]
        self.entry = float(self.signal["entry"])
        self.stop = float(self.signal["stop"])
        self.assertGreater(self.entry, self.stop)
        ov.initialize(self.root, "swing", 500000, now=SIGNAL_TIME)
        self.config_path = self.root/"trader/settings/overnight_automation.json"
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(
            {**DEFAULT, "swing_entry_model": "NEXT_SESSION_INTRADAY_PAPER"}),
            encoding="utf-8")
        self.batch = ov.stage(self.root, "swing", self.report, now=SIGNAL_TIME)
        self.ledger = ov._path(self.root, "swing")

    def state(self):
        return ov._load(self.ledger, "swing")

    def tape(self, at=NEXT, *, depth=100000, price=None):
        # Ask equals the source buy-stop trigger.
        return IntradayTape(at, self.entry-.05 if price is None else price, depth=depth)

    def test_explicit_model_pinned_per_batch_and_eod_settlement_disabled(self):
        self.assertEqual(self.batch["status"], "STAGED")
        self.assertEqual(self.batch["earliest_fill"], "NEXT_ELIGIBLE_NSE_SESSION_INTRADAY")
        actual = self.state()["overnight_batches"][0]
        self.assertEqual(actual["execution_model"], "NEXT_SESSION_INTRADAY_PAPER")
        outcome = ov.settle(self.root, "swing", now=SETTLE_TIME)
        self.assertEqual(outcome["status"], "WAIT_INTRADAY_SWING_ENTRY")
        self.assertEqual(self.state()["orders"], [])

    def test_opted_in_buy_uses_broker_quote_depth_and_delivery_costs(self):
        result = swing_protection.once(self.root, now=NEXT, manager=self.tape())
        self.assertIn("BUY_FILLED", [x["status"] for x in result["entry_events"]])
        saved = self.state()
        self.assertEqual(len(saved["positions"]), 1)
        pos = saved["positions"][0]
        self.assertIn("t1_inr", pos)
        self.assertEqual(pos["target_inr"], self.signal["t2"])
        self.assertEqual(saved["orders"][0]["execution_model"], "NEXT_SESSION_INTRADAY_PAPER")
        self.assertGreater(saved["orders"][0]["filled_quantity"], 0)
        self.assertGreater(pos["entry_fees_inr"], 0)
        self.assertEqual(reconcile(saved)["status"], "BALANCED")
        self.assertTrue(all(event.get("paper_only", True) for event in saved["events"]))

    def test_no_paper_buy_when_ask_is_below_buy_stop(self):
        result = swing_protection.once(self.root, now=NEXT, manager=self.tape(price=self.entry-1))
        self.assertIn("AWAITING_SWING_BUY_STOP_TRIGGER",
                      [x["status"] for x in result["entry_events"]])
        self.assertEqual(self.state()["orders"], [])
        self.assertEqual(self.state()["positions"], [])

    def test_wide_spread_blocks_new_buy_without_changing_strategy_signal(self):
        feed = self.tape()
        original = feed.fetch_quote

        def wide(*args, **kwargs):
            doc = original(*args, **kwargs)
            doc["bid"] = doc["price"] - 1.2
            return doc

        feed.fetch_quote = wide
        result = swing_protection.once(self.root, now=NEXT, manager=feed)
        self.assertIn("SWING_ENTRY_SPREAD_TOO_WIDE",
                      [event["status"] for event in result["entry_events"]])
        self.assertEqual(self.state()["orders"], [])
        self.assertEqual(self.state()["positions"], [])

    def test_pending_buy_does_not_fill_on_wide_spread(self):
        first = swing_protection.once(self.root, now=NEXT,
                                       manager=self.tape(depth=None))
        self.assertEqual(first["fills"], [])
        self.assertEqual(self.state()["orders"][0]["status"], "PENDING")
        later = NEXT + timedelta(minutes=1)
        feed = self.tape(later)
        original = feed.fetch_quote

        def wide(*args, **kwargs):
            doc = original(*args, **kwargs)
            doc["bid"] = doc["price"] - 1.2
            return doc

        feed.fetch_quote = wide
        result = swing_protection.once(self.root, now=later, manager=feed)
        self.assertIn("SWING_ENTRY_SPREAD_TOO_WIDE",
                      [event["status"] for event in result["entry_events"]])
        self.assertEqual(self.state()["positions"], [])
        self.assertEqual(self.state()["orders"][0]["status"], "PENDING")

    def test_large_gap_rejected_not_chased(self):
        max_gap = self.entry+(self.entry-self.stop)/2
        result = swing_protection.once(self.root, now=NEXT,
                                       manager=self.tape(price=max_gap+1))
        self.assertIn("SWING_ENTRY_GAP_EXCEEDED",
                      [x["status"] for x in result["entry_events"]])
        self.assertEqual(self.state()["orders"], [])

    def test_missing_depth_keeps_buy_pending_and_close_cancels(self):
        first = swing_protection.once(self.root, now=NEXT, manager=self.tape(depth=None))
        self.assertEqual(first["fills"], [])
        self.assertEqual(self.state()["orders"][0]["status"], "PENDING")
        self.assertEqual(self.state()["positions"], [])
        after = NEXT.replace(hour=15,minute=30,second=1)
        late = swing_protection.once(self.root, now=after)
        self.assertEqual(late["status"], "MARKET_CLOSED")
        state = self.state()
        self.assertEqual(state["orders"][0]["status"], "CANCELLED")
        self.assertEqual(state["overnight_batches"][0]["status"], "EXPIRED")
        self.assertEqual(state["positions"], [])
        self.assertEqual(reconcile(state)["status"], "BALANCED")

    def test_partial_buy_cancels_remainder_after_close_not_holding(self):
        first = swing_protection.once(self.root, now=NEXT, manager=self.tape(depth=1))
        self.assertIn("BUY_FILLED", [x["status"] for x in first["entry_events"]])
        prior_qty = self.state()["positions"][0]["quantity"]
        self.assertEqual(prior_qty, 1)
        after = NEXT.replace(hour=15,minute=31,second=0)
        swing_protection.once(self.root, now=after)
        state = self.state()
        self.assertEqual(state["orders"][0]["status"], "CANCELLED")
        self.assertEqual(state["positions"][0]["quantity"], prior_qty)
        self.assertEqual(state["overnight_batches"][0]["status"], "SETTLED")

    def test_cancelled_buy_reports_persisted_cancellation_reason(self):
        swing_protection.once(self.root, now=NEXT, manager=self.tape(depth=None))
        self.assertEqual(self.state()["orders"][0]["status"], "PENDING")
        later = NEXT + timedelta(seconds=20)
        max_gap = self.entry + (self.entry - self.stop) / 2
        swing_protection.once(self.root, now=later,
                              manager=self.tape(at=later, price=max_gap + 1))
        self.assertEqual(self.state()["orders"][0]["status"], "CANCELLED")
        checked = swing_protection.once(
            self.root, now=later + timedelta(seconds=10),
            manager=self.tape(at=later + timedelta(seconds=10)))
        self.assertTrue(any(row["status"] == "CANCELLED" and
                            row.get("reason") == "SWING_ENTRY_GAP_EXCEEDED"
                            for row in checked["entry_events"]), checked["entry_events"])

    def test_global_halt_prevents_new_buy(self):
        set_control(control_path(self.root/"trader/state/paper-lifecycle.json"),
                    True,"test halt",NEXT)
        result = swing_protection.once(self.root, now=NEXT, manager=self.tape())
        self.assertIn("ENTRY_HALT", [x["status"] for x in result["entry_events"]])
        self.assertEqual(self.state()["positions"], [])

    def test_switching_config_after_staging_never_changes_existing_batch(self):
        self.config_path.write_text(json.dumps(
            {**DEFAULT, "swing_entry_model": "NEXT_COMPLETED_SESSION_CLOSE"}),
            encoding="utf-8")
        self.assertEqual(self.state()["overnight_batches"][0]["execution_model"],
                         "NEXT_SESSION_INTRADAY_PAPER")
        self.assertEqual(ov.settle(self.root, "swing", now=SETTLE_TIME)["status"],
                         "WAIT_INTRADAY_SWING_ENTRY")

    def test_unconfigured_default_remains_legacy(self):
        self.assertEqual(validate({key:v for key,v in DEFAULT.items()
                                   if key != "swing_entry_model"})["swing_entry_model"],
                         "NEXT_COMPLETED_SESSION_CLOSE")


if __name__ == "__main__":
    from unittest import main
    main()
