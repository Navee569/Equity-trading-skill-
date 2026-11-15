"""Stage4 Gemini ORB: never skip time-exit SELL intent on feed outage.

The local SELL is recorded under the exact paper ledger; no quote/candle
means no fictional simulated fill. Restart replay must reuse the pending
intent and prevent duplicate SELLs while the exchange is closed.
"""
from datetime import datetime, time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from india_trader.auto_paper_broker import LocalPaperBroker
from india_trader.core import IST
from india_trader.intraday_orb_execution import exit_one
from india_trader.orb_gemini import PROFILE
from india_trader.strategy_contracts import stamp

NOW = datetime(2026, 11, 16, 15, 6, tzinfo=IST)


def position():
    record = {
        "ticker": "TEST1.NS",
        "signal_id": "2026-11-16|TEST1.NS|orb|09:30",
        "instrument_id": "NSE:TEST1-EQ",
        "quantity": 100,
        "sector": "TECHNOLOGY",
        "opened_at": "2026-11-16T09:36:00+05:30",
        "initial_fill_inr": 101.5,
        "initial_risk_inr": 1.0,
        "stop_inr": 100.5,
        "target_inr": 103.5,
        "trailing_stop_inr": 101.0,
        "high_water_inr": 102.0,
        "average_cost_inr": 101.5,
        "cost_basis_inr": 10150.0,
        "entry_fees_inr": 0.0,
        "exit_mode": "ORB_GEMINI_R_MILESTONES",
        "flat_by_ist": "15:05",
        "time_exit_calendar_aware": True,
        "strategy_version": PROFILE,
    }
    stamp(record, "intraday")
    return record


class BrokenQuoteManager:
    def fetch_quote(self, *args, **kwargs):
        raise ValueError("UPSTOX_BROKER_QUOTE_OUTAGE")

    def fetch_candles(self, *args, **kwargs):
        raise ValueError("UPSTOX_CANDLE_OUTAGE")


class ProtectorFake:
    def __init__(self, account, *, close=time(15, 15)):
        self.account = account
        self.manager = BrokenQuoteManager()
        self.state_path = Path("trader/state/paper-lifecycle.json")
        self.cfg = {
            "max_quote_age_seconds": 30,
            "cost_schedule": {},
        }
        self.close = close

    def _broker(self, doc):
        return LocalPaperBroker(
            doc, {"flat_by_ist": "15:10",
                  "max_volume_participation_pct": 10,
                  "slippage_bps_per_side": 0})

    def _session_bounds(self, now):
        return (time(9, 15), self.close)


