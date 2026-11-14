"""Stage 3: exact corporate share adjustments reconcile with immutable fills."""
from copy import deepcopy
from contextlib import nullcontext
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.paper_accounting import reconcile
from india_trader.strategy_contracts import CANDIDATES, stamp
from india_trader.swing_corporate_adjust import (
    CorporateNormalizationError, apply, multiplier, adjusted_daily_history,
    corroborated_upstox_ratio, once)

AT = datetime(2026, 11, 16, 8, 30, tzinfo=IST)
PROFILE = CANDIDATES["swing"]


def paper():
    identity = "SWINGE|test-batch|ABC.NS"
    position = {
        "ticker": "ABC.NS", "instrument_id": "NSE:ABC-EQ",
        "signal_id": identity,
        "strategy_version": PROFILE,
        "opened_at": "2026-11-13T09:21:00+05:30",
        "quantity": 10, "sector": "TECH",
        "cost_basis_inr": 10000.0, "average_cost_inr": 1000.0,
        "entry_fees_inr": 0.0,
        "stop_inr": 990.0, "trailing_stop_inr": 990.0,
        "high_water_inr": 1020.0, "initial_fill_inr": 1000.0,
        "initial_atr14": 5.0, "initial_risk_inr": 10.0,
        "initial_stop_inr": 990.0, "catastrophe_stop_inr": 975.0,
        "highest_completed_close_inr": 1010.0,
    }
    stamp(position, "swing")
    order = {
        "id": identity, "ticker": "ABC.NS", "side": "BUY",
        "quantity": 10, "filled_quantity": 10,
        "status": "FILLED", "reserved_inr": 0,
        "signal_id": identity, "source_strategy": "swing",
    }
    stamp(order, "swing", source=position)
    event = {
        "kind": "SIMULATED_FILL", "order_id": identity,
        "ticker": "ABC.NS", "quantity": 10,
        "fill_price_inr": 1000, "notional_inr": 10000,
        "fee_inr": 0, "at": "2026-11-13T09:21:00+05:30",
        "paper_only": True,
    }
    stamp(event, "swing", source=order)
    return {
        "account_kind": "OVERNIGHT_PAPER",
        "overnight_strategy": "swing", "portfolio_id": "overnight-swing",
        "mode": "PAPER_ONLY", "orders_possible": False,
        "active_strategy_version": PROFILE,
        "initial_capital_inr": 100000, "cash_inr": 90000,
        "realized_pnl_inr": 0, "positions": [position],
        "orders": [order], "events": [event],
        "trades": [], "blocked_signal_ids": [],
    }


def proof(kind="SPLIT", purpose="Equity shares split from Rs 10 to Rs 2"):
    return {
        "ex_date": "2026-11-16", "purpose": purpose,
        "kind": kind, "sha256": "a" * 64,
        "pre_ex_session": "2026-11-13",
        "pre_ex_close": 1000,
        "pre_ex_bhav_sha256": "c" * 64,
    }


