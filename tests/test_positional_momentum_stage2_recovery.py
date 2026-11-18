"""Stage 2 deterministic risk, calendar and EOD idempotence regression fixtures.

These fixtures are intentionally independent of market connections. Full
integration, compiled Python and live market evidence remain Codex's QA gate.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import math
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.positional_momentum import PROFILE, rank
from india_trader.positional_momentum_entry import (
    MorningEntryError, terminal_exit, window_ok)
from india_trader.positional_momentum_eod import decisions, structural_reason
from india_trader.positional_momentum_scan import (
    recoverable_month_end, recoverable_completed_month_end, is_month_end, screen)
from india_trader.positional_momentum import MomentumError
DAY = date(2026, 11, 13)


def bars(rate=.001, wiggle=.015, n=270, base=500, volume=1_000_000):
    start = DAY - timedelta(days=n - 1)
    result = []
    for i in range(n):
        value = base * math.exp(rate * i) * (1 + wiggle * math.sin(i * .19))
        result.append({"date": (start + timedelta(days=i)).isoformat(),
                       "open": value, "high": value * 1.01,
                       "low": value * .99, "close": value, "volume": volume})
    return result


def fixture():
    members = [f"TEST{i}.NS" for i in range(1, 7)]
    history = {member: bars(.0006 + .00014 * i, .01 + .001 * i)
               for i, member in enumerate(members)}
    audit = {member: {
        "as_of": DAY.isoformat(), "adjusted_prices_verified": True,
        "surveillance_verified": True, "circuit_history_verified": True,
        "asm_stage": 0, "gsm_stage": 0, "t2t": False,
        "circuit_hits_126": 0, "circuit_hits_5": 0,
        "sector": "INDUSTRIAL" if i <= 2 else f"SEC{i}",
    } for i, member in enumerate(members)}
    return members, history, audit


class MonthlyHolidayReplayTests(TestCase):
    @staticmethod
    def weekday(day, **_kwargs):
        return (day.weekday() < 5, "WEEKEND" if day.weekday() >= 5 else "")

    @patch("india_trader.positional_momentum_scan.trading_day")
    def test_catchup_until_third_trading_session_only(self, calendar):
        calendar.side_effect = self.weekday
        # Oct 30, 2026 was the last weekday of October; Nov 1 Sunday.
        self.assertEqual(
            recoverable_month_end(
                datetime(2026, 11, 2, 18, 20, tzinfo=IST)),
            date(2026, 10, 30))
        self.assertEqual(
            recoverable_month_end(
                datetime(2026, 11, 4, 19, 0, tzinfo=IST)),
            date(2026, 10, 30))
        self.assertIsNone(
            recoverable_month_end(
                datetime(2026, 11, 5, 19, 0, tzinfo=IST)))
        self.assertIsNone(
            recoverable_month_end(
                datetime(2026, 11, 4, 16, 59, tzinfo=IST)))

    @patch("india_trader.positional_momentum_scan.trading_day")
    def test_universe_worker_completed_day_recovers_next_morning(self, calendar):
        calendar.side_effect = self.weekday
        self.assertEqual(recoverable_completed_month_end(
            date(2026, 10, 30),
            now=datetime(2026, 10, 31, 1, 0, tzinfo=IST)),
            date(2026, 10, 30))
        self.assertEqual(recoverable_completed_month_end(
            date(2026, 11, 2),
            now=datetime(2026, 11, 3, 1, 0, tzinfo=IST)),
            date(2026, 10, 30))
        self.assertIsNone(recoverable_completed_month_end(
            date(2026, 11, 5),
            now=datetime(2026, 11, 6, 1, 0, tzinfo=IST)))

    @patch("india_trader.positional_momentum_scan.is_month_end", return_value=True)
    @patch("india_trader.nifty500_universe.current_nifty500_master")
    @patch("india_trader.positional_momentum_scan.load_eligibility")
    @patch("india_trader.positional_momentum_scan.momentum_report")
    def test_research_after_midnight_is_a_completed_source_day(
            self, report, audit, current_master, month_end):
        ticker = "TEST1.NS"
        current_master.return_value = [ticker]
        source = date(2026, 10, 30)
        audit.return_value = {ticker: {
            "as_of": source.isoformat(), "adjusted_prices_verified": True}}
        report.return_value = {
            "as_of": source.isoformat(), "status": "SCANNED",
            "proposals": [], "orders_possible": False,
        }
        def historical(name, day):
            return {"provider": "UPSTOX",
                    "bars": [{"date": day.isoformat(), "close": 250.0}]}
        result = screen(
            [ticker], root=".",
            now=datetime(2026, 10, 31, 1, 0, tzinfo=IST),
            as_of=source, manager=object(), history_fetcher=historical,
            paper_snapshot={
                "active_strategy_version": PROFILE,
                "position_records": [], "cash": 100000.0,
            })
        self.assertEqual(result["status"], "SCANNED")
        report.assert_called_once()

    @patch("india_trader.positional_momentum_scan.trading_day")
    def test_future_exchange_calendar_uncertainty_never_implies_month_end(
            self, calendar):
        calendar.return_value = (
            False, "NSE holiday calendar not verified for 2027")
        with self.assertRaisesRegex(
                MomentumError, "MONTH_END_CALENDAR_UNVERIFIED"):
            is_month_end(
                date(2027, 1, 28), root=".",
                now=datetime(2027, 1, 28, 18, 10, tzinfo=IST))

    @patch("india_trader.positional_momentum_scan.trading_day")
    def test_catchup_skips_exchange_holidays(self, calendar):
        def holiday(day, **kwargs):
            return (day.weekday() < 5 and day != date(2026, 11, 3), "")
        calendar.side_effect = holiday
        # Nov 3 assumed a holiday in this deterministic replay fixture.
        self.assertEqual(recoverable_month_end(
            datetime(2026, 11, 5, 18, 30, tzinfo=IST)),
            date(2026, 10, 30))
        self.assertIsNone(recoverable_month_end(
            datetime(2026, 11, 6, 18, 30, tzinfo=IST)))

    def test_regular_session_buy_and_sell_window(self):
        normal = (time(9, 15), time(15, 15))  # NSE CAS-safe witness cutoff
        published = (time(9, 15), time(15, 30))
        early = datetime(2026, 11, 2, 9, 50, tzinfo=IST)
        in_window = early.replace(hour=10, minute=30)
        late = early.replace(hour=11, minute=5)
        for side in ("BUY", "SELL"):
            self.assertFalse(window_ok(early, normal, side))
            self.assertTrue(window_ok(in_window, normal, side))
            self.assertTrue(window_ok(in_window, published, side))
            self.assertFalse(window_ok(late, normal, side))
        special = (time(14, 20), time(15, 30))
        self.assertFalse(window_ok(in_window, special, "BUY"))
        self.assertTrue(window_ok(
            datetime(2026, 11, 2, 14, 30, tzinfo=IST), special, "SELL"))


class RetentionAndCapTests(TestCase):
    def test_asm_stage_one_can_be_held_but_not_bought(self):
        members, histories, evidence = fixture()
        evidence[members[0]]["asm_stage"] = 1
        ranked, excluded = rank(DAY, members, histories, evidence)
        self.assertNotIn(members[0], excluded)
        held = next(row for row in ranked if row["ticker"] == members[0])
        self.assertFalse(held["can_enter"])
        evidence[members[0]]["asm_stage"] = 2
        ranked, excluded = rank(DAY, members, histories, evidence)
        self.assertIn(members[0], excluded)

    def test_asm_one_stays_asm_two_gets_eod_exit(self):
        chart = bars()
        position = {
            "strategy_version": PROFILE,
            "initial_fill_inr": chart[-1]["close"] * .95,
            "opened_at": DAY.isoformat(),
        }
        self.assertIsNone(structural_reason(
            position, chart, DAY,
            surveillance={"asm_stage": 1, "gsm_stage": 0, "t2t": False}))
        self.assertEqual(structural_reason(
            position, chart, DAY,
            surveillance={"asm_stage": 2, "gsm_stage": 0, "t2t": False}),
            "EOD_SURVEILLANCE_EXIT")

    def test_daily_sector_40_percent_cap_uses_mark_value(self):
        members, histories, evidence = fixture()
        selected = members[:2]
        positions = [{
            "ticker": name, "quantity": 100,
            "strategy_version": PROFILE,
            "initial_fill_inr": histories[name][-1]["close"] * .9,
            "opened_at": DAY.isoformat(), "sector": "SAME_SECTOR"
        } for name in selected]
        plan = decisions(
            DAY, positions, {name: histories[name] for name in selected},
            bars(.001), set(selected), cash_inr=1000)
        self.assertEqual(plan["regime"]["state"], "RISK-ON")
        self.assertTrue(any(item["source_action"] == "EOD_SECTOR_TRIM"
                            for item in plan["exits"]))
        remainder = sum(
            histories[pos["ticker"]][-1]["close"] *
            (pos["quantity"] - next((
                item["quantity"] for item in plan["exits"]
                if item["ticker"] == pos["ticker"]), 0))
            for pos in positions)
        self.assertLessEqual(remainder,
                             plan["equity_inr"] * .40)

    def test_riskoff_reports_legacy_exposure_beyond_allowed_cap(self):
        members, histories, evidence = fixture()
        first, second = members[:2]
        chart = {first: histories[first], second: histories[second]}
        positions = [
            {"ticker": first, "quantity": 100,
             "strategy_version": "positional-clenow-legacy-v1",
             "sector": "LEGACY_SECTOR"},
            {"ticker": second, "quantity": 100,
             "strategy_version": PROFILE, "sector": "FRESH_SECTOR",
             "opened_at": DAY.isoformat(),
             "initial_fill_inr": histories[second][-1]["close"] * .9},
        ]
        plan = decisions(DAY, positions, chart, bars(-.002),
                         members, cash_inr=1000)
        self.assertEqual(plan["regime"]["state"], "RISK-OFF")
        self.assertTrue(
            plan["riskoff_cap_unachievable_with_legacy_exits_frozen"])
        self.assertGreater(
            plan["projected_post_sell_exposure_inr"],
            plan["risk_off_exposure_cap_inr"])
        self.assertFalse(plan["riskoff_target_clear_only_after_fills"])


class RiskIntentReplayTests(TestCase):
    @staticmethod
    def position():
        return {
            "ticker": "TEST1.NS", "signal_id": "entry-replay-1",
            "instrument_id": "NSE:TEST1-EQ", "quantity": 100,
            "strategy_version": PROFILE, "opened_at": "2026-11-01T10:02:00+05:30",
        }

    class FakeBroker:
        def __init__(self, ledger):
            self.ledger = ledger

        def pending(self, ticker=None, side=None):
            return [order for order in self.ledger["orders"]
                    if order["status"] in ("PENDING", "PARTIAL")
                    and (ticker is None or order["ticker"] == ticker)
                    and (side is None or order["side"] == side)]

        def submit(self, order, now):
            record = {**order, "status": "PENDING", "filled_quantity": 0}
            self.ledger["orders"].append(record)
            return record

        def cancel(self, order, now, reason):
            order["status"] = "CANCELLED"
            order["cancel_reason"] = reason

    def test_same_date_is_deduplicated_but_new_eod_can_trim_again(self):
        ledger = {"orders": []}
        broker = self.FakeBroker(ledger)
        pos = self.position()
        now = datetime(2026, 11, 13, 18, 30, tzinfo=IST)
        first = terminal_exit(ledger, pos, now, broker, "EOD_REGIME_TRIM",
                              quantity=30, evidence_date="2026-11-13")
        self.assertEqual(first["source_strategy"], "positional")
        self.assertEqual(first["strategy_version"], PROFILE)
        same = terminal_exit(ledger, pos, now, broker, "EOD_REGIME_TRIM",
                             quantity=30, evidence_date="2026-11-13")
        self.assertEqual(first["id"], same["id"])
        first["status"] = "FILLED"
        second = terminal_exit(
            ledger, pos, now + timedelta(days=3), broker, "EOD_REGIME_TRIM",
            quantity=20, evidence_date="2026-11-16")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(ledger["orders"]), 2)

    def test_terminal_sell_supersedes_pending_partial_risk_trim(self):
        ledger = {"orders": []}
        broker = self.FakeBroker(ledger)
        pos = self.position()
        initial = datetime(2026, 11, 13, 18, 30, tzinfo=IST)
        prior = terminal_exit(ledger, pos, initial, broker, "EOD_REGIME_TRIM",
                              quantity=30, evidence_date="2026-11-13")
        full = terminal_exit(
            ledger, pos, initial + timedelta(days=3), broker,
            "EOD_STRUCTURAL_STOP", quantity=100,
            evidence_date="2026-11-16")
        self.assertEqual(prior["status"], "CANCELLED")
        self.assertEqual(full["quantity"], 100)
        self.assertEqual(full["reason"], "EOD_STRUCTURAL_STOP")

    def test_new_eod_replaces_smaller_unfilled_risk_reduction(self):
        ledger = {"orders": []}
        broker = self.FakeBroker(ledger)
        pos = self.position()
        now = datetime(2026, 11, 13, 18, 30, tzinfo=IST)
        old = terminal_exit(ledger, pos, now, broker, "EOD_REGIME_TRIM",
                            quantity=10, evidence_date="2026-11-13")
        new = terminal_exit(
            ledger, pos, now + timedelta(days=3), broker, "EOD_REGIME_TRIM",
            quantity=50, evidence_date="2026-11-16")
        self.assertEqual(old["status"], "CANCELLED")
        self.assertEqual(new["quantity"], 50)
        self.assertNotEqual(old["id"], new["id"])


if __name__ == "__main__":
    import unittest
    unittest.main()