class GeminiTimeExitOutage(TestCase):
    def make_state(self):
        return {
            "mode": "PAPER_ONLY", "orders_possible": False,
            "active_strategy_version": PROFILE,
            "positions": [position()], "orders": [],
            "events": [], "trades": [], "cash_inr": 89850.0,
            "initial_capital_inr": 100000.0, "realized_pnl_inr": 0.0,
            "last_marks": {}, "blocked_signal_ids": [],
        }

    def test_1505_sell_intent_is_persisted_without_fabricated_fill(self):
        state = self.make_state()
        lifecycle = ProtectorFake(state)
        saved = []
        report = {"fills": [], "exit_unfilled": [], "exit_data_unavailable": []}
        with patch(
                "india_trader.intraday_orb_execution._verified_snapshot",
                side_effect=ValueError("OFFICIAL_CANDLE_UNAVAILABLE")), patch(
                "india_trader.intraday_orb_execution._save",
                side_effect=lambda path, doc: saved.append(
                    [x.copy() for x in doc["orders"]])):
            exit_one(lifecycle, state, state["positions"][0],
                     NOW, report)
            self.assertEqual(len(state["orders"]), 1)
            self.assertEqual(state["orders"][0]["reason"],
                             "ORB_GEMINI_TIME_1505")
            self.assertEqual(state["orders"][0]["side"], "SELL")
            self.assertEqual(state["orders"][0]["strategy_version"], PROFILE)
            self.assertEqual(state["orders"][0]["status"], "PENDING")
            self.assertEqual(state["cash_inr"], 89850.0)
            self.assertEqual(state["positions"][0]["quantity"], 100)
            self.assertEqual(
                [event["kind"] for event in state["events"]],
                ["SUBMITTED"])
            self.assertTrue(saved)
            self.assertEqual(report["fills"], [])
            self.assertEqual(
                report["exit_unfilled"][0]["reason"],
                "PROTECTIVE_EXIT_PERSISTED_CANDLE_UNAVAILABLE")
            # Restart/next cycle must not submit a second SELL while this
            # one remains unfilled. The due obligation survives the outage.
            later = NOW.replace(minute=7)
            exit_one(lifecycle, state, state["positions"][0],
                     later, report)
            self.assertEqual(len(state["orders"]), 1)
            self.assertEqual(len(state["events"]), 1)

    def test_special_session_earlier_close_advances_time_exit(self):
        state = self.make_state()
        lifecycle = ProtectorFake(state, close=time(15, 0))
        report = {"fills": [], "exit_unfilled": [], "exit_data_unavailable": []}
        checked = NOW.replace(hour=14, minute=56)
        with patch(
                "india_trader.intraday_orb_execution._verified_snapshot",
                side_effect=ValueError("OFFICIAL_CANDLE_UNAVAILABLE")), patch(
                "india_trader.intraday_orb_execution._save"):
            exit_one(lifecycle, state, state["positions"][0],
                     checked, report)
        self.assertEqual(len(state["orders"]), 1)
        self.assertEqual(state["orders"][0]["reason"],
                         "ORB_GEMINI_TIME_VERIFIED_EARLY_CLOSE")

    def test_verified_late_special_does_not_create_1505_exit_before_start(self):
        state = self.make_state()
        lifecycle = ProtectorFake(state, close=time(19, 0))
        report = {"fills": [], "exit_unfilled": [], "exit_data_unavailable": []}
        observed = NOW.replace(hour=15, minute=6)
        session = {
            "date": observed.date().isoformat(), "kind": "SPECIAL",
            "start_at": observed.date().isoformat()+"T16:00:00+05:30",
            "end_at": observed.date().isoformat()+"T18:45:00+05:30",
        }
        with patch(
                "india_trader.intraday_orb_execution._observed_cash_window",
                return_value=session), patch(
                "india_trader.intraday_orb_execution._verified_snapshot",
                side_effect=ValueError("NO_QUOTE")), patch(
                "india_trader.intraday_orb_execution._save"):
            exit_one(lifecycle, state, state["positions"][0],
                     observed, report)
        self.assertEqual(state["orders"], [])
        self.assertEqual(state["positions"][0]["quantity"], 100)

    def test_late_special_end_requires_clock_specific_sell_even_on_outage(self):
        state = self.make_state()
        lifecycle = ProtectorFake(state, close=time(19, 0))
        report = {"fills": [], "exit_unfilled": [], "exit_data_unavailable": []}
        observed = NOW.replace(hour=18, minute=41)
        session = {
            "date": observed.date().isoformat(), "kind": "SPECIAL",
            "start_at": observed.date().isoformat()+"T16:00:00+05:30",
            "end_at": observed.date().isoformat()+"T18:45:00+05:30",
        }
        with patch(
                "india_trader.intraday_orb_execution._observed_cash_window",
                return_value=session), patch(
                "india_trader.intraday_orb_execution._verified_snapshot",
                side_effect=ValueError("NO_QUOTE")), patch(
                "india_trader.intraday_orb_execution._save"):
            exit_one(lifecycle, state, state["positions"][0],
                     observed, report)
        self.assertEqual(len(state["orders"]), 1)
        self.assertEqual(state["orders"][0]["reason"],
                         "ORB_GEMINI_TIME_VERIFIED_SPECIAL")
        self.assertEqual(state["orders"][0]["status"], "PENDING")
        self.assertEqual(state["positions"][0]["quantity"], 100)
        self.assertEqual(report["fills"], [])

    def test_after_special_close_reuses_original_exchange_open_proof(self):
        from india_trader.intraday_orb_execution import _flat
        lifecycle = ProtectorFake(self.make_state(), close=time(19, 0))
        observed = NOW.replace(hour=19, minute=0)
        window = {
            "date": observed.date().isoformat(), "kind": "SPECIAL",
            "start_at": observed.date().isoformat()+"T17:00:00+05:30",
            "end_at": observed.date().isoformat()+"T18:45:00+05:30",
            "source": "NSE_VERIFIED_SPECIAL_SESSION_CALENDAR",
        }
        record = {
            "date": observed.date().isoformat(), "version": 1,
            "paper_only": True, "orders_possible": False,
            "at": observed.isoformat(), "observed_session": window,
        }
        with patch("india_trader.intraday_orb_execution.current_window",
                   return_value=None), patch(
                "india_trader.market_session_runtime._read",
                return_value=record):
            self.assertEqual(_flat(observed, lifecycle), time(18, 40))

    def test_missing_special_time_proof_does_not_block_broker_stop_sell(self):
        state = self.make_state()
        lifecycle = ProtectorFake(state, close=time(19, 0))
        report = {"fills": [], "exit_unfilled": [], "exit_data_unavailable": []}
        broker_quote = {
            "ticker": "TEST1.NS", "provider": "UPSTOX",
            "entry_ready": True,
            "time": NOW.isoformat(), "price": 100.1,
            "bid": 100.0, "ask": 100.2,
        }
        with patch(
                "india_trader.intraday_orb_execution._observed_cash_window",
                return_value=None), patch(
                "india_trader.intraday_orb_execution._verified_snapshot",
                side_effect=ValueError("FIVE_MINUTE_DATA_MISSING")), patch(
                "india_trader.intraday_orb_execution._save"), patch.object(
                lifecycle.manager, "fetch_quote", return_value=broker_quote):
            exit_one(lifecycle, state, state["positions"][0],
                     NOW, report)
        self.assertEqual(len(state["orders"]), 1)
        self.assertEqual(state["orders"][0]["reason"],
                         "ORB_GEMINI_STOP_TRAIL")
        self.assertEqual(state["orders"][0]["status"], "PENDING")
        self.assertEqual(report["fills"], [])

    def test_unverified_late_special_never_defaults_to_1505(self):
        from india_trader.intraday_orb_execution import _flat
        state = self.make_state()
        lifecycle = ProtectorFake(state, close=time(19, 0))
        report = {"fills": [], "exit_unfilled": [], "exit_data_unavailable": []}
        with patch(
                "india_trader.intraday_orb_execution._observed_cash_window",
                return_value=None), patch(
                "india_trader.intraday_orb_execution._verified_snapshot",
                side_effect=ValueError("QUOTE_UNAVAILABLE")), patch(
                "india_trader.intraday_orb_execution._save"):
            self.assertIsNone(_flat(NOW, lifecycle))
            exit_one(lifecycle, state, state["positions"][0],
                     NOW, report)
        self.assertEqual(state["orders"], [])
        self.assertIn(
            "ORB_TIME_EXIT_SPECIAL_SESSION_NOT_INDEPENDENTLY_VERIFIED",
            [r["reason"] for r in report["exit_data_unavailable"]])


if __name__ == "__main__":
    import unittest
    unittest.main()