class CorporateMultiplierTests(TestCase):
    def test_bonus_ratio_preserves_exact_entitlement(self):
        self.assertEqual(multiplier("Bonus issue 1:1"),
                         (Fraction(2, 1), "BONUS"))
        self.assertEqual(multiplier("Bonus 1:2"),
                         (Fraction(3, 2), "BONUS"))

    def test_split_requires_explicit_old_and_new_face_values(self):
        self.assertEqual(
            multiplier("Sub-division of equity shares from Rs 10 to Rs 2"),
            (Fraction(5, 1), "SPLIT"))
        with self.assertRaisesRegex(
                CorporateNormalizationError, "FACE_VALUES_UNVERIFIED"):
            multiplier("Split 1:5")

    def test_both_exchanges_must_agree_on_exact_share_ratio(self):
        bonus = {"status": "success", "data": [
            {"name": "Bonus issue", "ratio": "1:2"}]}
        self.assertEqual(
            corroborated_upstox_ratio(
                bonus, {"name": "Bonus issue"}, "BONUS", Fraction(3, 2)),
            "1:2")
        split = {"status": "success", "data": [
            {"name": "Stock split", "ratio": "1:5"}]}
        self.assertEqual(
            corroborated_upstox_ratio(
                split, {"name": "Stock split"}, "SPLIT", Fraction(5, 1)),
            "1:5")
        with self.assertRaisesRegex(
                CorporateNormalizationError, "SHARE_RATIO_DISAGREES"):
            corroborated_upstox_ratio(
                split, {"name": "Stock split"}, "SPLIT", Fraction(2, 1))
        with self.assertRaisesRegex(
                CorporateNormalizationError, "MISSING_OR_DUPLICATE"):
            corroborated_upstox_ratio(
                {"status": "success", "data": [
                    {"name": "Stock split", "ratio": None}]},
                {"name": "Stock split"}, "SPLIT", Fraction(5, 1))

    def test_split_has_no_paper_cash_or_historical_fill_rewrite(self):
        state = paper()
        initial_events = deepcopy(state["events"])
        initial_orders = deepcopy(state["orders"])
        self.assertEqual(reconcile(state)["status"], "BALANCED")
        outcome = apply(
            state, state["positions"][0], when=AT, official=proof(),
            provider_sha256="b" * 64, factor=Fraction(5, 1))
        self.assertEqual(outcome["status"], "APPLIED")
        self.assertEqual(state["positions"][0]["quantity"], 50)
        self.assertEqual(state["positions"][0]["average_cost_inr"], 200)
        self.assertEqual(state["positions"][0]["initial_stop_inr"], 198)
        self.assertEqual(state["positions"][0]["cost_basis_inr"], 10000)
        self.assertEqual(state["cash_inr"], 90000)
        self.assertEqual(state["orders"], initial_orders)
        self.assertEqual(state["events"][:-1], initial_events)
        self.assertEqual(state["events"][-1]["kind"],
                         "CORPORATE_SHARE_MULTIPLIER")
        self.assertEqual(reconcile(state)["status"], "BALANCED")
        repeat = apply(
            state, state["positions"][0], when=AT, official=proof(),
            provider_sha256="b" * 64, factor=Fraction(5, 1))
        self.assertEqual(repeat["status"], "ALREADY_APPLIED")
        self.assertEqual(state["positions"][0]["quantity"], 50)
        self.assertEqual(len(state["events"]), 2)

    def test_fractional_bonus_entitlement_is_not_rounded_into_cash(self):
        state = paper()
        state["positions"][0]["quantity"] = 3
        state["orders"][0]["quantity"] = 3
        state["orders"][0]["filled_quantity"] = 3
        state["events"][0]["quantity"] = 3
        state["events"][0]["notional_inr"] = 3000
        state["positions"][0]["cost_basis_inr"] = 3000
        state["positions"][0]["average_cost_inr"] = 1000
        state["cash_inr"] = 97000
        before = deepcopy(state)
        with self.assertRaisesRegex(
                CorporateNormalizationError, "FRACTIONAL_ENTITLEMENT"):
            apply(state, state["positions"][0], when=AT,
                  official=proof(kind="BONUS", purpose="Bonus issue 1:2"),
                  provider_sha256="b" * 64, factor=Fraction(3, 2))
        self.assertEqual(state, before)

    def test_legacy_holding_is_not_changed(self):
        state = paper()
        state["positions"][0]["strategy_version"] = "swing-momentum-legacy-v1"
        with self.assertRaises(CorporateNormalizationError):
            apply(state, state["positions"][0], when=AT, official=proof(),
                  provider_sha256="b" * 64, factor=Fraction(5, 1))

    def test_historical_unadjusted_bars_rebase_only_before_ex_date(self):
        state = paper()
        apply(state, state["positions"][0], when=AT, official=proof(),
              provider_sha256="b" * 64, factor=Fraction(5, 1))
        candle = [
            {"date": "2026-11-13", "open": 990, "high": 1010,
             "low": 980, "close": 1000, "volume": 10000},
            {"date": "2026-11-16", "open": 195, "high": 203,
             "low": 190, "close": 200, "volume": 50000},
        ]
        saved = deepcopy(candle)
        adjusted = adjusted_daily_history(candle, state["positions"][0])
        self.assertEqual(adjusted[0]["close"], 200)
        self.assertEqual(adjusted[0]["volume"], 50000)
        self.assertEqual(adjusted[1], candle[1])
        self.assertEqual(candle, saved)

    def test_already_adjusted_upstox_candles_are_never_adjusted_twice(self):
        state = paper()
        apply(state, state["positions"][0], when=AT, official=proof(),
              provider_sha256="b" * 64, factor=Fraction(5, 1))
        candles = [
            {"date": "2026-11-13", "open": 198, "high": 202,
             "low": 196, "close": 200, "volume": 50000},
            {"date": "2026-11-16", "open": 195, "high": 203,
             "low": 190, "close": 200, "volume": 50000},
        ]
        result = adjusted_daily_history(candles, state["positions"][0])
        self.assertEqual(result, candles)

    def test_unknown_provider_corporate_price_mode_blocks_eod_math(self):
        state = paper()
        apply(state, state["positions"][0], when=AT, official=proof(),
              provider_sha256="b" * 64, factor=Fraction(5, 1))
        candles = [
            {"date": "2026-11-13", "open": 720, "high": 725,
             "low": 710, "close": 718, "volume": 10000},
            {"date": "2026-11-16", "open": 195, "high": 203,
             "low": 190, "close": 200, "volume": 50000},
        ]
        with self.assertRaisesRegex(
                CorporateNormalizationError,
                "UPSTOX_CORPORATE_HISTORY_MODE_UNVERIFIED"):
            adjusted_daily_history(candles, state["positions"][0])

    def test_missing_or_duplicated_factor_proof_never_adjusts_prices(self):
        state = paper()
        bad = deepcopy(state["positions"][0])
        bad["corporate_adjustments"] = [{
            "ex_date": "2026-11-16", "numerator": 5,
            "denominator": 1, "official_nse_sha256": "bad",
        }]
        with self.assertRaisesRegex(
                CorporateNormalizationError, "PROOF|HISTORY_UNVERIFIED"):
            adjusted_daily_history([], bad)
        bad["corporate_adjustments"][0]["official_nse_sha256"] = "a" * 64
        bad["corporate_adjustments"].append(
            dict(bad["corporate_adjustments"][0]))
        with self.assertRaisesRegex(
                CorporateNormalizationError, "HISTORY_UNVERIFIED"):
            adjusted_daily_history([], bad)

    def test_after_nine_ist_will_not_rewrite_ledger(self):
        state = paper()
        before = deepcopy(state)
        with self.assertRaisesRegex(
                CorporateNormalizationError,
                "CAPITAL_ADJUSTMENT_AFTER_PREOPEN_CUTOFF"):
            apply(state, state["positions"][0],
                  when=AT.replace(hour=9, minute=0),
                  official=proof(), provider_sha256="b" * 64,
                  factor=Fraction(5, 1))
        self.assertEqual(state, before)


