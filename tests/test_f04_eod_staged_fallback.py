"""F-04 deferred Codex regression scenarios for staged EOD protection.

Use real isolated ledger + existing research-fixture accounts. These tests are
AUTHORED BUT NOT EXECUTED by the source-delivery assistant per user request.
"""
from __future__ import annotations

import copy
from datetime import datetime
from unittest import TestCase

from india_trader.core import IST
from india_trader import overnight_paper as ov
from india_trader import overnight_automation as auto
from india_trader import swing_protection, positional_protection
from india_trader.paper_accounting import reconcile
from india_trader.paper_lifecycle import _state_lock, _save
from tests.test_swing_market_hours import SwingProtectionTests, TapeFeed
from tests.test_positional_market_hours import PositionalProtectionTests
from tests.test_step8_overnight import (
    NAME, SETTLE_TIME, SECOND_TIME, SECOND_DAY, NextDayFeed)


class EodRecoveringQuote(NextDayFeed):
    """Verified completed daily bar with low crossing stop; close recovers."""
    def __init__(self, stop, *, fail=False):
        super().__init__(prices={NAME: max(float(stop) + 20, 30)},
                         day=SECOND_DAY, fail=fail)
        self.stop = float(stop)

    def fetch_daily(self, ticker, end_day=None):
        data = super().fetch_daily(ticker, end_day=end_day)
        row = data["bars"][-1]
        # Valid OHLC that crosses the PRIOR stop during the session while
        # recovering above it at the close. EOD cannot claim an old fill.
        row["low"] = min(float(row["low"]), self.stop - 0.5)
        row["high"] = max(float(row["high"]), float(row["open"]), float(row["close"]))
        return data


