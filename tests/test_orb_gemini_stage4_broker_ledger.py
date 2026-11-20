"""Stage4 simulated Gemini ORB brokerage ledger acceptance fixtures.

Exercises the REAL LocalPaperBroker mutation and simulated fee/risk logic,
with ONLY official-source readers mocked (no exchange or live broker calls).
"""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, time, timedelta
from unittest import TestCase
from unittest.mock import patch

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import IST
from india_trader.orb_gemini import PROFILE

AT = datetime(2026, 11, 16, 9, 36, tzinfo=IST)
SOURCE = "2026-11-13"
TICKER = "TEST1.NS"


def ledger():
    return {
        "mode": "PAPER_ONLY",
        "orders_possible": False,
        "cash_inr": 100000.0,
        "realized_pnl_inr": 0.0,
        "initial_capital_inr": 100000.0,
        "active_strategy_version": PROFILE,
        "positions": [], "orders": [], "events": [], "trades": [],
        "last_marks": {},
        "blocked_signal_ids": [], "seen_signals": [],
        "orb_gemini_events": {
            "as_of": SOURCE, "entry_day": "2026-11-16",
            "schema": 1, "paper_only": True,
        },
        "orb_gemini_macro_proof": {
            "date": AT.date().isoformat(),
            "status": "CLEAR_FOR_ENTRY_RESEARCH",
        },
        "orb_gemini_live_index_proof": {
            "at": AT.isoformat(), "provider": "UPSTOX",
            "price": 1000, "official_previous_close": 1010,
        },
    }


def settings():
    return {
        "flat_by_ist": "15:10",
        "session_root": ".",
        "slippage_bps_per_side": 0,
        "max_volume_participation_pct": 10,
        "max_quote_age_seconds": 30,
        "modeled_cost_bps_per_side": 0,
        "fixed_fee_inr_per_fill": 0,
    }


def order():
    return {
        "id": "BUY|2026-11-16|TEST1.NS|orb|2026-11-16T09:30:00+05:30",
        "signal_id": "2026-11-16|TEST1.NS|orb|2026-11-16T09:30:00+05:30",
        "ticker": TICKER, "instrument_id": "NSE:TEST1-EQ",
        "sector": "TECHNOLOGY",
        "strategy_version": PROFILE, "source_strategy": "intraday",
        "execution_model": "INTRADAY_ORB_GEMINI_PAPER",
        "side": "BUY", "quantity": 100,
        "reserved_inr": 10500.0, "reserve_per_share_inr": 105.0,
        "stop_inr": 100.5, "target_inr": 103.5,
        "max_fill_price_inr": 105,
        "risk_cap_inr": 500, "filled_risk_inr": 0,
        "source_date": SOURCE, "source_index_sha256": "a"*64,
        "prior_close_inr": 100.5, "session_open_price_inr": 101.0,
        "verified_index_previous_close_inr": 1010.0,
        "initial_atr14_5m": 0.55,
        "source_completed_five_at": "2026-11-16T09:30:00+05:30",
        "expires_at": "2026-11-16T09:40:00+05:30",
        "entry_spread_limit_pct": .12, "paper_only": True,
    }


def quote():
    return {
        "ticker": TICKER, "provider": "UPSTOX",
        "entry_ready": True,
        "time": AT.isoformat(),
        "price": 101.5, "bid": 101.46, "ask": 101.5,
        "bid_quantity": 1000, "ask_quantity": 1000,
    }


