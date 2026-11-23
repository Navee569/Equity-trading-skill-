"""Stage 4 Gemini intraday ORB rules and risk: fixture-only regression.

Codex executes the full suite and live Upstox/NSE feed compatibility tests.
No broker order routing, credentials or exchange connection is used here.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import TestCase

from india_trader.core import IST
from india_trader import positional_evidence_recovery as er
from india_trader.orb_gemini import (
    PROFILE, ORBGeminiError, actual_bracket, atr14, benchmark,
    daily_candidate, entry_quote, first_signal, risk_room, trailing)

DAY = date(2026, 11, 16)
NOW = datetime(2026, 11, 16, 9, 36, tzinfo=IST)


def five_bars(*, old=20, first_volume=800_000, first_close=102.0,
              later_volume=None):
    """Completed 5m history from the preceding session through 09:35."""
    old_day = date(2026, 11, 13)
    rows = []
    for i in range(old):
        t = datetime(2026, 11, 13, 13, 35, tzinfo=IST) + timedelta(minutes=5*i)
        rows.append({"timestamp": t.isoformat(), "open": 100,
                     "high": 100.5, "low": 99.5, "close": 100, "volume": 550000})
    morning = [
        (100.2, 100.9, 99.9, 100.5, 500000),
        (100.4, 101.0, 100.2, 100.7, 500000),
        (100.6, 101.1, 100.4, 100.9, 500000),
        (101.0, max(102.2, first_close), 100.7,
         first_close, first_volume),
    ]
    for i, (o, h, lo, c, vol) in enumerate(morning):
        t = datetime(2026, 11, 16, 9, 15, tzinfo=IST) + timedelta(minutes=5*i)
        rows.append({"timestamp": t.isoformat(), "open": o,
                     "high": h, "low": lo, "close": c, "volume": vol})
    if later_volume is not None:
        t = datetime(2026, 11, 16, 9, 35, tzinfo=IST)
        rows.append({"timestamp": t.isoformat(), "open": 101.8,
                     "high": 102.8, "low": 101.0, "close": 102.2,
                     "volume": later_volume})
    return rows


def daily(end, *, n=55, begin=510, slope=2.0,
          volume=1_000_000, last_volume=None):
    return {"provider": "UPSTOX", "bars": [
        {"date": (end-timedelta(days=n-1-i)).isoformat(),
         "open": begin+slope*i-1, "high": begin+slope*i+2,
         "low": begin+slope*i-2, "close": begin+slope*i,
         "volume": last_volume if i == n-1 and last_volume is not None
                   else volume}
        for i in range(n)]}


def audit(as_of):
    return {"as_of": as_of.isoformat(),
            "sector": "TECHNOLOGY", "adjusted_prices_verified": True,
            "surveillance_verified": True, "circuit_history_verified": True,
            "asm_stage": 0, "gsm_stage": 0, "t2t": False,
            "circuit_hits_120": 0, "circuit_hits_5": 0}


def order(sector="TECHNOLOGY"):
    return {"id": "BUY|TEST1", "ticker": "TEST1.NS", "side": "BUY",
            "quantity": 1000, "filled_quantity": 0, "status": "PENDING",
            "risk_cap_inr": 500.0, "filled_risk_inr": 0.0,
            "strategy_version": PROFILE, "sector": sector,
            "stop_inr": 99, "signal_id": "TEST1"}


def ledger(*, cash=100000, positions=(), orders=(), pnl=0):
    return {"mode": "PAPER_ONLY", "orders_possible": False,
            "active_strategy_version": PROFILE, "cash_inr": cash,
            "positions": list(positions), "orders": list(orders),
            "last_marks": {
                p["ticker"]: {"price_inr": p["average_cost_inr"],
                              "at": NOW.isoformat(), "provider": "UPSTOX"}
                for p in positions},
            "trades": ([{"net_pnl_inr": pnl,
                         "closed_at": NOW.isoformat()}] if pnl else [])}


def quote(**overrides):
    return {"ticker": "TEST1.NS", "provider": "UPSTOX",
            "entry_ready": True, "time": NOW.isoformat(),
            "price": 102, "bid": 101.95, "ask": 102.05,
            **overrides}


class GeminiORBMath(TestCase):
    def test_volume_qualified_first_orb_and_prior_session_atr_warmup(self):
        hit = first_signal(five_bars(), NOW, session_normal=True)
        self.assertEqual(hit["trigger_at"], "2026-11-16T09:35:00+05:30")
        self.assertGreaterEqual(hit["volume_multiple"], 1.5)
        self.assertGreater(hit["atr14_5m"], 0)
        self.assertGreater(hit["signal_close"], hit["or_high"])
        self.assertLess(hit["stop_inr"], hit["signal_close"])

    def test_price_only_earlier_break_does_not_block_later_rvol_hit(self):
        # At 09:35 there was a price breakout, but its volume was below
        # the report's 1.5x threshold. Only 09:40 can qualify.
        hit = first_signal(
            five_bars(first_volume=550000, later_volume=850000),
            NOW.replace(minute=41), session_normal=True)
        self.assertEqual(hit["trigger_at"], "2026-11-16T09:40:00+05:30")

    def test_four_same_day_five_bars_cannot_fabricate_atr14(self):
        with self.assertRaisesRegex(
                ORBGeminiError, "ATR14_PREVIOUS_SESSION_WARMUP_REQUIRED"):
            first_signal(five_bars(old=0), NOW, session_normal=True)

    def test_special_session_cannot_authorize_entry(self):
        with self.assertRaisesRegex(
                ORBGeminiError, "NORMAL_SESSION"):
            first_signal(five_bars(), NOW, session_normal=False)

    def test_actual_fill_recomputes_frozen_two_r_target(self):
        stop, target, r = actual_bracket("102", "100.50")
        self.assertEqual(stop, Decimal("100.50"))
        self.assertEqual(target, Decimal("105.00"))
        self.assertEqual(r, Decimal("1.50"))
        with self.assertRaisesRegex(ORBGeminiError, "0_6_TO_2"):
            actual_bracket("110", "100")

    def test_cumulative_1_2r_breakeven_and_1_5r_two_bar_trail(self):
        position = {"strategy_version": PROFILE,
                    "exit_mode": "ORB_GEMINI_R_MILESTONES",
                    "initial_fill_inr": 100, "initial_risk_inr": 1,
                    "stop_inr": 99, "trailing_stop_inr": 99,
                    "high_water_inr": 100, "entry_fees_inr": 5,
                    "quantity": 10}
        up = trailing(
            position, {"price": 101.60},
            [{"low": 100.50}, {"low": 100.90}],
            exit_fee_per_share=".30")
        self.assertGreaterEqual(up["trailing_stop_inr"], 100.50)
        self.assertEqual(up["trailing_stop_inr"], 100.80)
        position["trailing_stop_inr"] = up["trailing_stop_inr"]
        position["high_water_inr"] = up["high_water_inr"]
        lower = trailing(position, {"price": 100.0},
                         [{"low": 99.2}, {"low": 99.4}],
                         exit_fee_per_share=".30")
        self.assertEqual(lower["trailing_stop_inr"], 100.80)

    def test_no_missing_completed_two_bar_trailing_proof(self):
        position = {"strategy_version": PROFILE,
                    "exit_mode": "ORB_GEMINI_R_MILESTONES",
                    "initial_fill_inr": 100, "initial_risk_inr": 1,
                    "stop_inr": 99, "trailing_stop_inr": 99,
                    "high_water_inr": 101.6, "entry_fees_inr": 0,
                    "quantity": 10}
        outcome = trailing(position, {"price": 101.6},
                           [{"low": 100.3}], exit_fee_per_share=".20")
        self.assertTrue(outcome["two_completed_five_min_lows_missing"])
        self.assertGreaterEqual(outcome["trailing_stop_inr"], 100.2)

    def test_spread_and_gap_freshness_are_final_quote_rules(self):
        self.assertLess(
            entry_quote(quote(), now=NOW, expected="TEST1.NS",
                        previous_close=101, opening_price=101.0,
                        verified_normal=True)["spread_pct"],
            Decimal(".12"))
        with self.assertRaisesRegex(ORBGeminiError, "SPREAD"):
            entry_quote(
                quote(bid=101, ask=102.5), now=NOW,
                expected="TEST1.NS", previous_close=101,
                opening_price=101.0, verified_normal=True)
        with self.assertRaisesRegex(ORBGeminiError, "OPENING_GAP"):
            entry_quote(
                quote(price=103.8, bid=103.79, ask=103.81),
                now=NOW, expected="TEST1.NS", previous_close=101,
                opening_price=103.5, verified_normal=True)
        # A stock can rally 3% AFTER an acceptable opening gap. The
        # entry gap must follow the 09:15 open, not the later traded price.
        self.assertGreater(
            entry_quote(
                quote(price=104, bid=103.96, ask=104.04),
                now=NOW, expected="TEST1.NS", previous_close=101,
                opening_price=101.0, verified_normal=True)["price"],
            Decimal("103"))
        with self.assertRaisesRegex(ORBGeminiError, "TEN_SECONDS"):
            entry_quote(
                quote(time=(NOW-timedelta(seconds=11)).isoformat()),
                now=NOW, expected="TEST1.NS", previous_close=101,
                opening_price=101.0, verified_normal=True)


class GeminiORBDailyAndRisk(TestCase):
    def test_prior_completed_nifty500_trend_and_vix_range(self):
        as_of = date(2026, 11, 13)
        approved = benchmark(
            as_of, daily(as_of), daily(as_of, begin=18, slope=0))
        self.assertEqual(approved["provider"], "UPSTOX")
        bad = daily(as_of, begin=25, slope=0)
        with self.assertRaisesRegex(ORBGeminiError, "TREND_OR_VIX"):
            benchmark(as_of, daily(as_of), bad)

    def test_50_crore_median_turnover_and_top25_rvol_input(self):
        as_of = date(2026, 11, 13)
        row = daily_candidate(
            "TEST1.NS", daily(as_of, last_volume=2_000_000),
            as_of, audit(as_of), {"clear": True, "blackout": []})
        self.assertGreater(row["median_turnover_inr"], 500_000_000)
        self.assertGreater(row["prior_day_relative_volume"], 1.5)
        bad = audit(as_of)
        bad["circuit_hits_5"] = 1
        with self.assertRaisesRegex(ORBGeminiError, "NSE_ELIGIBILITY"):
            daily_candidate(
                "TEST1.NS", daily(as_of),
                as_of, bad, {"clear": True, "blackout": []})

    def test_candidate_uses_nse_recovered_close_and_exposes_upstox_difference(self):
        as_of = date(2026, 11, 13)
        provider_doc = daily(as_of, n=260)
        recovered = [dict(row) for row in provider_doc["bars"]]
        provider_doc["bars"][-1]["close"] += 3.0
        provider_doc["bars"][-1]["high"] += 5.0
        recovered[-1]["high"] += 5.0
        evidence = audit(as_of)
        evidence.update({
            "_verified_adjusted_ticker": "TEST1.NS",
            "_verified_adjusted_history": recovered,
            "price_history_sha256": er._digest(recovered),
        })
        row = daily_candidate(
            "TEST1.NS", provider_doc, as_of, evidence,
            {"clear": True, "blackout": []})
        self.assertEqual(row["prev_close"], recovered[-1]["close"])
        self.assertEqual(
            row["provider_mark_check"]["status"],
            "WITHIN_NSE_SESSION_RANGE_DIFFERENCE")
        self.assertEqual(
            row["provider_mark_check"]["provider"], "UPSTOX")

    def test_two_names_one_sector_and_25_percent_notional(self):
        candidate = order()
        account = ledger(orders=[candidate])
        allowed, reason = risk_room(account, candidate, NOW, 100)
        self.assertEqual((allowed, reason), (250, "READY"))
        same_sector = {"ticker": "OLDER.NS", "quantity": 10,
                       "sector": "TECHNOLOGY", "average_cost_inr": 100,
                       "strategy_version": "intra-orb-legacy-v1"}
        blocked = ledger(positions=[same_sector], orders=[candidate])
        self.assertEqual(
            risk_room(blocked, candidate, NOW, 100),
            (0, "ORB_SLOT_OR_ONE_SECTOR_RULE"))

    def test_unclassified_legacy_holding_or_pending_buy_blocks_new_sector(self):
        candidate = order()
        holding = {
            "ticker": "OLDER.NS", "quantity": 2, "sector": None,
            "average_cost_inr": 150,
            "strategy_version": "intra-orb-legacy-v1"}
        with self.assertRaisesRegex(
                ORBGeminiError, "EXISTING_HOLDING_SECTOR_UNVERIFIED"):
            risk_room(
                ledger(positions=[holding], orders=[candidate]),
                candidate, NOW, 100)
        prior = {
            "id": "BUY|OTHER", "ticker": "OTHER.NS", "sector": None,
            "side": "BUY", "status": "PENDING", "quantity": 5,
            "filled_quantity": 0, "max_fill_price_inr": 200,
            "risk_cap_inr": 100, "filled_risk_inr": 0}
        with self.assertRaisesRegex(
                ORBGeminiError, "OTHER_PENDING_SECTOR_UNVERIFIED"):
            risk_room(
                ledger(orders=[candidate, prior]), candidate, NOW, 100)

    def test_daily_realized_and_unrealized_loss_gate(self):
        candidate = order()
        account = ledger(orders=[candidate], pnl=-1600)
        self.assertEqual(
            risk_room(account, candidate, NOW, 100),
            (0, "ORB_COMBINED_DAILY_DRAWDOWN_LIMIT"))

    def test_existing_failed_or_sold_ticker_cannot_reenter_today(self):
        candidate = order()
        other = {**candidate, "id": "BUY|OLDER",
                 "status": "CANCELLED",
                 "submitted_at": NOW.isoformat()}
        account = ledger(orders=[candidate, other])
        self.assertEqual(
            risk_room(account, candidate, NOW, 100),
            (0, "ORB_ONE_BUY_PER_TICKER_DAY"))

if __name__ == "__main__":
    import unittest
    unittest.main()