class PreopenWorkerAtomicityTests(TestCase):
    @staticmethod
    def member():
        return {"ABC.NS": "INE002A01018"}

    @staticmethod
    def nse_action(names):
        return {
            "as_of": "2026-11-16", "sha256": "a" * 64,
            "stocks": {name: [{
                "ex_date": "2026-11-16",
                "classification": "CAPITAL_PRICE_CHANGE",
                "purpose": "Equity shares split from Rs 10 to Rs 2",
            }] for name in names},
        }

    @staticmethod
    def upstox_ratio(ratio):
        return {"status": "success", "data": [{
            "name": "Stock Split", "expiry_date": "2026-11-16",
            "event_details": [], "ratio": ratio,
        }]}

    def run_worker(self, ledger, nse, upstream, members):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text("{}", encoding="utf-8")
            saved = []
            with patch("india_trader.swing_corporate_adjust._path",
                       return_value=path), patch(
                       "india_trader.swing_corporate_adjust._state_lock",
                       return_value=nullcontext()), patch(
                       "india_trader.swing_corporate_adjust._load",
                       return_value=ledger), patch(
                       "india_trader.swing_corporate_adjust._save",
                       side_effect=lambda _, doc: saved.append(deepcopy(doc))), patch(
                       "india_trader.swing_corporate_adjust.resolve_credentials",
                       return_value={}), patch(
                       "india_trader.swing_official_prevclose.collect",
                       return_value={
                           "as_of": "2026-11-13",
                           "sha256": "c" * 64,
                           "closes": {name: 1000 for name in members},
                       }) as prev:
                result = once(
                    folder, now=AT, official_members=members,
                    nse_fetch=lambda first, last, names: nse,
                    upstox_fetch=lambda isin, token: upstream[isin])
                return result, saved[-1], prev.call_count

    def test_no_ex_event_does_not_require_prevclose_download(self):
        holdings = paper()
        members = self.member()
        record = {
            "as_of": "2026-11-16", "sha256": "a" * 64,
            "stocks": {"ABC.NS": []},
        }
        result, final, count = self.run_worker(
            holdings, record, {"INE002A01018": {
                "status": "success", "data": []}}, members)
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(final["positions"][0]["quantity"], 10)
        self.assertEqual(count, 0)

    def test_verified_split_is_atomic_whole_account_commit(self):
        original = paper()
        result, final, count = self.run_worker(
            original, self.nse_action(["ABC.NS"]),
            {"INE002A01018": self.upstox_ratio("1:5")},
            self.member())
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(final["positions"][0]["quantity"], 50)
        self.assertEqual(final["swing_corporate_preopen"]["status"], "VERIFIED")
        self.assertEqual(count, 1)
        self.assertEqual(reconcile(final)["status"], "BALANCED")
        self.assertEqual(original["positions"][0]["quantity"], 10)

    def test_disagreeing_provider_never_commits_half_portfolio(self):
        original = paper()
        other = deepcopy(original["positions"][0])
        other["ticker"] = "XYZ.NS"
        other["instrument_id"] = "NSE:XYZ-EQ"
        other["signal_id"] = "SWINGE|test-batch|XYZ.NS"
        stamp(other, "swing")
        original["positions"].append(other)
        new_order = deepcopy(original["orders"][0])
        new_order["id"] = other["signal_id"]
        new_order["ticker"] = other["ticker"]
        new_order["signal_id"] = other["signal_id"]
        stamp(new_order, "swing")
        original["orders"].append(new_order)
        new_event = deepcopy(original["events"][0])
        new_event["order_id"] = other["signal_id"]
        new_event["ticker"] = other["ticker"]
        stamp(new_event, "swing")
        original["events"].append(new_event)
        original["cash_inr"] = 80000
        self.assertEqual(reconcile(original)["status"], "BALANCED")
        members = {**self.member(), "XYZ.NS": "INE008A01013"}
        result, final, count = self.run_worker(
            original, self.nse_action(["ABC.NS", "XYZ.NS"]),
            {
                "INE002A01018": self.upstox_ratio("1:5"),
                "INE008A01013": self.upstox_ratio("1:4"),
            }, members)
        self.assertEqual(result["status"], "BLOCKED_REVIEW_REQUIRED")
        self.assertEqual(
            [(p["ticker"], p["quantity"]) for p in final["positions"]],
            [("ABC.NS", 10), ("XYZ.NS", 10)])
        self.assertEqual(len(final["events"]), 2)
        self.assertEqual(final["cash_inr"], 80000)
        self.assertEqual(final["swing_corporate_preopen"]["status"],
                         "BLOCKED_REVIEW_REQUIRED")
        self.assertEqual(reconcile(final)["status"], "BALANCED")