class BrokerPaperLedgerRegressions(TestCase):
    def source_patches(self, *, matching=True):
        stack = ExitStack()
        stack.enter_context(patch(
            "india_trader.market_scanner.session",
            return_value=(time(9, 15), time(15, 15))))
        stack.enter_context(patch(
            "india_trader.market_session_runtime.current_window",
            return_value={"kind": "NORMAL"}))
        stack.enter_context(patch(
            "india_trader.nifty500_universe.current_nifty500_master",
            return_value={TICKER: "INE00000001"}))
        stack.enter_context(patch(
            "india_trader.intraday_orb_universe.load",
            return_value={
                "research_date": SOURCE, "index_sha256":
                "a"*64 if matching else "f"*64,
                "market": {"provider": "UPSTOX",
                           "nifty500_close": 1010.0},
                "watchlist": [
                    {"ticker": TICKER, "sector": "TECHNOLOGY",
                     "prev_close": 100.5,
                     "strategy_version": PROFILE,
                     "nse_event_clear": True,
                     "stock_sma50": 90, "median_turnover_inr": 550_000_000,
                     "average_volume_20": 1_000_000,
                     "prior_day_relative_volume": 2,
                     "nifty500_sma50": 900}],
            }))
        stack.enter_context(patch(
            "india_trader.orb_gemini.validate_nightly"))
        stack.enter_context(patch(
            "india_trader.orb_macro_blackout.entry_clear",
            return_value={"status": "CLEAR_FOR_ENTRY_RESEARCH",
                          "date": AT.date().isoformat()}))
        stack.enter_context(patch(
            "india_trader.swing_nse_events.check",
            return_value=(True, [])))
        return stack

    def test_canonical_order_and_paper_fill_journal_are_same_record(self):
        state = ledger()
        broker = LocalPaperBroker(state, settings())
        with self.source_patches():
            submitted = broker.submit(order(), AT)
            self.assertIs(submitted, state["orders"][0])
            result = broker.fill(
                submitted, AT, quote(), 10000,
                "2026-11-16T09:35:00+05:30")
        self.assertEqual(result["quantity"], 100)
        self.assertEqual(submitted["status"], "FILLED")
        self.assertEqual(state["orders"][0]["filled_quantity"], 100)
        self.assertEqual(state["positions"][0]["quantity"], 100)
        self.assertEqual(state["positions"][0]["exit_mode"],
                         "ORB_GEMINI_R_MILESTONES")
        self.assertEqual(state["positions"][0]["stop_inr"], 100.5)
        self.assertEqual(state["positions"][0]["target_inr"], 103.5)
        self.assertEqual(
            len([e for e in state["events"]
                 if e["kind"] == "SIMULATED_FILL"]), 1)
        self.assertEqual(result["fee_inr"], 12.65)
        self.assertEqual(state["cash_inr"], 89837.35)
        fill_event = next(event for event in state["events"]
                          if event["kind"] == "SIMULATED_FILL")
        self.assertEqual(fill_event["charges"]["total_inr"], 12.65)
        self.assertEqual(fill_event["stage5_execution_fee_policy"],
                         "upstox-nse-cash-2026-03-v1")

    def test_stale_live_index_never_mutates_cash_or_positions(self):
        state = ledger()
        state["orb_gemini_live_index_proof"]["at"] = (
            AT-timedelta(seconds=11)).isoformat()
        broker = LocalPaperBroker(state, settings())
        with self.source_patches():
            submitted = broker.submit(order(), AT)
            prior_cash = state["cash_inr"]
            result = broker.fill(
                submitted, AT, quote(), 10000,
                "2026-11-16T09:35:00+05:30")
        self.assertIsNone(result)
        self.assertEqual(state["cash_inr"], prior_cash)
        self.assertEqual(state["positions"], [])
        self.assertEqual(
            [e["kind"] for e in state["events"]], ["SUBMITTED"])
        self.assertEqual(submitted["status"], "PENDING")
        self.assertIn("INDEX", submitted["pending_reason"])

    def test_order_cannot_fill_after_original_five_minute_signal_expires(self):
        state = ledger()
        broker = LocalPaperBroker(state, settings())
        submitted = broker.submit(order(), AT)
        with self.source_patches():
            outcome = broker.fill(
                submitted, AT+timedelta(minutes=5), quote(), 10000,
                "2026-11-16T09:40:00+05:30")
        self.assertIsNone(outcome)
        self.assertEqual(submitted["status"], "CANCELLED")
        self.assertEqual(submitted["filled_quantity"], 0)
        self.assertEqual(state["cash_inr"], 100000.0)
        self.assertEqual(state["positions"], [])
        self.assertEqual([e["kind"] for e in state["events"]],
                         ["SUBMITTED", "CANCELLED"])
        self.assertEqual(state["events"][-1]["reason"],
                         "ORB_SIGNAL_EXPIRED_BEFORE_FILL")

    def test_naive_fill_clock_does_not_mutate_orb_order(self):
        state = ledger()
        broker = LocalPaperBroker(state, settings())
        submitted = broker.submit(order(), AT)
        with self.source_patches():
            with self.assertRaisesRegex(ValueError, "ORB_FILL_CLOCK_UNVERIFIED"):
                broker.fill(
                    submitted, AT.replace(tzinfo=None), quote(), 10000,
                    "2026-11-16T09:35:00+05:30")
        self.assertEqual(submitted["status"], "PENDING")
        self.assertEqual(submitted["filled_quantity"], 0)
        self.assertEqual(state["cash_inr"], 100000.0)
        self.assertEqual(state["positions"], [])
        self.assertEqual([event["kind"] for event in state["events"]],
                         ["SUBMITTED"])

    def test_unverified_fill_clock_is_rejected_before_any_timezone_conversion(self):
        from datetime import datetime
        class RefuseLocalTimezone(datetime):
            def astimezone(self, *args, **kwargs):
                raise AssertionError("An unverified clock must never use the host timezone")
        clocks = [None, "2026-11-16T09:36:00", RefuseLocalTimezone(2026, 11, 16, 9, 36)]
        for clock in clocks:
            with self.subTest(clock=repr(clock)):
                state = ledger()
                broker = LocalPaperBroker(state, settings())
                submitted = broker.submit(order(), AT)
                before = deepcopy(state)
                with self.assertRaisesRegex(ValueError, "ORB_FILL_CLOCK_UNVERIFIED"):
                    broker.fill(submitted, clock, quote(), 10000,
                                "2026-11-16T09:35:00+05:30")
                self.assertEqual(state, before)

    def test_replaced_nightly_watchlist_never_changes_existing_order(self):
        state = ledger()
        broker = LocalPaperBroker(state, settings())
        with self.source_patches(matching=False):
            submitted = broker.submit(order(), AT)
            snapshot = deepcopy(state)
            result = broker.fill(
                submitted, AT, quote(), 10000,
                "2026-11-16T09:35:00+05:30")
        self.assertIsNone(result)
        self.assertEqual(state["cash_inr"], snapshot["cash_inr"])
        self.assertEqual(state["positions"], [])
        self.assertEqual(submitted["status"], "PENDING")
        self.assertIn("WATCHLIST_VERSION", submitted["pending_reason"])


if __name__ == "__main__":
    import unittest
    unittest.main()
