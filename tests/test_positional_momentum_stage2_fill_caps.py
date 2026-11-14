"""Stage 2: every partial BUY fill must honor fresh sector/slot/value caps.

Deterministic read-only risk fixtures; no exchange, credential or live broker.
The full test suite and Linux/Windows integration validation remain with Codex.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, time, timedelta
import unittest
from unittest.mock import patch

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import IST
from india_trader.positional_momentum import PROFILE, allocate
from india_trader.positional_momentum_entry import (
    MorningEntryError, fill_room)
from india_trader.positional_entry_session import _fresh_flags_match

AT = datetime(2026, 11, 16, 10, 5, tzinfo=IST)


def order(ticker="TEST.NS", sector="SECTOR_A", shares=50, *,
          order_id="POSITIONALE|monthly-1|BUY|TEST.NS"):
    return {
        "id": order_id, "ticker": ticker, "side": "BUY",
        "quantity": shares, "filled_quantity": 0, "status": "PENDING",
        "reserved_inr": float(shares * 1010),
        "sector": sector, "max_fill_price_inr": 1010.0,
        "source_strategy": "positional", "strategy_version": PROFILE,
        "signal_id": order_id, "execution_model": "NEXT_SESSION_INTRADAY_PAPER",
    }


def position(ticker, sector, shares=1):
    return {"ticker": ticker, "sector": sector, "quantity": shares,
            "strategy_version": PROFILE, "signal_id": ticker + "-old"}


def state(*, cash=100000, held=(), pending=(), mark_at=AT):
    stocks = [dict(x) for x in held]
    marks = {p["ticker"]: {
        "price_inr": 1000.0, "provider": "UPSTOX",
        "mark_kind": "LIVE_INTRADAY_BROKER", "at": mark_at.isoformat(),
    } for p in stocks}
    return {
        "account_kind": "OVERNIGHT_PAPER", "overnight_strategy": "positional",
        "portfolio_id": "overnight-positional", "mode": "PAPER_ONLY",
        "orders_possible": False, "active_strategy_version": PROFILE,
        "positions": stocks, "orders": [dict(o) for o in pending],
        "events": [], "cash_inr": float(cash), "last_marks": marks,
    }


def quote(ticker="TEST.NS"):
    return {
        "ticker": ticker, "provider": "UPSTOX", "price": 1000.0,
        "bid": 999.0, "ask": 1000.0,
        "bid_quantity": 1000, "ask_quantity": 1000,
        "time": AT.isoformat(),
    }


class AtomicFillAdmission(unittest.TestCase):
    def setUp(self):
        patcher = patch("india_trader.market_scanner.session",
                        return_value=(time(9, 15), time(15, 15)))
        self.addCleanup(patcher.stop)
        patcher.start()
        proof = patch("india_trader.market_session_runtime.current_window",
                      return_value={"kind": "NORMAL"})
        self.addCleanup(proof.stop)
        proof.start()

    def room(self, ledger, item, requested=50, clock=AT):
        broker = LocalPaperBroker(ledger, {})
        return fill_room(ledger, broker, item, clock, quote(item["ticker"]),
                         1000.0, requested)

    def test_new_five_slot_account_never_exceeds_twenty_percent(self):
        item = order()
        ledger = state(pending=[item])
        self.assertEqual(self.room(ledger, ledger["orders"][0]), (20, "READY"))

    def test_fees_reduce_cap_denominators_before_fill(self):
        item = order(shares=1)
        ledger = state(cash=10000, pending=[item])
        brokerage = LocalPaperBroker(ledger, {})
        self.assertEqual(
            fill_room(ledger, brokerage, ledger["orders"][0], AT, quote(),
                      price=2000.0, requested=1), (1, "READY"))
        adjusted, reason = fill_room(
            ledger, brokerage, ledger["orders"][0], AT, quote(),
            price=2000.0, requested=1, fee_budget=100)
        self.assertEqual(adjusted, 0)
        self.assertEqual(reason, "FILL_TIME_CONCENTRATION_CAP")

    def test_two_existing_sector_names_block_third_new_name(self):
        item = order()
        ledger = state(held=[
            position("FIRST.NS", "SECTOR_A", 1),
            position("SECOND.NS", "SECTOR_A", 1),
        ], pending=[item])
        size, reason = self.room(ledger, ledger["orders"][0])
        self.assertEqual(size, 0)
        self.assertEqual(reason, "FILL_TIME_SECTOR_NAME_LIMIT")

    def test_sector_cap_uses_actual_marked_notional(self):
        item = order()
        ledger = state(cash=10000, held=[
            position("FIRST.NS", "SECTOR_A", 30),
        ], pending=[item])
        qty, reason = self.room(ledger, ledger["orders"][0])
        self.assertEqual(qty, 0)
        self.assertEqual(reason, "FILL_TIME_CONCENTRATION_CAP")

    def test_five_filled_slots_block_sixth(self):
        item = order()
        held = [position("STOCK" + str(i) + ".NS", "SEC" + str(i), 1)
                for i in range(5)]
        ledger = state(held=held, pending=[item])
        self.assertEqual(self.room(ledger, ledger["orders"][0]),
                         (0, "FILL_TIME_PORTFOLIO_SLOTS_EXCEEDED"))

    def test_other_pending_orders_also_reserve_sector_names(self):
        item = order()
        a = order("PENDING1.NS", "SECTOR_A", 1,
                  order_id="POSITIONALE|monthly-1|BUY|PENDING1.NS")
        b = order("PENDING2.NS", "SECTOR_A", 1,
                  order_id="POSITIONALE|monthly-1|BUY|PENDING2.NS")
        ledger = state(pending=[item, a, b])
        self.assertEqual(self.room(ledger, ledger["orders"][0]),
                         (0, "FILL_TIME_SECTOR_NAME_LIMIT"))

    def test_special_session_matching_normal_hours_still_blocks_buy(self):
        item = order()
        ledger = state(pending=[item])
        with patch("india_trader.market_session_runtime.current_window",
                   return_value={"kind": "SPECIAL"}):
            with self.assertRaisesRegex(
                    MorningEntryError,
                    "MOMENTUM_FILL_REQUIRES_FRESH_NORMAL_PROOF"):
                self.room(ledger, ledger["orders"][0])

    def test_missing_open_status_proof_blocks_buy(self):
        item = order()
        ledger = state(pending=[item])
        with patch("india_trader.market_session_runtime.current_window",
                   return_value=None):
            with self.assertRaisesRegex(
                    MorningEntryError,
                    "MOMENTUM_FILL_REQUIRES_FRESH_NORMAL_PROOF"):
                self.room(ledger, ledger["orders"][0])

    def test_staged_buy_sector_must_match_fresh_exchange_audit(self):
        plan = {"sector": "FINANCIAL_SERVICES"}
        audited = {
            "sector": "FINANCIAL_SERVICES",
            "adjusted_prices_verified": True,
            "surveillance_verified": True,
            "circuit_history_verified": True,
            "asm_stage": 0, "gsm_stage": 0, "t2t": False,
        }
        self.assertTrue(_fresh_flags_match(plan, audited))
        revised = {**audited, "sector": "INDUSTRIALS"}
        self.assertFalse(_fresh_flags_match(plan, revised))
        self.assertFalse(_fresh_flags_match(plan, {
            **audited, "surveillance_verified": False}))
        self.assertFalse(_fresh_flags_match(plan, None))

    def test_stale_or_missing_live_marks_fail_closed(self):
        item = order()
        ledger = state(held=[position("EXISTING.NS", "OTHER")],
                       pending=[item],
                       mark_at=AT - timedelta(minutes=4))
        with self.assertRaisesRegex(MorningEntryError,
                                    "FILL_TIME_EXPOSURE_MARK_STALE"):
            self.room(ledger, ledger["orders"][0])
        self.assertEqual(ledger["cash_inr"], 100000.0)

    def test_broker_rejects_new_fill_before_any_cash_or_share_change(self):
        item = order()
        ledger = state(cash=10000, held=[
            position("FIRST.NS", "SECTOR_A", 30),
        ], pending=[item])
        previous_cash = ledger["cash_inr"]
        previous_positions = deepcopy(ledger["positions"])
        previous_events = deepcopy(ledger["events"])
        broker = LocalPaperBroker(ledger, {
            "flat_by_ist": "OVERNIGHT_HOLD",
            "session_root": ".",
            "intraday_book_required": True,
            "max_quote_age_seconds": 30,
            "max_volume_participation_pct": 5,
            "slippage_bps_per_side": 0,
        })
        response = broker.fill(ledger["orders"][0], AT, quote(),
                               bar_volume=100000, bar_start=AT.isoformat())
        self.assertIsNone(response)
        self.assertEqual(ledger["orders"][0]["pending_reason"],
                         "FILL_TIME_CONCENTRATION_CAP")
        self.assertEqual(ledger["cash_inr"], previous_cash)
        self.assertEqual(ledger["positions"], previous_positions)
        self.assertEqual(ledger["events"], previous_events)

    def test_market_change_between_partial_fills_shrinks_next_slice(self):
        item = order(shares=50)
        ledger = state(pending=[item])
        first, _ = self.room(ledger, ledger["orders"][0])
        self.assertEqual(first, 20)
        # Simulate an already recorded earlier 10-share paper fill and a
        # later increase in marked sector exposure. The next slice is
        # independently admitted: no stale initial 50-share permission.
        ledger["cash_inr"] = 90000.0
        ledger["positions"].append({
            **position("TEST.NS", "SECTOR_A", 10),
            "signal_id": item["signal_id"],
        })
        ledger["last_marks"]["TEST.NS"] = {
            "price_inr": 1000.0, "provider": "UPSTOX",
            "mark_kind": "LIVE_INTRADAY_BROKER", "at": AT.isoformat(),
        }
        ledger["orders"][0]["filled_quantity"] = 10
        ledger["orders"][0]["status"] = "PARTIAL"
        second, _ = self.room(ledger, ledger["orders"][0], requested=40)
        self.assertEqual(second, 10)


if __name__ == "__main__":
    unittest.main()
