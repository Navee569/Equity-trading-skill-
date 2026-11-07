"""Targeted regression tests for Intraday paper-execution corrections.

Offline, deterministic fixtures. No credentials or broker order endpoint.
"""
from datetime import datetime, timedelta
import unittest

from india_trader.core import IST
from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.paper_lifecycle import _verified_snapshot, SnapshotError


AT = datetime(2026, 10, 28, 9, 41, 50, tzinfo=IST)
TICKER = "RELIANCE.NS"


def quote(at=AT, price=100.0, bid=99.9, ask=100.1, bid_quantity=10,
          ask_quantity=10):
    return {"ticker": TICKER, "provider": "UPSTOX", "price": price,
            "bid": bid, "ask": ask, "bid_quantity": bid_quantity,
            "ask_quantity": ask_quantity, "time": at.isoformat(),
            "entry_ready": True}


def settings():
    return {"max_quote_age_seconds": 30, "max_volume_participation_pct": 10,
            "slippage_bps_per_side": 10, "modeled_cost_bps_per_side": 0,
            "fixed_fee_inr_per_fill": 0, "flat_by_ist": "15:10"}


def empty_state():
    return {"cash_inr": 100000.0, "positions": [], "orders": [], "events": [],
            "trades": [], "realized_pnl_inr": 0.0}


def sell_state():
    state = empty_state()
    state["positions"] = [{
        "ticker": TICKER, "signal_id": "sig", "quantity": 10,
        "average_cost_inr": 100.0, "cost_basis_inr": 1000.0,
        "entry_fees_inr": 0.0}]
    broker = LocalPaperBroker(state, settings())
    order = broker.submit({
        "id": "EXIT|sig", "ticker": TICKER, "side": "SELL",
        "quantity": 10, "reserved_inr": 0.0, "reason": "STOP_OR_TRAIL",
        "signal_id": "sig"}, AT)
    return state, broker, order


class ExecutionSafetyTests(unittest.TestCase):
    def test_unavailable_bid_quantity_does_not_sell(self):
        state, broker, order = sell_state()
        result = broker.fill(order, AT, quote(bid_quantity=None), 1000, "2026-10-28T09:40:00+05:30")
        self.assertIsNone(result)
        self.assertEqual(state["positions"][0]["quantity"], 10)
        self.assertEqual(order["status"], "PENDING")
        self.assertEqual(order["pending_reason"], "TOP_OF_BOOK_QUANTITY_UNAVAILABLE")

    def test_zero_bid_quantity_does_not_sell(self):
        state, broker, order = sell_state()
        self.assertIsNone(broker.fill(order, AT, quote(bid_quantity=0), 1000,
                                      "2026-10-28T09:40:00+05:30"))
        self.assertEqual(state["positions"][0]["quantity"], 10)

    def test_displayed_depth_caps_partial_fill(self):
        state, broker, order = sell_state()
        filled = broker.fill(order, AT, quote(bid_quantity=3), 1000,
                             "2026-10-28T09:40:00+05:30")
        self.assertEqual(filled["quantity"], 3)
        self.assertEqual(order["status"], "PARTIAL")
        self.assertEqual(state["positions"][0]["quantity"], 7)

    def test_reusing_identical_book_timestamp_cannot_double_sell(self):
        state, broker, order = sell_state()
        q = quote(bid_quantity=3)
        first = broker.fill(order, AT, q, 1000, "2026-10-28T09:40:00+05:30")
        second = broker.fill(order, AT, q, 1000, "2026-10-28T09:40:00+05:30")
        self.assertEqual(first["quantity"], 3)
        self.assertIsNone(second)
        self.assertEqual(state["positions"][0]["quantity"], 7)

    def test_bid_side_and_slippage_used_for_sells(self):
        state, broker, order = sell_state()
        result = broker.fill(order, AT, quote(bid_quantity=10), 1000,
                             "2026-10-28T09:40:00+05:30")
        self.assertLess(result["price_inr"], 99.9)
        self.assertEqual(result["quantity"], 10)
        self.assertEqual(state["positions"], [])

    def test_missing_depth_but_new_quote_can_resume(self):
        state, broker, order = sell_state()
        broker.fill(order, AT, quote(bid_quantity=None), 1000,
                    "2026-10-28T09:40:00+05:30")
        fill = broker.fill(order, AT + timedelta(seconds=2),
                           quote(at=AT + timedelta(seconds=1), bid_quantity=10),
                           1000, "2026-10-28T09:40:00+05:30")
        self.assertIsNotNone(fill)
        self.assertEqual(order["status"], "FILLED")
        self.assertEqual(order.get("pending_reason"), None)

    def test_future_and_stale_quotes_are_rejected(self):
        for at in (AT + timedelta(seconds=1), AT - timedelta(seconds=31)):
            with self.subTest(quote_at=at):
                state, broker, order = sell_state()
                with self.assertRaises(ValueError):
                    broker.fill(order, AT, quote(at=at), 1000,
                                "2026-10-28T09:40:00+05:30")
                self.assertEqual(state["positions"][0]["quantity"], 10)

    def test_duplicate_pending_sell_refused(self):
        state, broker, order = sell_state()
        with self.assertRaisesRegex(ValueError, "already pending"):
            broker.submit({"id": "EXIT|sig2", "ticker": TICKER, "side": "SELL",
                           "quantity": 10, "reserved_inr": 0.0, "reason": "TIME_FLAT"}, AT)
        self.assertEqual(len(state["orders"]), 1)

    def test_no_fill_after_exchange_close(self):
        state, broker, order = sell_state()
        later = AT.replace(hour=15, minute=30, second=0)
        with self.assertRaisesRegex(ValueError, "outside supported NSE"):
            broker.fill(order, later, quote(at=later), 1000,
                        "2026-10-28T15:29:00+05:30")
        self.assertEqual(state["positions"][0]["quantity"], 10)

    def test_quote_validation_uses_end_of_fetch_clock(self):
        class FakeManager:
            now = None
            def fetch_candles(self, *_args, **_kwargs):
                return {"provider": "UPSTOX", "entry_ready": True,
                        "bars": [{"timestamp": "2026-10-28T09:40:00+05:30",
                                  "volume": 500, "high": 101.0}]}
            def fetch_quote(self, *_args, **_kwargs):
                return quote(at=AT + timedelta(seconds=3))
        source = FakeManager()
        snapshot = _verified_snapshot(
            source, TICKER, AT, clock_fn=lambda: AT + timedelta(seconds=4))
        self.assertEqual(snapshot["verified_at"], AT + timedelta(seconds=4))
        self.assertEqual(snapshot["quote"]["provider"], "UPSTOX")

    def test_snapshot_rejects_truly_future_quote(self):
        class FakeManager:
            now = None
            def fetch_candles(self, *_args, **_kwargs):
                return {"provider": "UPSTOX", "entry_ready": True,
                        "bars": [{"timestamp": "2026-10-28T09:40:00+05:30",
                                  "volume": 500, "high": 101.0}]}
            def fetch_quote(self, *_args, **_kwargs):
                return quote(at=AT + timedelta(seconds=6))
        with self.assertRaises(SnapshotError):
            _verified_snapshot(FakeManager(), TICKER, AT,
                               clock_fn=lambda: AT + timedelta(seconds=4))


if __name__ == "__main__":
    unittest.main()
