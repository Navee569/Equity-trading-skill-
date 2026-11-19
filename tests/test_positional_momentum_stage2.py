"""Regression fixtures for Stage 2; full suite delegated to Codex."""
from datetime import date, datetime, timedelta
import math
import unittest
import io
import json
from contextlib import redirect_stdout
from tempfile import TemporaryDirectory
from unittest.mock import patch

from india_trader.core import IST
from india_trader.positional_momentum import (
    PROFILE, MomentumError, allocate, index_regime, rank, stock_metrics)
from india_trader.positional_momentum_eod import structural_reason, decisions
from india_trader.positional_momentum_stage import admit, MonthlyStageError
from india_trader.strategy_contracts import contract


DAY = date(2026, 11, 13)


def bars(rate=0.001, wiggle=0.015, n=270, base=500, volume=1_000_000):
    start = DAY - timedelta(days=n-1)
    rows = []
    for i in range(n):
        close = base * math.exp(rate*i) * (1 + wiggle * math.sin(i*.19))
        rows.append({"date": (start + timedelta(days=i)).isoformat(),
                     "open": close, "high": close * 1.01,
                     "low": close * .99, "close": close, "volume": volume})
    return rows


def fixture():
    names = [f"TEST{i}.NS" for i in range(1, 7)]
    data = {name: bars(.0006 + .00014*i, .01 + .001*i)
            for i, name in enumerate(names)}
    flags = {name: {"as_of": DAY.isoformat(),
                    "adjusted_prices_verified": True,
                    "surveillance_verified": True,
                    "circuit_history_verified": True,
                    "asm_stage": 0, "gsm_stage": 0, "t2t": False,
                    "circuit_hits_126": 0, "circuit_hits_5": 0,
                    "sector": "INDUSTRIAL" if i <= 2 else f"SECTOR{i}"}
             for i, name in enumerate(names)}
    return names, data, flags


class MomentumMathTest(unittest.TestCase):
    def test_skip_month_formula_and_volatility(self):
        rows = bars()
        result = stock_metrics(rows, DAY)
        self.assertAlmostEqual(result["r12"],
                               rows[-22]["close"] / rows[-253]["close"] - 1)
        self.assertAlmostEqual(result["r6"],
                               rows[-22]["close"] / rows[-127]["close"] - 1)
        self.assertGreater(result["vol252"], 0)

    def test_positive_and_riskoff_index(self):
        rise = bars(.001, .004)
        fall = bars(-.001, .004)
        self.assertEqual(index_regime(rise, DAY)["state"], "RISK-ON")
        self.assertEqual(index_regime(fall, DAY)["state"], "RISK-OFF")

    def test_missing_surveillance_cannot_enter(self):
        names, data, flags = fixture()
        del flags[names[0]]["surveillance_verified"]
        ranked, excluded = rank(DAY, names, data, flags)
        self.assertIn(names[0], excluded)
        self.assertNotIn(names[0], [r["ticker"] for r in ranked])

    def test_no_cross_section_without_dispersion(self):
        names, data, flags = fixture()
        for symbol in names:
            data[symbol] = bars()
        with self.assertRaises(MomentumError):
            rank(DAY, names, data, flags)

    def test_invalid_reserved_cash_blocks_research_before_new_buy(self):
        names, data, flags = fixture()
        for reserved in (-1, 100001):
            with self.subTest(reserved=reserved):
                with self.assertRaisesRegex(MomentumError, "CASH_RESERVATIONS_UNRECONCILED"):
                    allocate(DAY, names, data, bars(.001), flags, [], 100000,
                             reserved_cash=reserved)

    def test_nonpositive_legacy_mark_cannot_create_false_exposure_room(self):
        names, data, flags = fixture()
        for mark in (0, -100):
            with self.subTest(mark=mark):
                held = [{"ticker": "LEGACY.NS", "quantity": 10,
                         "sector": "LEGACY", "verified_close": mark}]
                with self.assertRaisesRegex(MomentumError, "INVALID_PORTFOLIO_MARK"):
                    allocate(DAY, names, data, bars(.001), flags, held, 100000)

    def test_target_free_sector_limit_and_new_buy(self):
        names, data, flags = fixture()
        plan = allocate(DAY, names, data, bars(.001), flags, [], 100000)
        self.assertEqual(plan["regime"]["state"], "RISK-ON")
        self.assertLessEqual(len([x for x in plan["proposals"]
                                  if x["change_shares"] > 0]), 5)
        sectors = [flags[x["ticker"]]["sector"] for x in plan["proposals"]
                   if x["change_shares"] > 0]
        self.assertLessEqual(sectors.count("INDUSTRIAL"), 2)
        self.assertTrue(all(x["target"] is None for x in plan["proposals"]))

    def test_legacy_holding_not_sold_by_new_profile(self):
        names, data, flags = fixture()
        old = {"ticker": names[0], "quantity": 2, "sector": "INDUSTRIAL",
               "strategy_version": "positional-clenow-legacy-v1",
               "verified_close": data[names[0]][-1]["close"]}
        plan = allocate(DAY, names, data, bars(.001), flags, [old], 100000)
        self.assertNotIn(names[0], [x["ticker"] for x in plan["proposals"]])

    def test_riskoff_cannot_increase_already_owned_shares(self):
        names, data, flags = fixture()
        holding = {"ticker": names[0], "quantity": 1,
                   "strategy_version": PROFILE, "sector": "INDUSTRIAL",
                   "verified_close": data[names[0]][-1]["close"]}
        plan = allocate(DAY, names, data, bars(-.002), flags, [holding],
                        100000)
        self.assertEqual(plan["regime"]["state"], "RISK-OFF")
        self.assertFalse(any(row["change_shares"] > 0
                             for row in plan["proposals"]))

    def test_month_end_trend_failure_cannot_be_retained(self):
        names, data, flags = fixture()
        ticker = names[0]
        latest = data[ticker][-1]
        # Preserve valid OHLC while making the closing trend fail.
        latest["close"] = latest["close"] * .7
        latest["low"] = min(latest["low"], latest["close"] * .99)
        latest["high"] = max(latest["high"], latest["open"])
        holding = {"ticker": ticker, "quantity": 5,
                   "strategy_version": PROFILE, "sector": "INDUSTRIAL",
                   "verified_close": latest["close"]}
        plan = allocate(DAY, names, data, bars(.001), flags, [holding],
                        100000)
        self.assertLess(stock_metrics(data[ticker], DAY)["close"],
                        stock_metrics(data[ticker], DAY)["sma150"])
        self.assertTrue(any(row["ticker"] == ticker and
                            row["change_shares"] == -5
                            for row in plan["proposals"]))


    def test_riskoff_never_opens_new_position(self):
        names, data, flags = fixture()
        plan = allocate(DAY, names, data, bars(-.002), flags, [], 100000)
        self.assertEqual(plan["regime"]["state"], "RISK-OFF")
        self.assertFalse(any(r["change_shares"] > 0 for r in plan["proposals"]))


