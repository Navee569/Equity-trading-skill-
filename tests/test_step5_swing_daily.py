"""Step 5 tests: completed daily data, provider priority, source safety and paper outputs."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from india_trader.core import IST
from india_trader.market_data_manager import FeedUnavailable
from india_trader import market_scanner, swing_scan


NOW = datetime(2026, 11, 3, 19, 0, tzinfo=IST)
LATEST = date(2026, 11, 3)
SYMBOL = "TEST.NS"


def _rows(*, breakout=False, n=330):
    days = pd.bdate_range(end=LATEST, periods=n)
    close = np.linspace(80.0, 210.0, n)
    result = []
    for i, day in enumerate(days):
        p = float(close[i])
        result.append({"date":day.date().isoformat(),"open":p * .998,"high":p * 1.008,
                       "low":p * .992,"close":p,"volume":2_000_000.0})
    if breakout:
        p = float(close[-2])*1.045
        result[-1].update({"open":p*.998,"high":p*1.008,
                           "low":p*.990,"close":p,"volume":5_000_000.0})
    return result


def _index(*, state="RISK-ON"):
    x = _rows()
    if state == "RISK-OFF":
        x[-1].update({"open":32.0,"high":34.0,"low":25.0,"close":30.0})
    elif state == "CAUTION":
        x[-1].update({"open":190.0,"high":192.0,"low":188.0,"close":190.0})
    return x


class FakeManager:
    def __init__(self, rows=None, provider="UPSTOX", fail=False, altered=False):
        self.rows = rows if rows is not None else _rows(breakout=True)
        self.provider = provider
        self.fail = fail
        self.altered = altered
        self.calls = []

    def fetch_daily(self, ticker, end_day=None):
        self.calls.append((ticker,end_day))
        if self.fail:
            raise FeedUnavailable([{"source":"UPSTOX","status":"UNAVAILABLE"}])
        bars = [dict(x) for x in self.rows if x["date"] <= end_day.isoformat()][-70:]
        if self.altered:
            bars[-1]["close"] *= 1.10
            bars[-1]["high"] = bars[-1]["close"] * 1.01
        return {"provider":self.provider,"source":"completed broker daily",
                "bars":bars,"entry_ready":False,"orders_possible":False}


def fetch_source(index=None, stocks=None):
    index = index if index is not None else _index()
    stocks = stocks or {SYMBOL: _rows(breakout=True)}
    def fetch(ticker, cutoff):
        rows = index if ticker == swing_scan.BENCHMARK else stocks[ticker]
        return [dict(x) for x in rows if x["date"] <= cutoff.isoformat()]
    return fetch


class Step5DailySwingTests(unittest.TestCase):
    def test_old_empty_yahoo_placeholder_is_skipped_but_other_gaps_block(self):
        days = [date(2026, 1, 14), date(2026, 1, 15), LATEST]
        payload = {"t": [datetime.combine(day, time(15, 30), IST).timestamp() for day in days],
                   "o": [100, None, 102], "h": [101, None, 103],
                   "l": [99, None, 101], "c": [100, None, 102],
                   "v": [1000, None, 1000]}
        with patch.object(market_scanner, "parse_chart", return_value=payload), \
             patch("india_trader.market_scanner.yahoo_get", return_value={}):
            rows = swing_scan.yahoo_daily_history("^NSEI", LATEST)
            self.assertEqual([row["date"] for row in rows], [days[0].isoformat(), LATEST.isoformat()])
            payload["o"][1] = 100
            with self.assertRaises(swing_scan.SwingDataError):
                swing_scan.yahoo_daily_history("^NSEI", LATEST)

    def test_latest_incomplete_yahoo_row_is_excluded_from_broker_stitch(self):
        days = [date(2026, 10, 30), date(2026, 11, 2), LATEST]
        payload = {"t": [datetime.combine(day, time(15, 30), IST).timestamp() for day in days],
                   "o": [100, 101, 102], "h": [102, 103, 104],
                   "l": [99, 100, 101], "c": [101, 102, None],
                   "v": [1000, 1100, 1200]}
        with patch.object(market_scanner, "parse_chart", return_value=payload), \
             patch("india_trader.market_scanner.yahoo_get", return_value={}):
            rows = swing_scan.yahoo_daily_history("TEST.NS", LATEST)
            self.assertEqual([row["date"] for row in rows], [days[0].isoformat(), days[1].isoformat()])
            payload["c"][1] = None
            with self.assertRaises(swing_scan.SwingDataError):
                swing_scan.yahoo_daily_history("TEST.NS", LATEST)

    def test_01_cutoff_prevents_same_day_provisional_signals(self):
        early = datetime(2026, 11, 3, 15, 59, tzinfo=IST)
        self.assertEqual(swing_scan._cutoff(early), date(2026,11,2))
        self.assertEqual(swing_scan._cutoff(NOW), LATEST)
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._cutoff(early, "2026-11-03")

    def test_02_invalid_naive_timestamp_rejected(self):
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan.screen_swing([SYMBOL], now=datetime(2026,11,3))

    def test_03_strict_duplicate_and_out_of_order_bars(self):
        bars = _rows()
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._validated_rows(bars+[dict(bars[-1])], LATEST)
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._validated_rows(list(reversed(bars)), LATEST)

    def test_04_invalid_ohlc_and_volume_fail_closed(self):
        bars = _rows()
        bars[-1]["low"] = 999999
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._validated_rows(bars, LATEST)
        bars = _rows()
        bars[-1]["volume"] = float("nan")
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._validated_rows(bars, LATEST)

    def test_05_insufficient_history_never_creates_proposal(self):
        manager = FakeManager(rows=_rows(breakout=True,n=100))
        h = fetch_source(stocks={SYMBOL:_rows(breakout=True,n=100)})
        doc = swing_scan.screen_swing([SYMBOL], manager=manager, history_fetcher=h, now=NOW)
        self.assertEqual(doc["status"],"NO_ELIGIBLE_HISTORY")
        self.assertFalse(doc["signals"])
        self.assertEqual(doc["skipped"][0]["reason"],"INSUFFICIENT_260_SESSION_HISTORY")
        self.assertIs(doc["orders_possible"],False)

    def test_06_recent_broker_is_preferred_and_cross_checked(self):
        manager = FakeManager(provider="UPSTOX")
        doc = swing_scan.screen_swing([SYMBOL], manager=manager,
                                      history_fetcher=fetch_source(),now=NOW)
        self.assertEqual(doc["status"],"SCANNED")
        self.assertEqual(doc["regime"]["state"],"RISK-ON")
        self.assertEqual(len(doc["signals"]),1)
        self.assertEqual(doc["signals"][0]["setup"],"BREAKOUT")
        self.assertEqual(doc["source_quality"][SYMBOL]["recent_provider"],"UPSTOX")
        self.assertGreaterEqual(doc["source_quality"][SYMBOL]["verified_overlap"],3)
        self.assertEqual(manager.calls, [(SYMBOL,LATEST)])
        self.assertIs(doc["signals"][0]["orders_possible"],False)
        self.assertIs(doc["signals"][0]["entry_ready"],False)
        self.assertEqual(doc["ai_calls"],0)

    def test_07_broker_failure_causes_labeled_yahoo_research_fallback(self):
        doc = swing_scan.screen_swing([SYMBOL], manager=FakeManager(fail=True),
                                      history_fetcher=fetch_source(),now=NOW)
        self.assertEqual(doc["status"],"SCANNED")
        quality = doc["source_quality"][SYMBOL]
        self.assertEqual(quality["recent_provider"],"YAHOO")
        self.assertEqual(quality["recent_bars"],0)
        self.assertEqual(quality["primary_error_category"],"FeedUnavailable")
        self.assertIs(quality["corporate_actions_verified"], False)

    def test_08_cross_provider_mismatch_is_rejected(self):
        doc = swing_scan.screen_swing([SYMBOL], manager=FakeManager(altered=True),
                                      history_fetcher=fetch_source(),now=NOW)
        self.assertEqual(doc["status"],"NO_ELIGIBLE_HISTORY")
        self.assertEqual(doc["skipped"][0]["reason"],"CROSS_PROVIDER_PRICE_DISAGREEMENT")

    def test_09_missing_benchmark_blocks_before_stock_fetch(self):
        manager=FakeManager()
        def broken(ticker, cutoff):
            raise ValueError("Nifty feed unavailable")
        doc=swing_scan.screen_swing([SYMBOL],manager=manager,history_fetcher=broken,now=NOW)
        self.assertEqual(doc["status"],"BLOCKED")
        self.assertEqual(doc["reason"],"BENCHMARK_UNAVAILABLE_OR_INVALID")
        self.assertEqual(manager.calls,[])
        self.assertFalse(doc["signals"])

    def test_nifty_yahoo_history_accepts_missing_index_volume_only(self):
        from india_trader.core import IST
        from datetime import datetime
        day = datetime(2026, 10, 28, 15, 30, tzinfo=IST)
        chart = {"t": [day.timestamp()], "o": [100.0], "h": [101.0],
                 "l": [99.0], "c": [100.5], "v": [None]}
        with patch("india_trader.market_scanner.yahoo_get", return_value=b"{}"), \
             patch("india_trader.market_scanner.parse_chart", return_value=chart):
            rows = swing_scan.yahoo_daily_history("^NSEI", day.date())
            self.assertEqual(rows[0]["volume"], 0)
            self.assertEqual(swing_scan.yahoo_daily_history("RELIANCE.NS", day.date()), [])

    def test_10_risk_off_blocks_every_new_signal(self):
        doc=swing_scan.screen_swing([SYMBOL],manager=FakeManager(),
                history_fetcher=fetch_source(index=_index(state="RISK-OFF")),now=NOW)
        self.assertEqual(doc["regime"]["state"],"RISK-OFF")
        self.assertEqual(doc["status"],"RISK_OFF")
        self.assertEqual(doc["signals"],[])
        self.assertTrue(doc["watchlist"][0]["blocked_by_regime"])

    def test_11_caution_halves_risk_budget_for_breakouts(self):
        doc=swing_scan.screen_swing([SYMBOL],manager=FakeManager(),
                history_fetcher=fetch_source(index=_index(state="CAUTION")),now=NOW)
        self.assertEqual(doc["regime"]["state"],"CAUTION")
        self.assertEqual(len(doc["signals"]),1)
        self.assertEqual(doc["signals"][0]["effective_risk_pct"],0.5)

    def test_12_invalid_foreign_and_duplicate_universe_rejected(self):
        for symbols in ([SYMBOL,SYMBOL],["TEST.BO"],["AAPL.US"],[""],[SYMBOL]*501):
            with self.subTest(symbols=symbols[:2]):
                with self.assertRaises(swing_scan.SwingDataError):
                    swing_scan._universe(symbols)

    def test_13_future_or_stale_completed_bars_rejected(self):
        rows = _rows()
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._validated_rows(rows, LATEST-timedelta(days=1))
        with self.assertRaises(swing_scan.SwingDataError):
            swing_scan._validated_rows(rows, LATEST+timedelta(days=8))

    def test_14_fails_closed_on_missing_three_bar_overlap(self):
        recent = _rows(breakout=True)[-70:]
        old = _rows(breakout=True)[:-75]  # deliberately stale backfill
        def source(ticker, cutoff):
            return _index() if ticker==swing_scan.BENCHMARK else old
        doc=swing_scan.screen_swing([SYMBOL],manager=FakeManager(rows=recent),
                                    history_fetcher=source,now=NOW)
        self.assertEqual(doc["status"],"NO_ELIGIBLE_HISTORY")
        self.assertEqual(doc["skipped"][0]["reason"],"HISTORICAL_BACKFILL_UNAVAILABLE")

    def test_15_strictly_returns_paper_research_json(self):
        doc=swing_scan.screen_swing([SYMBOL],manager=FakeManager(),
                                    history_fetcher=fetch_source(),now=NOW)
        text=json.dumps(doc,allow_nan=False)
        self.assertIn('"orders_possible": false',text)
        self.assertIn('"mode": "PAPER_RESEARCH_ONLY"',text)
        self.assertNotIn("ACCESS_TOKEN", text)
        self.assertNotIn("api_key", text)

    def test_16_no_secret_credentials_or_order_paths_used_by_screen(self):
        with patch("india_trader.paper_broker.simulate_fill",side_effect=AssertionError("broker used")):
            with patch("india_trader.ai_committee.AICommittee.review",
                       side_effect=AssertionError("AI used")):
                doc=swing_scan.screen_swing([SYMBOL],manager=FakeManager(),
                        history_fetcher=fetch_source(),now=NOW)
        self.assertEqual(doc["ai_calls"],0)
        self.assertFalse(doc["orders_possible"])

    def test_17_yahoo_parser_reuse_removes_unfinished_bar(self):
        from india_trader import market_scanner
        days=[date(2026,11,2),date(2026,11,3)]
        times=[int(datetime.combine(day,time(15,30),IST).timestamp()) for day in days]
        payload={"chart":{"result":[{"meta":{"symbol":SYMBOL,"currency":"INR"},
                "timestamp":times,"indicators":{"quote":[{"open":[100.,102.],
                    "high":[103.,105.],"low":[99.,101.],"close":[101.,104.],
                    "volume":[100000,150000]}]}}],"error":None}}
        with patch.object(market_scanner,"yahoo_get",return_value=json.dumps(payload)) as fetch:
            rows=swing_scan.yahoo_daily_history(SYMBOL,date(2026,11,2))
        self.assertEqual([r["date"] for r in rows],["2026-11-02"])
        self.assertIn("2y",fetch.call_args[0][0])

    def test_18_does_not_rewrite_vendor_strategy_source(self):
        import hashlib
        from pathlib import Path
        from vendor.momentum_swing_india.backend import strategy
        b=Path(strategy.__file__).read_bytes()
        sha=hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()
        self.assertEqual(sha,"2de610141ba044fa969bfdd963babdf66f5b2a20")

    def test_19_full_default_source_universe_is_bounded(self):
        tickers=swing_scan._universe(None)
        self.assertTrue(1<=len(tickers)<=500)
        self.assertTrue(all(t.endswith(".NS") for t in tickers))

    def test_20_cli_uses_paper_only_screen(self):
        from india_trader import __main__ as command
        with patch.object(swing_scan,"main",return_value=0) as run:
            self.assertEqual(command.main(["swing-scan","--symbols",SYMBOL]),0)
        run.assert_called_once_with(["--symbols",SYMBOL])

    def test_21_yahoo_parser_error_is_fail_closed_at_symbol_boundary(self):
        from india_trader.market_scanner import ScanError
        def broken(ticker, cutoff):
            if ticker == swing_scan.BENCHMARK:
                return _index()
            raise ScanError("Yahoo rate limited")
        doc = swing_scan.screen_swing([SYMBOL], manager=FakeManager(),
                                      history_fetcher=broken, now=NOW)
        self.assertEqual(doc["status"], "NO_ELIGIBLE_HISTORY")
        self.assertEqual(doc["skipped"][0]["reason"], "HISTORICAL_BACKFILL_UNAVAILABLE")
        self.assertIs(doc["orders_possible"], False)

    def test_22_yahoo_parser_error_blocks_nifty_gate(self):
        from india_trader.market_scanner import ScanError
        manager = FakeManager()
        def broken(ticker, cutoff):
            raise ScanError("No benchmark chart")
        doc = swing_scan.screen_swing([SYMBOL], manager=manager,
                                      history_fetcher=broken, now=NOW)
        self.assertEqual(doc["status"], "BLOCKED")
        self.assertEqual(doc["reason"], "BENCHMARK_UNAVAILABLE_OR_INVALID")
        self.assertEqual(manager.calls, [])

    def test_23_long_gap_in_daily_history_is_rejected(self):
        bars = _rows()
        bars = bars[:160] + bars[180:]
        with self.assertRaisesRegex(swing_scan.SwingDataError,
                                    "UNREASONABLE_DAILY_HISTORY_GAP"):
            swing_scan._validated_rows(bars, LATEST)

    def test_24_nonfinite_source_indicators_are_json_null_not_nan(self):
        doc = swing_scan.screen_swing([SYMBOL], manager=FakeManager(),
                                      history_fetcher=fetch_source(), now=NOW)
        self.assertEqual(len(doc["signals"]), 1)
        self.assertIsNone(doc["signals"][0]["rsi"])
        self.assertIn("rsi", doc["signals"][0]["nonfinite_source_fields"])
        self.assertNotIn("NaN", json.dumps(doc, allow_nan=False))

    def test_25_upstream_eval_error_does_not_generate_order(self):
        with patch.object(swing_scan.upstream, "evaluate", side_effect=RuntimeError("strategy")):
            doc = swing_scan.screen_swing([SYMBOL], manager=FakeManager(),
                                          history_fetcher=fetch_source(), now=NOW)
        self.assertEqual(doc["signals"], [])
        self.assertEqual(doc["skipped"][0]["reason"], "SOURCE_EVALUATION_FAILED")
        self.assertIs(doc["orders_possible"], False)

    def test_26_upstream_sizing_error_does_not_generate_order(self):
        with patch.object(swing_scan, "size_position", side_effect=RuntimeError("sizing")):
            doc = swing_scan.screen_swing([SYMBOL], manager=FakeManager(),
                                          history_fetcher=fetch_source(), now=NOW)
        self.assertEqual(doc["signals"], [])
        self.assertEqual(doc["skipped"][0]["reason"], "SOURCE_SIZING_FAILED")
        self.assertIs(doc["orders_possible"], False)

    def test_27_unexpected_broker_failure_still_falls_back_safely(self):
        class UnexpectedProvider:
            def fetch_daily(self, ticker, end_day=None):
                raise RuntimeError("internal provider failure")
        doc = swing_scan.screen_swing([SYMBOL], manager=UnexpectedProvider(),
                                      history_fetcher=fetch_source(), now=NOW)
        self.assertEqual(doc["status"], "SCANNED")
        self.assertEqual(doc["source_quality"][SYMBOL]["recent_provider"], "YAHOO")
        self.assertEqual(doc["source_quality"][SYMBOL]["primary_error_category"], "RuntimeError")
        self.assertIs(doc["orders_possible"], False)

    def test_28_unexpected_momentum_failure_skips_only_the_stock(self):
        with patch.object(swing_scan.upstream, "momentum_score",
                          side_effect=RuntimeError("strategy cannot score")):
            doc = swing_scan.screen_swing([SYMBOL], manager=FakeManager(),
                                          history_fetcher=fetch_source(), now=NOW)
        self.assertEqual(doc["status"], "NO_ELIGIBLE_HISTORY")
        self.assertEqual(doc["skipped"][0]["reason"], "RuntimeError")
        self.assertFalse(doc["signals"])


if __name__=="__main__":
    unittest.main()
