"""F-01: terminal stop/target must prevent Swing/Positional entry remainders.

Uses production paper ledger and existing deterministic fake Upstox 1m tape.
No broker order API, network or AI calls.
"""
from datetime import timedelta
from unittest import TestCase

from india_trader import overnight_paper as ov, swing_protection, positional_protection
from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.paper_accounting import reconcile
from tests.test_swing_intraday_entry import (
    SwingEntryModelTests, IntradayTape, NEXT as SWING_NEXT)
from tests.test_positional_intraday_entry import (
    PositionalEntryTests, NEXT as POSITIONAL_NEXT)
from tests.test_swing_market_hours import TapeFeed
from tests.test_step8_overnight import NAME


class F01EntryRemainderTests(TestCase):
    def _swing(self):
        fixture = SwingEntryModelTests("test_opted_in_buy_uses_broker_quote_depth_and_delivery_costs")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        first = swing_protection.once(fixture.root, now=SWING_NEXT,
                                      manager=fixture.tape(depth=1))
        self.assertIn("BUY_FILLED", [x["status"] for x in first["entry_events"]])
        state = fixture.state()
        buy = next(x for x in state["orders"] if x["side"] == "BUY")
        self.assertEqual(buy["status"], "PARTIAL")
        self.assertGreater(buy["quantity"], 1)
        self.assertEqual(state["positions"][0]["quantity"], 1)
        return fixture, buy

    def _positional(self):
        fixture = PositionalEntryTests("test_next_session_buy_uses_real_book_depth_and_delivery_fees")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.assertEqual(fixture.stage()["status"], "STAGED")
        first = positional_protection.once(fixture.root, now=POSITIONAL_NEXT,
                                           manager=fixture.tape(qty=1))
        self.assertIn("PAPER_FILL_RECORDED",
                      [x["status"] for x in first["entry_events"]])
        state = fixture.state()
        buy = next(x for x in state["orders"] if x["side"] == "BUY")
        self.assertEqual(buy["status"], "PARTIAL")
        self.assertGreater(buy["quantity"], 1)
        self.assertEqual(state["positions"][0]["quantity"], 1)
        return fixture, buy

    def _stop_swing(self, fixture, *, depth=1):
        at = SWING_NEXT + timedelta(minutes=1)
        stop = fixture.state()["positions"][0]["stop_inr"]
        outcome = swing_protection.once(fixture.root, now=at,
                    manager=IntradayTape(at, stop - 1, depth=depth))
        return at, outcome

    def test_swing_partial_buy_stop_then_recovery_after_restart(self):
        fixture, buy = self._swing()
        at, result = self._stop_swing(fixture)
        self.assertEqual(result["fills"][0]["side"], "SELL")
        saved = fixture.state()
        self.assertEqual(saved["positions"], [])
        order = next(x for x in saved["orders"] if x["id"] == buy["id"])
        self.assertEqual(order["status"], "CANCELLED")
        self.assertEqual(order["filled_quantity"], 1)
        self.assertEqual(order["reserved_inr"], 0)
        self.assertIn(buy["id"], saved["blocked_signal_ids"])
        self.assertIn(buy["signal_id"], saved["blocked_signal_ids"])
        self.assertEqual(sum(e["kind"] == "ENTRY_INVALIDATED" for e in saved["events"]), 1)
        self.assertEqual(reconcile(saved)["status"], "BALANCED")
        after = at + timedelta(minutes=1)
        recovered = swing_protection.once(fixture.root, now=after,
                        manager=IntradayTape(after, fixture.entry - .05))
        self.assertEqual(recovered["fills"], [])
        self.assertEqual(fixture.state()["positions"], [])
        self.assertEqual(reconcile(fixture.state())["status"], "BALANCED")

    def test_swing_stop_intent_cancels_buy_even_without_sell_depth(self):
        fixture, buy = self._swing()
        at, result = self._stop_swing(fixture, depth=None)
        self.assertEqual(result["fills"], [])
        self.assertTrue(result["pending_exits"])
        saved = fixture.state()
        self.assertEqual(next(x for x in saved["orders"] if x["id"] == buy["id"])["status"],
                         "CANCELLED")
        self.assertEqual(saved["positions"][0]["quantity"], 1)
        self.assertEqual(reconcile(saved)["status"], "BALANCED")

    def test_positional_partial_buy_stop_then_recovery_after_restart(self):
        fixture, buy = self._positional()
        at = POSITIONAL_NEXT + timedelta(minutes=1)
        stop = fixture.state()["positions"][0]["stop_inr"]
        stopped = positional_protection.once(fixture.root, now=at,
                    manager=TapeFeed(at, stop - 1, qty=1))
        self.assertEqual(stopped["fills"][0]["side"], "SELL")
        saved = fixture.state()
        self.assertEqual(saved["positions"], [])
        self.assertEqual(next(x for x in saved["orders"] if x["id"] == buy["id"])["status"],
                         "CANCELLED")
        self.assertIn(buy["id"], saved["blocked_signal_ids"])
        self.assertEqual(reconcile(saved)["status"], "BALANCED")
        later = at + timedelta(minutes=1)
        recovered = positional_protection.once(fixture.root, now=later,
                    manager=fixture.tape(at=later, price=fixture.reference))
        self.assertEqual(recovered["fills"], [])
        self.assertEqual(fixture.state()["positions"], [])

    def test_invalidated_signal_rejects_another_buy_submission(self):
        fixture, buy = self._swing()
        at, _ = self._stop_swing(fixture)
        saved = fixture.state()
        broker = LocalPaperBroker(saved, ov._broker_settings(saved))
        self.assertTrue(broker.entry_invalidated(buy["signal_id"]))
        self.assertFalse(broker.entry_invalidated("UNRELATED_NEW_SIGNAL"))
        with self.assertRaisesRegex(ValueError, "invalidated"):
            broker.submit({"id": "REENTRY-ATTEMPT", "ticker": NAME, "side": "BUY",
                           "signal_id": buy["signal_id"], "quantity": 1,
                           "reserved_inr": 0.0}, at)
        self.assertEqual(reconcile(saved)["status"], "BALANCED")

    def test_preupgrade_historical_stop_still_blocks_reentry(self):
        fixture, buy = self._swing()
        at, _ = self._stop_swing(fixture)
        saved = fixture.state()
        saved["blocked_signal_ids"] = []  # mimic older portfolio saved without tombstone
        broker = LocalPaperBroker(saved, ov._broker_settings(saved))
        self.assertTrue(broker.entry_invalidated(buy["signal_id"]))
        with self.assertRaisesRegex(ValueError, "invalidated"):
            broker.submit({"id": "PREUPGRADE-REENTRY", "ticker": NAME, "side": "BUY",
                           "signal_id": buy["signal_id"], "quantity": 1,
                           "reserved_inr": 0.0}, at)

    def test_other_strategy_portfolio_ledger_remains_byte_identical(self):
        fixture, _ = self._swing()
        ov.initialize(fixture.root, "positional", 500000, now=SWING_NEXT)
        other = ov._path(fixture.root, "positional")
        old = other.read_bytes()
        self._stop_swing(fixture)
        self.assertEqual(other.read_bytes(), old)

    def test_nonterminal_swing_t1_does_not_block_original_signal(self):
        fixture = SwingEntryModelTests("test_opted_in_buy_uses_broker_quote_depth_and_delivery_costs")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        swing_protection.once(fixture.root, now=SWING_NEXT,
                              manager=fixture.tape(depth=2))
        state = fixture.state()
        buy = next(x for x in state["orders"] if x["side"] == "BUY")
        t1 = state["positions"][0]["t1_inr"]
        at = SWING_NEXT + timedelta(minutes=1)
        swing_protection.once(fixture.root, now=at,
                              manager=IntradayTape(at, t1 + 1, depth=1))
        saved = fixture.state()
        self.assertTrue(any(x["reason"] == "TARGET_T1" for x in saved["orders"]))
        self.assertNotIn(buy["signal_id"], saved["blocked_signal_ids"])
        self.assertEqual(reconcile(saved)["status"], "BALANCED")


if __name__ == "__main__":
    from unittest import main
    main()
