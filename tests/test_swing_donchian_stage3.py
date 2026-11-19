"""Deterministic Stage 3 Donchian feature, protection and replay tests.

Fixture-only. Codex retains responsibility for running full compile,
unit/integration suites and live broker-evidence QA.
"""
from datetime import date, datetime, time, timedelta
from unittest import TestCase
from unittest.mock import patch
import math

from india_trader.core import IST
from india_trader.strategy_contracts import CANDIDATES
from india_trader.swing_donchian import (
    candidate, DonchianError, benchmark_regime, _atr14)
from india_trader.swing_donchian_eod import (
    evaluate, entry_drawdown_audit, apply_audit)
from india_trader.swing_donchian_entry import window_ok
from india_trader.overnight_trigger_journal import _event_for

DAY = date(2026, 11, 13)
PROFILE = CANDIDATES["swing"]


def bars(n=270, *, sudden_breakout=True, signal_volume=2_000_000,
         base=510, rate=.40):
    result = []
    first = DAY - timedelta(days=n - 1)
    for i in range(n):
        close = base + rate * i + 2 * math.sin(i * .15)
        if sudden_breakout and i == n - 1:
            close *= 1.035
        result.append({
            "date": (first + timedelta(days=i)).isoformat(),
            "open": close * .995,
            "high": close * 1.004, "low": close * .980,
            "close": close,
            "volume": signal_volume if i == n-1 else 700000,
        })
    return result


def flags(*, asm=0):
    return {"as_of": DAY.isoformat(), "adjusted_prices_verified": True,
            "surveillance_verified": True,
            "circuit_history_verified": True, "asm_stage": asm,
            "gsm_stage": 0, "t2t": False, "sector": "INDUSTRIALS",
            "circuit_hits_126": 0, "circuit_hits_120": 0,
            "circuit_hits_5": 0,
            "future_price_actions": [],
            "nse_future_event_clear": True}


class DonchianMathTests(TestCase):
    def test_prior_day_breakout_and_14_true_ranges(self):
        chart = bars()
        row = candidate("TEST1.NS", chart, DAY, flags())
        self.assertEqual(row["setup"], "DONCHIAN_BREAKOUT")
        self.assertIsNone(row["target"])
        self.assertGreater(row["signal_close"], row["prior_20d_high"])
        self.assertAlmostEqual(row["atr14"], _atr14(
            __import__("india_trader.positional_momentum",
                       fromlist=["_bars"])._bars(chart, DAY)))
        self.assertGreater(row["volume_multiple"], 1.3)

    def test_previous_session_breakout_blocks_new_signal(self):
        chart = bars()
        chart[-2]["close"] *= 1.04
        chart[-2]["high"] = max(chart[-2]["high"],
                                chart[-2]["close"] * 1.005)
        with self.assertRaises(DonchianError):
            candidate("TEST1.NS", chart, DAY, flags())

    def test_circuit_and_asm_fail_closed(self):
        with self.assertRaisesRegex(DonchianError, "SURVEILLANCE"):
            candidate("TEST1.NS", bars(), DAY, flags(asm=1))
        record = flags()
        record["circuit_hits_120"] = 6
        with self.assertRaisesRegex(DonchianError, "CIRCUIT"):
            candidate("TEST1.NS", bars(), DAY, record)

    def test_120_session_circuit_evidence_is_independent(self):
        chart = bars()
        approved = flags()
        approved["circuit_hits_120"] = 5
        candidate("TEST1.NS", chart, DAY, approved)
        blocked = dict(approved, circuit_hits_120=6)
        with self.assertRaisesRegex(
                DonchianError, "120_SESSION_CIRCUIT_EXCLUSION"):
            candidate("TEST1.NS", chart, DAY, blocked)
        unknown = dict(approved)
        del unknown["circuit_hits_120"]
        with self.assertRaisesRegex(
                DonchianError, "CIRCUIT_120_SESSION_PROOF_REQUIRED"):
            candidate("TEST1.NS", chart, DAY, unknown)

    def test_vix_gate_and_nifty_sma_crossover(self):
        chart = bars(sudden_breakout=False, base=20000, rate=3)
        vix = bars(sudden_breakout=False, base=20, rate=0)
        vix[-1]["close"] = 29
        vix[-1]["high"] = 30
        vix[-1]["low"] = 19
        vix[-1]["open"] = 20
        self.assertEqual(benchmark_regime(
            chart, vix, DAY)["entry_block"], "VIX_GT_28")
        vix[-1]["close"] = 20
        self.assertEqual(benchmark_regime(
            chart, vix, DAY)["state"], "RISK-ON")

    def test_zero_range_breakout_rejected(self):
        chart = bars()
        chart[-1]["open"] = chart[-1]["close"]
        chart[-1]["high"] = chart[-1]["close"]
        chart[-1]["low"] = chart[-1]["close"]
        with self.assertRaisesRegex(DonchianError, "UPPER_30"):
            candidate("TEST1.NS", chart, DAY, flags())