class MomentumEODTest(unittest.TestCase):
    def test_intraday_low_does_not_trigger_eod_stop(self):
        rows = bars()
        rows[-1]["low"] = rows[-1]["close"] * .60
        position = {"strategy_version": PROFILE,
                    "opened_at": (DAY - timedelta(days=2)).isoformat(),
                    "initial_fill_inr": rows[-1]["close"] * 1.02}
        self.assertIsNone(structural_reason(position, rows, DAY))

    def test_twenty_percent_completed_close_triggers(self):
        rows = bars()
        position = {"strategy_version": PROFILE,
                    "initial_fill_inr": rows[-1]["close"] * 1.30}
        self.assertEqual(structural_reason(position, rows, DAY),
                         "EOD_STRUCTURAL_STOP")

    def test_index_membership_loss_stages_exit(self):
        pos = {"strategy_version": PROFILE, "initial_fill_inr": 100}
        self.assertEqual(structural_reason(pos, bars(), DAY, member=False),
                         "EOD_MEMBERSHIP_EXIT")

    def test_riskoff_cap_by_actual_value(self):
        names, data, _ = fixture()
        close = data[names[0]][-1]["close"]
        pos = {"ticker": names[0], "quantity": 100, "strategy_version": PROFILE,
               "initial_fill_inr": close, "opened_at": DAY.isoformat(),
               "stop_inr": close * .8, "sector": "INDUSTRIAL"}
        out = decisions(DAY, [pos], {names[0]: data[names[0]]},
                        bars(-.002), names, cash_inr=10000)
        self.assertEqual(out["regime"]["state"], "RISK-OFF")
        self.assertTrue(any(x["source_action"] == "EOD_REGIME_TRIM"
                            for x in out["exits"]))


