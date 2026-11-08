"""Heavy deterministic paper-ledger adversarial exercises (no broker API).

Orders are local paper objects; assert cash integrity and position
reconciliation under repeated buys, sells, duplicates, and overcommit.
"""
import copy
from datetime import timedelta
from pathlib import Path
from unittest import TestCase

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.paper_accounting import reconcile
from india_trader.paper_lifecycle import _blank, load_config
from tests.test_paper_lifecycle import DAY

TICKER = "RELIANCE.NS"


def buy_order(label, quantity=10, reserve=1050.0):
    return {
        "id": "BUY|" + label, "ticker": TICKER,
        "instrument_id": "NSE:RELIANCE-EQ", "signal_id": label,
        "side": "BUY", "quantity": quantity, "reserved_inr": reserve,
        "reserve_per_share_inr": 105.0, "max_fill_price_inr": 105.0,
        "stop_inr": 90.0, "target_inr": 120.0, "risk_cap_inr": 3000.0,
        "risk_fingerprint": "synthetic-test", "expires_at": (DAY + timedelta(minutes=3)).isoformat(),
    }


def sell_order(label, quantity):
    return {
        "id": "SELL|" + label, "ticker": TICKER,
        "instrument_id": "NSE:RELIANCE-EQ", "signal_id": label,
        "side": "SELL", "quantity": quantity, "reserved_inr": 0,
        "reason": "STOP_OR_TRAIL", "risk_fingerprint": "synthetic-test",
    }


def tape():
    return {
        "ticker": TICKER, "price": 100.0, "bid": 99.95, "ask": 100.05,
        "bid_quantity": 10000, "ask_quantity": 10000,
        "provider": "UPSTOX", "time": DAY.isoformat(),
    }


class FinalPaperBrokerSafetyStress(TestCase):
    def setUp(self):
        self.cfg = load_config(Path("examples/paper_lifecycle_config.json"))
        # Exercise the independent non-intraday local-paper accounting mode.
        self.cfg["intraday_book_required"] = False
        self.state = _blank(self.cfg)
        self.broker = LocalPaperBroker(self.state, self.cfg)

    def fill_buy(self, label, shares=10):
        order = self.broker.submit(buy_order(label, shares, 105.0 * shares), DAY)
        filled = self.broker.fill(order, DAY, tape(), 10000, DAY.isoformat())
        self.assertIsNotNone(filled)
        self.assertEqual(filled["quantity"], shares)
        self.assertEqual(order["status"], "FILLED")
        return order

    def test_fractional_boolean_and_zero_share_orders_are_rejected(self):
        for quantity in (0, -1, 1.25, True, "2", None):
            with self.subTest(quantity=quantity):
                bad = buy_order("invalid", quantity=quantity)
                with self.assertRaises(ValueError):
                    self.broker.submit(bad, DAY)
                self.assertEqual(self.state["orders"], [])
        self.assertEqual(reconcile(self.state)["status"], "BALANCED")

    def test_negative_and_nonfinite_reservations_never_inflate_available_cash(self):
        original = self.broker.available_cash()
        for reserve in (-20, "-0.01", float("nan"), float("inf")):
            with self.subTest(reserve=reserve):
                with self.assertRaises(ValueError):
                    self.broker.submit(buy_order("bad-reservation", reserve=reserve), DAY)
                self.assertEqual(self.broker.available_cash(), original)
        self.assertEqual(self.state["orders"], [])
        self.assertEqual(reconcile(self.state)["status"], "BALANCED")

    def test_invalid_swing_t1_leaves_cash_and_positions_unchanged(self):
        order_data = buy_order("swing-invalid-t1", quantity=2, reserve=210.0)
        order_data["source_strategy"] = "swing"
        order_data["t1_inr"] = 85.0  # Must be strictly above the 90 stop.
        order = self.broker.submit(order_data, DAY)
        before = copy.deepcopy(self.state)
        with self.assertRaisesRegex(ValueError, "invalid source Swing T1"):
            self.broker.fill(order, DAY, tape(), 10000, "bar-invalid")
        self.assertEqual(self.state, before)
        self.assertEqual(reconcile(self.state)["status"], "BALANCED")

    def test_malformed_broker_money_cannot_create_a_partial_ledger_fill(self):
        order = self.broker.submit(buy_order("bad-market-number"), DAY)
        before = copy.deepcopy(self.state)
        damaged_quote = {**tape(), "price": "unparseable"}
        with self.assertRaises(ValueError):
            self.broker.fill(order, DAY, damaged_quote, 10000, "bar-invalid")
        self.assertEqual(self.state, before)
        self.assertEqual(reconcile(self.state)["status"], "BALANCED")

    def test_malformed_decimal_reservation_is_a_safe_value_error(self):
        with self.assertRaisesRegex(ValueError, "invalid paper order reservation"):
            self.broker.submit(buy_order("bad-res", reserve="not money"), DAY)
        self.assertEqual(self.state["orders"], [])

    def test_multiple_overnight_sells_cannot_overcommit_existing_holding(self):
        self.fill_buy("opened", 10)
        first = self.broker.submit(sell_order("first", 6), DAY)
        with self.assertRaisesRegex(ValueError, "exceeds available holding"):
            self.broker.submit(sell_order("overcommitted", 5), DAY)
        second = self.broker.submit(sell_order("second", 4), DAY)
        self.assertEqual(sum(order["quantity"] - order["filled_quantity"]
                             for order in self.broker.pending(TICKER, "SELL")), 10)
        self.assertEqual(reconcile(self.state)["status"], "BALANCED")
        first_fill = self.broker.fill(first, DAY, tape(), 10000, "bar-1")
        second_fill = self.broker.fill(second, DAY, tape(), 10000, "bar-2")
        self.assertEqual((first_fill["quantity"], second_fill["quantity"]), (6, 4))
        self.assertEqual(self.state["positions"], [])
        self.assertEqual(reconcile(self.state)["status"], "BALANCED")

    def test_duplicate_order_or_repeated_fill_does_not_sell_twice(self):
        self.fill_buy("opened", 10)
        sell = self.broker.submit(sell_order("terminal", 10), DAY)
        with self.assertRaisesRegex(ValueError, "duplicate paper order ID"):
            self.broker.submit(sell_order("terminal", 10), DAY)
        self.assertEqual(self.broker.fill(sell, DAY, tape(), 10000, "bar-a")["quantity"], 10)
        with self.assertRaisesRegex(ValueError, "not pending"):
            self.broker.fill(sell, DAY, tape(), 10000, "bar-b")
        self.assertEqual(reconcile(self.state)["status"], "BALANCED")
        self.assertEqual(self.state["positions"], [])

    def test_70_repeated_buy_sell_cycles_reconcile_without_duplicate_holdings(self):
        for i in range(70):
            label = f"round-{i}"
            self.fill_buy(label, 2)
            sell = self.broker.submit(sell_order(label, 2), DAY)
            self.assertEqual(self.broker.fill(
                sell, DAY, tape(), 10000, f"sell-{i}")["quantity"], 2)
            self.assertEqual(self.state["positions"], [])
            self.assertEqual(reconcile(self.state)["status"], "BALANCED")
        self.assertEqual(len(self.state["orders"]), 140)
        self.assertEqual(len(self.state["trades"]), 70)
        self.assertLess(self.state["cash_inr"], self.state["initial_capital_inr"])