class F04StagedFallbackTests(TestCase):
    def fixture(self, strategy):
        cls = SwingProtectionTests if strategy == "swing" else PositionalProtectionTests
        f = cls("test_stop_breach_executes_without_ai_and_uses_bid_below_stop"
                if strategy == "swing" else
                "test_stop_breach_midweek_ignores_ai_and_weekly_review")
        f.setUp()
        self.addCleanup(f.doCleanups)
        state_before = ov._load(f.path, strategy)
        assert state_before["positions"]
        # Represent a valid outstanding future execution batch after an
        # existing position was filled in a prior completed session.
        with _state_lock(f.path):
            state = ov._load(f.path, strategy)
            staged = copy.deepcopy(state["overnight_batches"][0])
            staged.update({
                "id": "f04e" * 8, "status": "STAGED",
                "source_date": SECOND_DAY.isoformat(),
                "staged_at": SECOND_TIME.isoformat(),
                "source_generated_at": SECOND_TIME.isoformat(),
                "execution_model": "NEXT_SESSION_INTRADAY_PAPER",
                "settlement_session": None, "settled_at": None,
                "source_kind": "RESEARCH_NEXT_SESSION_STAGED",
            })
            state["overnight_batches"].append(staged)
            _save(f.path, state)
        return f, staged

    def test_swing_staged_batch_does_not_suppress_completed_eod_stop(self):
        f, original_batch = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        result = ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                                manager=EodRecoveringQuote(stop))
        self.assertEqual(result["status"], "EOD_PROTECTIVE_RISK_DETECTED")
        self.assertEqual(result["confirmed_stops"][0]["reason"],
                         "EOD_INTRADAY_STOP_BREACH")
        self.assertFalse(result["historical_eod_fill_performed"])
        self.assertFalse(result["staged_batch_mutated"])
        state = ov._load(f.path, "swing")
        self.assertEqual(state["overnight_batches"][-1], original_batch)
        self.assertEqual(len([o for o in state["orders"]
                              if o.get("reason") == "STOP_OR_TRAIL" and
                              o["status"] == "PENDING"]), 1)
        self.assertTrue(state["positions"])
        self.assertEqual(reconcile(state)["status"], "BALANCED")

    def test_repeat_eod_observation_does_not_duplicate_protective_order(self):
        f, _ = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        feed = EodRecoveringQuote(stop)
        for _ in range(2):
            result = ov.monitor_eod(f.root, "swing", now=SECOND_TIME, manager=feed)
            self.assertEqual(result["status"], "EOD_PROTECTIVE_RISK_DETECTED")
        state = ov._load(f.path, "swing")
        self.assertEqual(len([o for o in state["orders"]
                              if o.get("reason") == "STOP_OR_TRAIL"]), 1)
        self.assertEqual(len([e for e in state["events"]
                              if e["kind"] == "ENTRY_INVALIDATED"]), 1)
        self.assertEqual(reconcile(state)["status"], "BALANCED")

    def test_worker_outage_and_missing_daily_source_escalates_unverified_risk(self):
        f, original = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        result = auto.once(f.root, now=SECOND_TIME, manager=EodRecoveringQuote(stop, fail=True))
        self.assertEqual(result["status"], "OVERNIGHT_ATTENTION_REQUIRED")
        self.assertEqual(result["strategies"][0]["status"], "EOD_RISK_EVIDENCE_UNAVAILABLE")
        state = ov._load(f.path, "swing")
        self.assertEqual(state["overnight_batches"][-1], original)
        self.assertEqual(state["eod_risk_guard"]["status"], "EOD_RISK_EVIDENCE_UNAVAILABLE")
        self.assertEqual(state["eod_risk_guard"]["missing_evidence_tickers"], [NAME])
        self.assertEqual(reconcile(state)["status"], "BALANCED")

    def test_automation_flags_stop_before_wait_intraday_batch(self):
        f, original = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        result = auto.once(f.root, now=SECOND_TIME, manager=EodRecoveringQuote(stop))
        self.assertEqual(result["status"], "OVERNIGHT_ATTENTION_REQUIRED")
        self.assertEqual(result["strategies"][0]["status"], "EOD_PROTECTIVE_RISK_UNRESOLVED")
        state = ov._load(f.path, "swing")
        self.assertEqual(state["overnight_batches"][-1], original)
        self.assertEqual(len(state["positions"]), 1)

    def test_future_fresh_quote_and_depth_only_can_fill_old_eod_intent(self):
        f, _ = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                       manager=EodRecoveringQuote(stop))
        self.assertEqual(len(ov._load(f.path, "swing")["positions"]), 1)
        future = datetime(2026, 11, 6, 11, 0, 20, tzinfo=IST)
        first = swing_protection.once(f.root, now=future,
                                      manager=TapeFeed(future, stop + 15,
                                                       qty=0))
        self.assertEqual(first["fills"], [])
        state = ov._load(f.path, "swing")
        self.assertEqual(len(state["positions"]), 1)
        later = datetime(2026, 11, 6, 11, 1, 20, tzinfo=IST)
        second = swing_protection.once(f.root, now=later,
                                       manager=TapeFeed(later, stop + 15,
                                                        qty=100000))
        self.assertTrue(second["fills"])
        self.assertEqual(reconcile(ov._load(f.path, "swing"))["status"], "BALANCED")

    def test_positional_staged_rebalance_does_not_trigger_synthetic_3r_sell(self):
        f, staged = self.fixture("positional")
        state = ov._load(f.path, "positional")
        stop = float(state["positions"][0]["stop_inr"])
        result = ov.monitor_eod(f.root, "positional", now=SECOND_TIME,
                                manager=EodRecoveringQuote(stop))
        self.assertEqual(result["status"], "EOD_PROTECTIVE_RISK_DETECTED")
        self.assertTrue(all(e["reason"] in (
            "EOD_GAP_STOP_BREACH", "EOD_INTRADAY_STOP_BREACH", "EOD_STOP_MONITOR")
            for e in result["confirmed_stops"]))
        self.assertEqual(ov._load(f.path, "positional")["overnight_batches"][-1], staged)
        self.assertEqual(len([o for o in ov._load(f.path, "positional")["orders"]
                              if o["id"].startswith("POSITIONALM|")]), 1)

    def test_safe_eod_still_preserves_original_intraday_batch_wait(self):
        f, staged = self.fixture("swing")
        position = ov._load(f.path, "swing")["positions"][0]
        stop = float(position["stop_inr"])
        # Construct an ordinary completed candle that never crosses the stop.
        safe = EodRecoveringQuote(stop)
        def safe_fetch(ticker, end_day=None):
            data = NextDayFeed.fetch_daily(safe, ticker, end_day=end_day)
            row = data["bars"][-1]
            row["low"] = max(float(row["low"]), stop + 3)
            return data
        safe.fetch_daily = safe_fetch
        result = ov.monitor_eod(f.root, "swing", now=SECOND_TIME, manager=safe)
        self.assertEqual(result["status"], "STAGED_BATCH_PRIORITY")
        saved = ov._load(f.path, "swing")
        self.assertEqual(saved["overnight_batches"][-1], staged)
        self.assertEqual(saved["eod_risk_guard"]["status"], "EOD_STAGED_RISK_CLEARED")
        self.assertFalse(any(o.get("reason") == "STOP_OR_TRAIL" for o in saved["orders"]))

    def test_preexisting_pending_sell_is_not_duplicated(self):
        from india_trader.auto_paper_broker import LocalPaperBroker
        f, staged = self.fixture("swing")
        with _state_lock(f.path):
            state = ov._load(f.path, "swing")
            position = state["positions"][0]
            broker = LocalPaperBroker(state, {
                **ov._broker_settings(state), "intraday_book_required": True})
            broker.submit({
                "id": "F04-LEGACY-PENDING-SELL", "ticker": position["ticker"],
                "side": "SELL", "quantity": position["quantity"],
                "signal_id": position["signal_id"], "reserved_inr": 0.0,
                "reason": "WEEKLY_REBALANCE", "source_strategy": "swing",
            }, SECOND_TIME)
            _save(f.path, state)
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        result = ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                                manager=EodRecoveringQuote(stop))
        self.assertEqual(result["status"], "EOD_RISK_EVIDENCE_UNAVAILABLE")
        self.assertEqual(result["conflicting_order_tickers"], [NAME])
        saved = ov._load(f.path, "swing")
        self.assertEqual(len([o for o in saved["orders"] if o["side"] == "SELL"]), 1)
        self.assertEqual(saved["overnight_batches"][-1], staged)

    def test_missing_eod_proof_causes_off_session_readiness_failure(self):
        f, _ = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        result = ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                                manager=EodRecoveringQuote(stop, fail=True))
        self.assertEqual(result["status"], "EOD_RISK_EVIDENCE_UNAVAILABLE")
        now = datetime(2026, 11, 5, 19, 2, tzinfo=IST)
        self.assertEqual(swing_protection.once(f.root, now=now)["status"], "MARKET_CLOSED")
        with self.assertRaisesRegex(ov.OvernightError, "NOT_READY"):
            swing_protection.readiness(f.root, now=now)

    def test_no_buy_can_increase_open_risk_when_eod_proof_is_missing(self):
        from india_trader.auto_paper_broker import LocalPaperBroker
        from india_trader.overnight_eod_guard import blocks_new_buy
        f, _ = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                       manager=EodRecoveringQuote(stop, fail=True))
        state = ov._load(f.path, "swing")
        self.assertTrue(blocks_new_buy(state, NAME))
        self.assertFalse(blocks_new_buy(state, "OTHER.NS"))
        broker = LocalPaperBroker(state, ov._broker_settings(state))
        with self.assertRaisesRegex(ValueError, "unresolved EOD protection"):
            broker.submit({
                "id": "F04-BLOCKED-FRESH-BUY", "ticker": NAME, "side": "BUY",
                "signal_id": "OTHER-VALID-RESEARCH", "quantity": 1,
                "reserved_inr": 0.0,
            }, SECOND_TIME)
        self.assertEqual(reconcile(state)["status"], "BALANCED")

    def test_verified_later_eod_can_clear_previous_unverified_guard(self):
        f, staged = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                       manager=EodRecoveringQuote(stop, fail=True))
        ov.cancel_staged(f.root, "swing", staged["id"], "USER_WITHDREW",
                         now=SECOND_TIME)
        safe = EodRecoveringQuote(stop)
        def safe_fetch(ticker, end_day=None):
            doc = NextDayFeed.fetch_daily(safe, ticker, end_day=end_day)
            last = doc["bars"][-1]
            last["low"] = max(float(last["low"]), stop+3)
            return doc
        safe.fetch_daily = safe_fetch
        result = ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                                manager=safe)
        self.assertEqual(result["status"], "EOD_MONITORED")
        ledger = ov._load(f.path, "swing")
        self.assertEqual(ledger["eod_risk_guard"]["status"],
                         "EOD_STAGED_RISK_CLEARED")
        self.assertEqual(reconcile(ledger)["status"], "BALANCED")

    def test_off_session_monitor_readiness_reports_unresolved_pending_sell(self):
        f, _ = self.fixture("swing")
        stop = float(ov._load(f.path, "swing")["positions"][0]["stop_inr"])
        ov.monitor_eod(f.root, "swing", now=SECOND_TIME,
                       manager=EodRecoveringQuote(stop))
        clock = datetime(2026, 11, 5, 19, 1, tzinfo=IST)
        self.assertEqual(swing_protection.once(f.root, now=clock)["status"], "MARKET_CLOSED")
        with self.assertRaisesRegex(ov.OvernightError, "NOT_READY"):
            swing_protection.readiness(f.root, now=clock)


if __name__ == "__main__":
    from unittest import main
    main()