class MonthlyStageTests(unittest.TestCase):
    def test_new_profile_is_not_clenow(self):
        self.assertEqual(contract("positional", PROFILE)["strategy_id"],
                         "POS_MOMENTUM")

    def test_incomplete_member_coverage_blocks_order_stage(self):
        state = {"active_strategy_version": PROFILE, "positions": []}
        row = {"strategy": "POS_MOMENTUM", "strategy_version": PROFILE,
               "upstream_revision": "LOCAL_GEMINI_20261114_STAGE2",
               "mode": "PAPER_RESEARCH_ONLY", "orders_possible": False,
               "entry_ready": False, "backtest_ready": False,
               "status": "SCANNED", "as_of": DAY.isoformat(),
               "generated_at": datetime(2026, 11, 13, 18, 30, tzinfo=IST).isoformat(),
               "regime": {"state": "RISK-ON"},
               "universe_coverage": {"total": 500, "valid": 450,
                                     "complete": False},
               "proposals": [], "ranked": [], "source_quality": {}}
        with self.assertRaises(MonthlyStageError):
            admit(row, state, datetime(2026, 11, 13, 19, tzinfo=IST), root=".")


class Stage2SafetyRegression(unittest.TestCase):
    def test_status_reports_missing_account_without_creating_one(self):
        from india_trader.positional_momentum_control import main
        from india_trader.overnight_paper import OvernightError
        output = io.StringIO()
        with TemporaryDirectory() as root, patch(
                "india_trader.positional_momentum_control.overview",
                side_effect=OvernightError("OVERNIGHT_PORTFOLIO_NOT_INITIALIZED")), \
                redirect_stdout(output):
            self.assertEqual(main(["--root", root, "--status"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "NOT_INITIALIZED")
        self.assertFalse(result["orders_possible"])
        self.assertTrue(result["paper_only"])

    def test_structural_eod_exit_never_needs_index_benchmark(self):
        from unittest.mock import patch
        from india_trader.positional_momentum_eod import (
            independently_verified_structural_exits)

        names, history, _ = fixture()
        ticker = names[0]
        close = history[ticker][-1]["close"]

        class StockOnlyFeed:
            def fetch_daily_history(self, instrument, as_of):
                if instrument == "^NIFTY500":
                    raise RuntimeError("INDEX_PROVIDER_OUTAGE")
                if instrument != ticker:
                    raise KeyError(instrument)
                return {"provider": "UPSTOX", "bars": history[instrument]}

        state = {"positions": [{
            "ticker": ticker, "quantity": 3,
            "strategy_version": PROFILE,
            "initial_fill_inr": close * 1.30,
            "average_cost_inr": close * 1.30,
            "opened_at": (DAY - timedelta(days=50)).isoformat(),
            "signal_id": "candidate-1",
        }]}
        with patch("india_trader.nifty500_universe.current_nifty500_master",
                   return_value={ticker: "SAMPLE"}), patch(
            "india_trader.positional_eligibility.load",
            return_value={ticker: {"as_of": DAY.isoformat(),
                                  "asm_stage": 0, "gsm_stage": 0,
                                  "t2t": False}}):
            result = independently_verified_structural_exits(
                ".", state, StockOnlyFeed(), DAY,
                datetime(2026, 11, 13, 18, 30, tzinfo=IST))
        self.assertEqual(result["missing_daily_tickers"], [])
        self.assertEqual(len(result["exits"]), 1)
        self.assertEqual(result["exits"][0]["source_action"],
                         "EOD_STRUCTURAL_STOP")

    def test_pending_new_buy_consumes_portfolio_slot(self):
        from copy import deepcopy
        from india_trader.positional_momentum_entry import (
            sizing as paper_sizing, MorningEntryError)
        from india_trader.overnight_paper import RISK_POLICY, DELIVERY_SCHEDULE

        held = []
        marks = {}
        for index in range(4):
            name = f"OWNED{index}.NS"
            held.append({"ticker": name, "quantity": 1,
                         "average_cost_inr": 2500,
                         "sector": f"SEC{index}"})
            marks[name] = {"price_inr": 2500, "provider": "UPSTOX",
                           "mark_kind": "COMPLETED_EOD_BROKER_DAILY",
                           "as_of": DAY.isoformat()}
        state = {
            "active_strategy_version": PROFILE,
            "overnight_risk_policy": deepcopy(RISK_POLICY),
            "overnight_cost_schedule": deepcopy(DELIVERY_SCHEDULE),
            "positions": held, "last_marks": marks, "cash_inr": 90000,
        }

        class PendingOrderBroker:
            def pending(self, side=None):
                return [{"ticker": "OTHER.NS", "side": "BUY",
                         "quantity": 1, "filled_quantity": 0,
                         "status": "PENDING", "sector": "ANOTHER",
                         "max_fill_price_inr": 500.0}]
            def available_cash(self):
                return 90000

        plan = {"ticker": "NEW.NS", "quantity": 1,
                "strategy_version": PROFILE, "sector": "UNIQUE",
                "reference_close": 500, "source_date": DAY.isoformat()}
        quote = {"price": 500, "bid": 499.9, "ask": 500,
                 "time": DAY.isoformat() + "T10:02:00+05:30"}
        with self.assertRaisesRegex(MorningEntryError,
                                    "MAX_MOMENTUM_SLOTS_INCLUDING_PENDING"):
            paper_sizing(state, PendingOrderBroker(), plan, quote)




class FullOfficialNifty500MembershipStageTests(unittest.TestCase):
    """Point6: declared member counts alone must never authorize new paper BUYs."""

    @staticmethod
    def report(total=500, digest="a"*64):
        return {
            "strategy":"POS_MOMENTUM",
            "strategy_version":PROFILE,
            "upstream_revision":"LOCAL_GEMINI_20261114_STAGE2",
            "mode":"PAPER_RESEARCH_ONLY",
            "orders_possible":False,
            "entry_ready":False,
            "backtest_ready":False,
            "status":"SCANNED",
            "as_of":DAY.isoformat(),
            "generated_at":"2026-11-13T18:30:00+05:30",
            "regime":{"state":"RISK-ON"},
            "universe_coverage":{
                "total":total,"valid":total,"excluded":0,
                "complete":True,"paper_staging_eligible":True,
                "universe_sha256":digest,
            },
            "proposals":[],"ranked":[],"source_quality":{},
        }

    def admit(self, report):
        return admit(report,
                     {"active_strategy_version":PROFILE,"positions":[]},
                     datetime(2026,11,13,19,0,tzinfo=IST),root=".")

    def test_four_hundred_claimed_complete_fails_without_nse_lookup(self):
        from unittest.mock import patch
        with patch(
                "india_trader.nifty500_universe.current_nifty500_master",
                side_effect=AssertionError("must reject 400 before lookup")):
            with self.assertRaisesRegex(
                    MonthlyStageError,"FULL_NIFTY500_HISTORY_REQUIRED"):
                self.admit(self.report(total=400))

    def test_claimed_complete_500_wrong_official_digest_fails(self):
        from unittest.mock import patch
        members={f"MOCK{i:03d}.NS":"UNTESTED" for i in range(500)}
        with patch(
                "india_trader.nifty500_universe.current_nifty500_master",
                return_value=members):
            with self.assertRaisesRegex(
                    MonthlyStageError,
                    "MEMBERSHIP_NOT_CURRENT_OFFICIAL_NIFTY500"):
                self.admit(self.report(total=500,digest="f"*64))

    def test_proven_matching_digest_advances_to_independent_calendar(self):
        from unittest.mock import patch
        from hashlib import sha256
        members={f"MOCK{i:03d}.NS":"UNTESTED" for i in range(500)}
        digest=sha256(chr(10).join(sorted(members)).encode()).hexdigest()
        with patch(
                "india_trader.nifty500_universe.current_nifty500_master",
                return_value=members), patch(
                "india_trader.positional_momentum_scan.is_month_end",
                return_value=False):
            with self.assertRaisesRegex(
                    MonthlyStageError,"NOT_LAST_ELIGIBLE_MONTH_SESSION"):
                self.admit(self.report(total=500,digest=digest))

    def test_nonzero_unverified_members_fail_even_with_full_member_count(self):
        from unittest.mock import patch
        report=self.report()
        report["universe_coverage"]["excluded"]=1
        with patch(
                "india_trader.nifty500_universe.current_nifty500_master",
                side_effect=AssertionError("must reject excluded first")):
            with self.assertRaisesRegex(
                    MonthlyStageError,"FULL_NIFTY500_HISTORY_REQUIRED"):
                self.admit(report)

    def test_monthly_source_screen_will_not_rank_partial_nifty500(self):
        from unittest.mock import patch
        from india_trader.positional_momentum_scan import screen
        members={f"MOCK{i:03d}.NS":"UNTESTED" for i in range(500)}
        with patch(
                "india_trader.positional_momentum_scan.is_month_end",
                return_value=True), patch(
                "india_trader.nifty500_universe.current_nifty500_master",
                return_value=members):
            with self.assertRaisesRegex(
                    MomentumError,"FULL_OFFICIAL_NIFTY500_MEMBER_SET_REQUIRED"):
                screen(list(members)[:400],root=".",
                       now=datetime(2026,11,13,19,0,tzinfo=IST),
                       as_of=DAY,
                       paper_snapshot={"active_strategy_version":PROFILE})


if __name__ == "__main__":
    unittest.main()
