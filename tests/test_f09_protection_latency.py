"""F-09 reproducible protective-monitor latency + safety acceptance.

A virtual monotonic clock simulates 5/15/40-second provider delays without
sleeping or claiming those replay timings are live network benchmarks.
All accounts remain reconciled local PAPER portfolios; no broker orders.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from contextlib import redirect_stdout

from india_trader import swing_protection, positional_protection
from india_trader import overnight_paper as ov
from india_trader.paper_accounting import reconcile
from india_trader.paper_lifecycle import _save, _state_lock
from india_trader.protection_latency import (
    report, summarize, provider_failover, append_rows, METRICS)
from tests.test_swing_market_hours import (
    SwingProtectionTests, TapeFeed, NOW)
from tests.test_positional_market_hours import PositionalProtectionTests
from tests.test_step8_overnight import NAME

ALT = "TCS.NS"


class VirtualMonotonic:
    def __init__(self):
        self.current = 500000.0

    def __call__(self):
        return self.current

    def advance(self, seconds):
        self.current += seconds


class DelayedFeed(TapeFeed):
    def __init__(self, now, price, virtual, quote_seconds,
                 candle_seconds=0, failover=False, **kwargs):
        provider = "FYERS" if failover else "UPSTOX"
        super().__init__(now, price, source=provider, **kwargs)
        self.virtual = virtual
        self.quote_seconds = quote_seconds
        self.candle_seconds = candle_seconds
        self.failover = failover

    def fetch_quote(self, ticker, require_fresh, max_age_seconds):
        self.virtual.advance(self.quote_seconds)
        if ticker != NAME:
            # Same verified synthetic quote shape for the second holding.
            doc = super().fetch_quote(NAME, require_fresh, max_age_seconds)
            doc["ticker"] = ticker
        else:
            doc = super().fetch_quote(ticker, require_fresh, max_age_seconds)
        doc["attempts"] = (
            [{"source": "UPSTOX", "status": "FAILED", "reason": "OUTAGE"}]
            if self.failover else [])
        return doc

    def fetch_candles(self, ticker, range_, interval,
                      require_entry_ready, allow_yahoo):
        self.virtual.advance(self.candle_seconds)
        if ticker != NAME:
            return super().fetch_candles(NAME, range_, interval,
                                         require_entry_ready, allow_yahoo)
        return super().fetch_candles(ticker, range_, interval,
                                     require_entry_ready, allow_yahoo)


def fixture(test, strategy):
    if strategy == "swing":
        f = SwingProtectionTests(
            "test_missing_depth_stages_intent_but_does_not_sell")
    else:
        f = PositionalProtectionTests(
            "test_missing_depth_and_candle_preserve_held_risk")
    f.setUp()
    test.addCleanup(f.doCleanups)
    return f


def _state(f, strategy):
    return ov._load(f.path, strategy)


def duplicate_holding(f, strategy):
    """Add another real balanced paper position by cloning reconciled buys."""
    with _state_lock(f.path):
        state = _state(f, strategy)
        original_cash = state["cash_inr"]
        original_initial = state["initial_capital_inr"]
        orders = copy.deepcopy(state["orders"])
        events = copy.deepcopy(state["events"])
        trades = copy.deepcopy(state["trades"])
        positions = copy.deepcopy(state["positions"])
        assert len(positions) == 1 and not trades
        mapping = {}
        for order in orders:
            old = order["id"]
            mapping[old] = old + "|TCS"
            order["id"] = mapping[old]
            order["ticker"] = ALT
            if "signal_id" in order and isinstance(order["signal_id"], str):
                order["signal_id"] += "|TCS"
        for event in events:
            event["order_id"] = mapping[event["order_id"]]
            event["ticker"] = ALT
        position = positions[0]
        position["ticker"] = ALT
        position["signal_id"] += "|TCS"
        position["instrument_id"] = "SYNTHETIC-TCS-PAPER"
        state["orders"].extend(orders)
        state["events"].extend(events)
        state["positions"].append(position)
        if NAME in state["last_marks"]:
            state["last_marks"][ALT] = copy.deepcopy(state["last_marks"][NAME])
        # Two separate model purchases, and twice the initial cash deposit.
        state["initial_capital_inr"] = 2 * original_initial
        state["cash_inr"] = 2 * original_cash
        assert reconcile(state)["status"] == "BALANCED"
        _save(f.path, state)
    return _state(f, strategy)


class LatencyF09Tests(TestCase):
    def test_5_15_40_second_quote_delays_and_percentile_report(self):
        f = fixture(self, "swing")
        stop = float(_state(f, "swing")["positions"][0]["stop_inr"])
        for i, seconds in enumerate((5, 15, 40)):
            clock = VirtualMonotonic()
            at = NOW + timedelta(minutes=i)
            feed = DelayedFeed(at, stop - 2, clock, seconds, candle_seconds=2,
                               qty=None)
            result = swing_protection.once(
                f.root, now=at, manager=feed, latency_clock=clock)
            self.assertEqual(result["latency_telemetry_status"], "RECORDED")
            self.assertEqual(result["fills"], [])
            self.assertTrue(result["pending_exits"], result)
        view = report(f.root, strategy="swing",
                      now=NOW + timedelta(minutes=10))
        self.assertEqual(view["live_measurements"], 0)
        self.assertEqual(view["synthetic_replay_measurements"], 3)
        group = next(g for g in view["groups"] if g["dimension"] == "strategy")
        quote = group["metrics_ms"]["quote_fetch_ms"]
        self.assertEqual(quote, {"n": 3, "p50": 15000.0,
                                 "p95": 37500.0, "p99": 39500.0})
        self.assertEqual(group["with_modeled_fill"], 0)
        self.assertEqual(group["metrics_ms"]["trigger_to_fill_ms"]["n"], 0)
        self.assertEqual(group["metrics_ms"]["candle_fetch_ms"]["p95"], 2000.0)
        self.assertEqual(group["unfilled_or_unavailable"], 3)
        # The synthetic figures are attached to the CI run as a transparent
        # artifact for audit; never label them production execution latency.
        artifact = os.environ.get("F09_REPORT_ARTIFACT_PATH")
        if artifact:
            path = Path(artifact)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "validation": "SYNTHETIC_REPLAY_ONLY",
                "source": "test_f09_protection_latency",
                "quote_delays_seconds": [5, 15, 40],
                "safety_result": "NO_FABRICATED_FILL",
                "latency_report": view,
            }, indent=2), encoding="utf-8")

    def test_quote_with_40_second_old_timestamp_never_executes(self):
        f = fixture(self, "swing")
        stop = float(_state(f, "swing")["positions"][0]["stop_inr"])
        clock = VirtualMonotonic()
        feed = DelayedFeed(NOW, stop - 2, clock, 40, quote_offset=40)
        result = swing_protection.once(
            f.root, now=NOW, manager=feed, latency_clock=clock)
        self.assertEqual(result["fills"], [])
        self.assertIn("DATA_UNAVAILABLE",
                      [a["status"] for a in result["alerts"]])
        view = report(f.root, strategy="swing", now=NOW + timedelta(minutes=1))
        group = next(g for g in view["groups"] if g["dimension"] == "strategy")
        self.assertEqual(group["metrics_ms"]["quote_fetch_ms"]["p50"], 40000.0)
        self.assertEqual(group["with_modeled_fill"], 0)
        self.assertEqual(reconcile(_state(f, "swing"))["status"], "BALANCED")

    def test_multiple_positions_are_checked_sequentially_and_failover_visible(self):
        f = fixture(self, "swing")
        state = duplicate_holding(f, "swing")
        self.assertEqual(len(state["positions"]), 2)
        stops = [float(x["stop_inr"]) for x in state["positions"]]
        clock = VirtualMonotonic()
        feed = DelayedFeed(NOW, min(stops) - 5, clock, 15,
                           candle_seconds=5, failover=True, qty=None)
        result = swing_protection.once(
            f.root, now=NOW, manager=feed, latency_clock=clock)
        self.assertEqual(result["positions_seen"], 2)
        self.assertEqual(result["fills"], [])
        self.assertEqual(len(result["pending_exits"]), 2)
        self.assertEqual(len([c for c in feed.calls if c[0] == "quote"]), 2)
        self.assertEqual(reconcile(_state(f, "swing"))["status"], "BALANCED")
        view = report(f.root, strategy="swing", now=NOW + timedelta(minutes=1))
        self.assertEqual(view["samples"], 2)
        failover = next(g for g in view["groups"]
                        if g["dimension"] == "failover"
                        and g["name"] == "UPSTOX_TO_FYERS")
        self.assertEqual(failover["samples"], 2)
        self.assertEqual(failover["metrics_ms"]["quote_fetch_ms"]["p95"],
                         15000.0)
        # End-to-end cycle includes both sequential quote/candle stalls;
        # a configured 15s loop is NOT a 15s worst-case reaction bound.
        self.assertGreaterEqual(
            failover["metrics_ms"]["cycle_total_ms"]["p95"], 40000)
        self.assertGreaterEqual(
            failover["metrics_ms"]["position_queue_wait_ms"]["p95"], 19000)
        self.assertEqual(failover["with_modeled_fill"], 0)

    def test_positional_paper_fill_timing_and_strategy_isolation(self):
        f = fixture(self, "positional")
        stop = float(_state(f, "positional")["positions"][0]["stop_inr"])
        clock = VirtualMonotonic()
        feed = DelayedFeed(NOW, stop - 2, clock, 5, candle_seconds=3)
        result = positional_protection.once(
            f.root, now=NOW, manager=feed, latency_clock=clock)
        self.assertEqual(result["latency_telemetry_status"], "RECORDED")
        self.assertTrue(result["fills"])
        view = report(f.root, now=NOW + timedelta(minutes=1))
        self.assertEqual(view["samples"], 1)
        self.assertEqual(view["live_measurements"], 0)
        g = next(x for x in view["groups"]
                 if x["dimension"] == "strategy" and x["name"] == "positional")
        self.assertEqual(g["with_trigger"], 1)
        self.assertEqual(g["with_intent"], 1)
        self.assertEqual(g["with_modeled_fill"], 1)
        self.assertEqual(g["metrics_ms"]["quote_fetch_ms"]["p99"], 5000.0)
        self.assertEqual(g["metrics_ms"]["candle_fetch_ms"]["p99"], 3000.0)
        self.assertGreaterEqual(g["metrics_ms"]["trigger_to_fill_ms"]["p99"],
                                3000.0)
        self.assertEqual(g["metrics_ms"]["source_event_to_fill_ms"]["n"], 0)
        self.assertEqual(reconcile(_state(f, "positional"))["status"], "BALANCED")

    def test_telemetry_write_failure_cannot_block_protective_sell(self):
        f = fixture(self, "swing")
        stop = float(_state(f, "swing")["positions"][0]["stop_inr"])
        path = f.root / "trader/state/latency/swing.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        sentinel = f.root / "untouched.txt"
        sentinel.write_text("unmodified", encoding="utf-8")
        try:
            path.symlink_to(sentinel)
        except (OSError, NotImplementedError) as exc:
            # Unprivileged Windows accounts may lack symlink creation
            # permission (WinError 1314); do not require administrator rights
            # to run the rest of the protective-fill regression suite.
            if isinstance(exc, NotImplementedError) or (
                    getattr(exc, "winerror", None) == 1314):
                self.skipTest("symlink creation unavailable: " + str(exc))
            raise
        clock = VirtualMonotonic()
        result = swing_protection.once(
            f.root, now=NOW, manager=DelayedFeed(
                NOW, stop - 2, clock, 5, candle_seconds=2),
            latency_clock=clock)
        self.assertTrue(result["fills"])
        self.assertEqual(result["latency_telemetry_status"], "UNAVAILABLE")
        self.assertEqual(sentinel.read_text(), "unmodified")
        self.assertEqual(reconcile(_state(f, "swing"))["status"], "BALANCED")

    def test_report_percentile_validates_empty_and_malformed_rows(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            empty = report(root, now=NOW)
            self.assertEqual(empty["samples"], 0)
            self.assertEqual(empty["groups"], [])
            path = root / "trader/state/latency/swing.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text("invalid JSON\n{}\n", encoding="utf-8")
            bad = report(root, now=NOW)
            self.assertEqual(bad["samples"], 0)
            self.assertEqual(bad["invalid_rows"], 2)

    def test_replay_report_command_does_not_require_live_api(self):
        f = fixture(self, "positional")
        clock = VirtualMonotonic()
        stop = float(_state(f, "positional")["positions"][0]["stop_inr"])
        positional_protection.once(f.root, now=NOW, manager=DelayedFeed(
            NOW, stop - 2, clock, 5, qty=None), latency_clock=clock)
        output = io.StringIO()
        with redirect_stdout(output):
            rc = positional_protection.main(
                ["latency-report", "--root", str(f.root), "--days", "3"])
        self.assertEqual(rc, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["portfolio"], "positional")
        # Historical replay is dated 05-Nov-2026. A real CLI report must
        # exclude it once its requested 3-day window expires. Prove the
        # sample is durable using a deterministic replay-clock report, then
        # assert the CLI's actual *current-time* lookback semantics.
        stable = report(f.root, now=NOW + timedelta(hours=1), days=3)
        self.assertEqual(stable["samples"], 1)
        age = (datetime.now(timezone.utc) -
               NOW.astimezone(timezone.utc)).total_seconds()
        within_window = 0 <= age <= 3 * 86400
        self.assertEqual(result["synthetic_replay_measurements"],
                         int(within_window))
        self.assertFalse(result["orders_possible"] if "orders_possible" in result
                         else False)
        # Verify the documented combined top-level command as well.
        from india_trader.__main__ import main as top_level_main
        combined = io.StringIO()
        with redirect_stdout(combined):
            code = top_level_main([
                "protection-latency", "--root", str(f.root), "--days", "3"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(combined.getvalue())["samples"],
                         int(within_window))

    def test_failover_classification_requires_attempt_evidence(self):
        self.assertEqual(provider_failover("FYERS", [
            {"source": "UPSTOX", "status": "FAILED"}]), "UPSTOX_TO_FYERS")
        self.assertEqual(provider_failover("FYERS", None), "NOT_REPORTED")
        self.assertEqual(provider_failover("UPSTOX", []), "NONE_OBSERVED")


if __name__ == "__main__":
    from unittest import main
    main()
