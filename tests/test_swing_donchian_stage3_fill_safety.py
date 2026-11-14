"""Stage 3 Donchian: no paper BUY partial fill without current risk proof.

Deterministic fixture tests; Codex runs the full regression and live evidence
validation separately. No network, broker account or live trade is used.
"""
from datetime import datetime, time, timedelta
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.swing_donchian_entry import DonchianEntryError, fill_room
from india_trader.strategy_contracts import CANDIDATES

AT = datetime(2026, 11, 16, 9, 22, tzinfo=IST)
PROFILE = CANDIDATES["swing"]


def entry(ticker="NEW.NS", sector="FINANCIAL", shares=50, *, suffix="one"):
    return {
        "id": "SWINGE|batch|" + suffix, "ticker": ticker,
        "side": "BUY", "status": "PENDING", "quantity": shares,
        "filled_quantity": 0, "source_strategy": "swing",
        "strategy_version": PROFILE, "sector": sector,
        "source_date": "2026-11-13",
        "execution_model": "NEXT_SESSION_INTRADAY_PAPER",
        "signal_id": "SWINGE|batch|" + suffix,
        "initial_atr14": 5.0, "initial_risk_per_share_inr": 10.0,
        "max_fill_price_inr": 1010.0, "reserved_inr": 51000.0,
    }


def holding(ticker, sector="OTHER", shares=1, price=1000):
    return {
        "ticker": ticker, "quantity": shares, "sector": sector,
        "strategy_version": PROFILE, "signal_id": ticker + "-old",
        "opened_at": AT.isoformat(),
        "average_cost_inr": price, "stop_inr": price - 50,
        "trailing_stop_inr": price - 50,
    }


def ledger(*, cash=100000, holdings=(), entries=(), marked=AT):
    data = [dict(pos) for pos in holdings]
    return {
        "mode": "PAPER_ONLY", "orders_possible": False,
        "account_kind": "OVERNIGHT_PAPER", "overnight_strategy": "swing",
        "active_strategy_version": PROFILE, "swing_drawdown_paused": False,
        "swing_drawdown_last_as_of": "2026-11-13",
        "positions": data, "orders": [dict(item) for item in entries],
        "cash_inr": float(cash),
        "swing_event_proof": {"as_of": "2026-11-13"},
        "last_marks": {pos["ticker"]: {
            "mark_kind": "LIVE_INTRADAY_BROKER", "provider": "UPSTOX",
            "price_inr": 1000, "at": marked.isoformat(),
        } for pos in data},
    }


def quote(ticker="NEW.NS"):
    return {
        "ticker": ticker, "provider": "UPSTOX", "time": AT.isoformat(),
        "price": 1000.0, "bid": 999.0, "ask": 1000.0,
    }