class DailySwingExitTests(TestCase):
    def make_position(self, chart, *, opened_sessions_ago=4):
        fill = chart[-1]["close"] * .96
        return {
            "ticker": "TEST1.NS", "strategy_version": PROFILE,
            "opened_at": datetime.combine(
                DAY - timedelta(days=opened_sessions_ago),
                time(9, 21), IST).isoformat(),
            "initial_fill_inr": fill, "initial_atr14": 5,
            "initial_stop_inr": fill - 10,
            "trailing_stop_inr": fill - 10,
            "catastrophe_stop_inr": fill - 25,
            "quantity": 5, "sector": "INDUSTRIALS",
        }

    def test_intraday_dip_alone_never_triggers_eod_exit(self):
        chart = bars(sudden_breakout=False)
        position = self.make_position(chart)
        chart[-1]["low"] = position["initial_stop_inr"] * .6
        # Intraday low is NOT a Donchian ordinary stop; only close, trailing
        # level, completed prior-10-day low and elapsed holding sessions.
        decision = evaluate(position, chart, DAY)
        self.assertNotEqual(decision["reason"], "EOD_INTRADAY_STOP_BREACH")
        self.assertIn("trailing_stop", decision)

    def test_10_day_low_and_atr_stop(self):
        chart = bars(sudden_breakout=False)
        pos = self.make_position(chart)
        pos["trailing_stop_inr"] = chart[-1]["close"] * 1.1
        self.assertEqual(evaluate(pos, chart, DAY)["reason"],
                         "EOD_SWING_ATR_TRAIL_EXIT")

    def test_time_exit_after_15_completed_sessions(self):
        chart = bars(sudden_breakout=False)
        pos = self.make_position(chart, opened_sessions_ago=14)
        pos["initial_fill_inr"] = chart[-1]["close"] * .997
        pos["initial_stop_inr"] = pos["initial_fill_inr"] - 10
        pos["trailing_stop_inr"] = pos["initial_stop_inr"]
        result = evaluate(pos, chart, DAY)
        self.assertGreaterEqual(result["holding_sessions"], 15)
        self.assertIn(result["reason"], (
            "EOD_SWING_TIME_15_EXIT", "EOD_SWING_ATR_TRAIL_EXIT"))

    def test_drawdown_latches_twelve_percent_until_operator_review(self):
        portfolio = {
            "active_strategy_version": PROFILE, "cash_inr": 85000,
            "positions": [], "swing_equity_hwm_inr": 100000,
            "swing_drawdown_paused": False,
        }
        audit = entry_drawdown_audit(portfolio, {}, DAY)
        self.assertTrue(audit["paused"])
        apply_audit(portfolio, audit)
        self.assertTrue(portfolio["swing_drawdown_paused"])
        portfolio["cash_inr"] = 105000
        audit = entry_drawdown_audit(portfolio, {}, DAY)
        self.assertTrue(audit["paused"])

    def test_old_profile_does_not_use_new_daily_stop(self):
        chart = bars()
        old = self.make_position(chart)
        old["strategy_version"] = "swing-momentum-legacy-v1"
        self.assertIsNone(evaluate(old, chart, DAY))