class DonchianPartialFillSafety(TestCase):
    def setUp(self):
        windows = patch("india_trader.market_scanner.session",
                        return_value=(time(9, 15), time(15, 15)))
        self.addCleanup(windows.stop)
        windows.start()
        witness = patch("india_trader.market_session_runtime.current_window",
                        return_value={"kind": "NORMAL"})
        self.addCleanup(witness.stop)
        witness.start()
        proof = patch("india_trader.swing_nse_events.check",
                      return_value=(True, []))
        self.addCleanup(proof.stop)
        proof.start()

    def checked(self, state, order, *, now=AT, price=1000, requested=50, fee=0):
        return fill_room(state, LocalPaperBroker(state, {}), order, now,
                         quote(order["ticker"]), price, requested,
                         fee_budget=fee)

    def test_five_slot_limit_counts_held_and_pending(self):
        item = entry()
        held = [holding("A" + str(x) + ".NS", "SEC" + str(x))
                for x in range(5)]
        state = ledger(holdings=held, entries=[item])
        self.assertEqual(self.checked(state, state["orders"][0]),
                         (0, "SWING_FILL_FIVE_SLOTS_EXCEEDED"))

    def test_sector_names_include_existing_and_pending_orders(self):
        item = entry()
        older = [holding("ONE.NS", "FINANCIAL")]
        pending = entry("OTHER.NS", "FINANCIAL", 1, suffix="other")
        state = ledger(holdings=older, entries=[item, pending])
        self.assertEqual(self.checked(state, state["orders"][0]),
                         (0, "SWING_FILL_TWO_SECTOR_NAMES_EXCEEDED"))

    def test_position_value_20_percent_limit(self):
        item = entry()
        state = ledger(entries=[item])
        self.assertEqual(self.checked(state, state["orders"][0]),
                         (20, "READY"))

    def test_modelled_fees_reduce_allowable_equity(self):
        item = entry(shares=1)
        state = ledger(cash=10000, entries=[item])
        self.assertEqual(
            self.checked(state, state["orders"][0], price=2000, requested=1),
            (1, "READY"))
        qty, reason = self.checked(
            state, state["orders"][0], price=2000, requested=1, fee=100)
        self.assertEqual((qty, reason),
                         (0, "SWING_FILL_EXPOSURE_OR_STOP_RISK_CAP"))

    def test_initial_partial_fill_never_entitles_future_shares(self):
        item = entry()
        state = ledger(entries=[item])
        self.assertEqual(self.checked(state, state["orders"][0])[0], 20)
        state["cash_inr"] = 90000.0
        state["orders"][0]["filled_quantity"] = 10
        state["orders"][0]["status"] = "PARTIAL"
        current = holding("NEW.NS", "FINANCIAL", shares=10)
        current["signal_id"] = item["signal_id"]
        state["positions"].append(current)
        state["last_marks"]["NEW.NS"] = {
            "mark_kind": "LIVE_INTRADAY_BROKER", "provider": "UPSTOX",
            "price_inr": 1000, "at": AT.isoformat(),
        }
        self.assertEqual(
            self.checked(state, state["orders"][0], requested=40),
            (10, "READY"))

    def test_stale_portfolio_mark_blocks_buy(self):
        item = entry()
        state = ledger(
            holdings=[holding("OLDER.NS")], entries=[item],
            marked=AT - timedelta(minutes=4))
        with self.assertRaisesRegex(DonchianEntryError, "SWING_MARK_STALE"):
            self.checked(state, state["orders"][0])

    def test_special_session_with_normal_clock_is_still_blocked(self):
        item = entry()
        state = ledger(entries=[item])
        with patch("india_trader.market_session_runtime.current_window",
                   return_value={"kind": "SPECIAL"}):
            with self.assertRaisesRegex(
                    DonchianEntryError,
                    "SWING_FILL_REQUIRES_FRESH_NORMAL_PROOF"):
                self.checked(state, state["orders"][0])

    def test_older_swing_holdings_need_verified_preopen_action_audit(self):
        item = entry()
        old = holding("OLDER.NS")
        old["opened_at"] = "2026-11-13T09:22:00+05:30"
        state = ledger(holdings=[old], entries=[item])
        with self.assertRaisesRegex(
                DonchianEntryError,
                "SWING_FILL_PREOPEN_CORPORATE_AUDIT_REQUIRED"):
            self.checked(state, state["orders"][0])
        state["swing_corporate_preopen"] = {
            "date": AT.date().isoformat(),
            "status": "VERIFIED", "paper_only": True,
        }
        qty, reason = self.checked(state, state["orders"][0])
        self.assertGreaterEqual(qty, 0)
        self.assertIn(reason, ("READY", "SWING_FILL_EXPOSURE_OR_STOP_RISK_CAP"))

    def test_drawdown_daily_audit_must_match_source_day(self):
        item = entry()
        state = ledger(entries=[item])
        state["swing_drawdown_last_as_of"] = "2026-11-12"
        with self.assertRaisesRegex(
                DonchianEntryError,
                "SWING_FILL_LATEST_EOD_DRAWDOWN_AUDIT_REQUIRED"):
            self.checked(state, state["orders"][0])

    def test_event_proof_must_match_original_research_date(self):
        item = entry()
        state = ledger(entries=[item])
        state["swing_event_proof"]["as_of"] = "2026-11-12"
        with self.assertRaisesRegex(
                DonchianEntryError,
                "SWING_FILL_EVENT_SOURCE_DATE_MISMATCH"):
            self.checked(state, state["orders"][0])

    def test_missing_event_proof_blocks_every_partial_buy(self):
        item = entry()
        state = ledger(entries=[item])
        with patch("india_trader.swing_nse_events.check",
                   side_effect=ValueError("NO_NSE_SOURCE")):
            with self.assertRaisesRegex(
                    DonchianEntryError,
                    "SWING_FILL_FRESH_EVENT_PROOF_REQUIRED"):
                self.checked(state, state["orders"][0])
        self.assertEqual(state["cash_inr"], 100000.0)

    def test_known_earnings_in_next_two_sessions_blocks_fill(self):
        item = entry()
        state = ledger(entries=[item])
        with patch("india_trader.swing_nse_events.check",
                   return_value=(False, [{"kind": "EARNINGS"}])):
            with self.assertRaisesRegex(
                    DonchianEntryError,
                    "SWING_FILL_EARNINGS_OR_EX_ACTION_BLACKOUT"):
                self.checked(state, state["orders"][0])

    def test_execution_cannot_continue_at_0925(self):
        item = entry()
        state = ledger(entries=[item])
        with self.assertRaisesRegex(
                DonchianEntryError, "SWING_FILL_OUTSIDE_09_20_09_25"):
            self.checked(state, state["orders"][0],
                         now=AT.replace(minute=25))