class EmergencySeparationTests(TestCase):
    def test_tick_generates_only_catastrophe_event(self):
        chart = bars()
        position = DailySwingExitTests().make_position(chart)
        position.update({
            "signal_id": "SWING_TEST_1",
            "high_water_inr": float(chart[-1]["close"]),
            "stop_inr": position["initial_stop_inr"],
            "target_inr": None,
        })
        at = datetime(2026, 11, 13, 10, 30, tzinfo=IST)
        quote = {
            "ticker": position["ticker"], "provider": "UPSTOX",
            "time": at.isoformat(), "bid": position["initial_stop_inr"] - 1,
        }
        self.assertIsNone(_event_for(
            position, "swing", quote, at, chart[-1]["close"]))
        quote["bid"] = position["catastrophe_stop_inr"] - 1
        hit = _event_for(position, "swing", quote, at, chart[-1]["close"])
        self.assertEqual(hit["reason"], "SWING_CATASTROPHE")
        self.assertEqual(hit["trigger_level"],
                         position["catastrophe_stop_inr"])

    def test_regular_and_special_0920_entry_gate(self):
        normal = (time(9, 15), time(15, 15))
        self.assertFalse(window_ok(
            datetime(2026, 11, 13, 9, 19, tzinfo=IST), normal))
        self.assertTrue(window_ok(
            datetime(2026, 11, 13, 9, 20, tzinfo=IST), normal))
        self.assertFalse(window_ok(
            datetime(2026, 11, 13, 9, 25, tzinfo=IST), normal))
        self.assertFalse(window_ok(
            datetime(2026, 11, 13, 14, 30, tzinfo=IST),
            (time(14, 20), time(15, 15))))


if __name__ == "__main__":
    import unittest
    unittest.main()


class DonchianUnknownRiskAdmissionTests(TestCase):
    def state_and_plan(self):
        from copy import deepcopy
        from india_trader.overnight_paper import DELIVERY_SCHEDULE, RISK_POLICY
        state = {
            "mode": "PAPER_ONLY", "orders_possible": False, "events": [],
            "active_strategy_version": PROFILE, "overnight_strategy": "swing",
            "swing_drawdown_last_as_of": "2026-11-17", "positions": [],
            "orders": [], "cash_inr": 100000,
            "overnight_cost_schedule": deepcopy(DELIVERY_SCHEDULE),
            "overnight_risk_policy": deepcopy(RISK_POLICY), "last_marks": {},
        }
        plan = {"ticker": "NEW.NS", "strategy_version": PROFILE,
                "sector": "NEW", "source_date": "2026-11-17",
                "reference_close": 1000, "atr14": 5}
        quote = {"bid": 999, "ask": 1000, "price": 1000,
                 "time": "2026-11-18T09:22:00+05:30"}
        return state, plan, quote

    def test_missing_or_nonpositive_held_risk_cannot_authorize_new_buy(self):
        from india_trader.swing_donchian_entry import sizing, DonchianEntryError
        from india_trader.auto_paper_broker import LocalPaperBroker
        for risk in (None, 0, -10):
            with self.subTest(risk=risk):
                state, plan, quote = self.state_and_plan()
                held = {"ticker": "OLD.NS", "quantity": 10,
                        "strategy_version": PROFILE, "sector": "OTHER",
                        "average_cost_inr": 1000, "stop_inr": 950}
                if risk is not None:
                    held["initial_risk_inr"] = risk
                state["positions"] = [held]
                state["last_marks"]["OLD.NS"] = {
                    "as_of": "2026-11-17", "mark_kind": "COMPLETED_EOD_BROKER_DAILY",
                    "price_inr": 1000}
                with self.assertRaisesRegex(DonchianEntryError, "HELD_DONCHIAN_INITIAL_RISK_UNVERIFIED"):
                    sizing(state, LocalPaperBroker(state, {}), plan, quote)
                self.assertEqual(state["orders"], [])
                self.assertEqual(state["cash_inr"], 100000)

    def test_missing_pending_risk_cannot_be_counted_as_zero(self):
        from india_trader.swing_donchian_entry import sizing, DonchianEntryError
        from india_trader.auto_paper_broker import LocalPaperBroker
        state, plan, quote = self.state_and_plan()
        state["orders"] = [{"id": "other", "ticker": "OTHER.NS", "side": "BUY",
                            "status": "PENDING", "quantity": 1, "filled_quantity": 0,
                            "sector": "OTHER", "max_fill_price_inr": 1000,
                            "reserved_inr": 1000}]
        with self.assertRaisesRegex(DonchianEntryError, "PENDING_DONCHIAN_INITIAL_RISK_UNVERIFIED"):
            sizing(state, LocalPaperBroker(state, {}), plan, quote)
