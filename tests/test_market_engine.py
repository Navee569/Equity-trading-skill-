import json
"""Deterministic offline checks for the Stage 3 paper-market controller."""
from datetime import datetime, timedelta
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from india_trader.core import IST
from india_trader import entry_timer
from india_trader.market_data_manager import FeedUnavailable
from india_trader.market_engine import ContinuousMarketEngine, EngineError, _metrics


NOW = datetime(2026, 10, 28, 9, 41, tzinfo=IST)


def _bars(interval):
    start = NOW.replace(hour=9, minute=15, second=0, microsecond=0)
    count = 25 if interval == 1 else 5
    result = []
    for i in range(count):
        at = start + timedelta(minutes=i * interval)
        px = 100 + (3 if i == count - 1 else i * 0.2)
        result.append({"timestamp": at.isoformat(), "open": px, "high": px + 0.2,
                       "low": px - 0.2, "close": px, "volume": 3000.0})
    return result


def _series():
    bars = _bars(5)
    return {"t": [int(datetime.fromisoformat(b["timestamp"]).timestamp()) for b in bars],
            "o": [b["open"] for b in bars], "h": [b["high"] for b in bars],
            "l": [b["low"] for b in bars], "c": [b["close"] for b in bars],
            "v": [b["volume"] for b in bars],
            "meta": {"data_provider": "Yahoo Finance unofficial"}}


class FakeManager:
    def __init__(self, fail=False, ask=103.1, one=None):
        self.fail, self.ask, self.one = fail, ask, one
        self.calls = []

    def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
        self.calls.append((ticker, interval, require_entry_ready, allow_yahoo))
        if self.fail:
            raise FeedUnavailable([{"source": "UPSTOX", "status": "FAILED"}])
        return {"source": "Upstox read-only", "provider": "UPSTOX", "entry_ready": True,
                "bars": _bars(interval) if interval == 5 else self.one or _bars(1)}

    def fetch_quote(self, ticker, require_fresh, max_age_seconds=30):
        if max_age_seconds != 10:
            raise AssertionError("new paper signals require a 10-second quote")
        self.calls.append((ticker, "quote", require_fresh))
        return {"ticker": ticker, "provider": "UPSTOX", "entry_ready": True,
                "price": 103.0, "bid": 102.9, "ask": self.ask,
                "time": (NOW - timedelta(seconds=2)).isoformat()}


class MarketEngineTests(unittest.TestCase):
    def test_live_detail_uses_decision_clock_after_requests_and_counts_verification(self):
        later = NOW + timedelta(seconds=20)
        class DecisionClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return later
        engine = self._engine()
        engine.state['candidates']['RELIANCE.NS'] = {'ticker': 'RELIANCE.NS'}
        with patch('india_trader.market_engine.datetime', DecisionClock), patch('india_trader.market_engine.evaluate_entry', return_value={'status': 'NOT_TRIGGERED'}) as evaluate:
            result = engine._detail(NOW, live=True)
        self.assertEqual(evaluate.call_args.args[1], later)
        self.assertEqual(engine.state['candidates']['RELIANCE.NS']['last_verified_at'], later.isoformat())
        self.assertEqual(result['verified_live'], 1)
        self.assertEqual(engine.state['signals'], [])

    def test_failed_detail_does_not_count_malformed_historical_verification(self):
        engine = self._engine(FakeManager(fail=True))
        engine.state['candidates']['RELIANCE.NS'] = {'ticker': 'RELIANCE.NS', 'last_verified_at': 'invalid'}
        result = engine._detail(NOW)
        self.assertEqual(result['verified_live'], 0)
        self.assertEqual(engine.state['signals'], [])

    def test_explicit_replay_clock_does_not_advance_with_wall_clock(self):
        later = NOW + timedelta(days=20)
        class DecisionClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return later
        engine = self._engine()
        engine.state['candidates']['RELIANCE.NS'] = {'ticker': 'RELIANCE.NS'}
        with patch('india_trader.market_engine.datetime', DecisionClock), patch('india_trader.market_engine.evaluate_entry', return_value={'status': 'NOT_TRIGGERED'}) as evaluate:
            result = engine._detail(NOW)
        self.assertEqual(evaluate.call_args.args[1], NOW)
        self.assertEqual(result['verified_live'], 1)
        self.assertEqual(engine.state['signals'], [])

    def test_verified_gemini_no_breakout_is_not_a_feed_outage(self):
        from india_trader.strategy_contracts import CANDIDATES
        from india_trader.orb_gemini import ORBGeminiError
        for reason, expected in [('ORB_NO_QUALIFIED_FRESH_BREAKOUT', 'MONITORING'), ('ORB_OPENING_GAP_OUTSIDE_BAND', 'QUALITY_BLOCKED'), ('ORB_SPREAD_OVER_12BPS', 'QUALITY_BLOCKED'), ('ORB_QUOTE_MORE_THAN_TEN_SECONDS_OLD', 'DATA_UNAVAILABLE'), ('ORB_MALFORMED_DAILY_BAR', 'DATA_UNAVAILABLE')]:
            with self.subTest(reason=reason):
                engine = self._engine(intraday_strategy_version=CANDIDATES['intraday'])
                engine.state['candidates']['RELIANCE.NS'] = {'ticker': 'RELIANCE.NS'}
                engine.state['premarket'] = {'status': 'READY', 'watchlist': [{'ticker': 'RELIANCE.NS'}]}
                report = {'market': {}, 'watchlist': [{'ticker': 'RELIANCE.NS'}]}
                with patch('india_trader.intraday_orb_universe.load', return_value=report), patch('india_trader.nifty500_universe.current_nifty500_master', return_value={}), patch('india_trader.market_session_runtime.current_window', return_value={'kind': 'NORMAL'}), patch('india_trader.orb_macro_blackout.entry_clear', return_value={'status': 'CLEAR_FOR_ENTRY_RESEARCH'}), patch('india_trader.orb_gemini.validate_nightly'), patch('india_trader.orb_gemini.first_signal', side_effect=ORBGeminiError(reason)):
                    self.assertIsNone(engine._detail_one('RELIANCE.NS', NOW))
                candidate = engine.state['candidates']['RELIANCE.NS']
                self.assertEqual(candidate['status'], expected)
                if expected in ('MONITORING', 'QUALITY_BLOCKED'):
                    self.assertEqual(candidate['checks'], [reason])
                    self.assertEqual(candidate['quote_provider'], 'UPSTOX')
                    self.assertEqual(engine.state['signals'], [])

    def test_macro_blocks_keep_exact_reason_without_claiming_feed_failure(self):
        from india_trader.strategy_contracts import CANDIDATES
        from india_trader.orb_macro_blackout import MacroBlackoutError
        for reason in ('ORB_RBI_MPC_POLICY_DAY', 'ORB_UNION_BUDGET_DAY', 'ORB_UNION_BUDGET_ADJACENT_DAY', 'ORB_ADJACENT_MIDWEEK_NSE_HOLIDAY', 'ORB_ADJACENT_EXCHANGE_CALENDAR_UNVERIFIED'):
            with self.subTest(reason=reason):
                engine = self._engine(intraday_strategy_version=CANDIDATES['intraday'])
                engine.state['candidates']['RELIANCE.NS'] = {'ticker': 'RELIANCE.NS'}
                engine.state['premarket'] = {'status': 'READY', 'watchlist': [{'ticker': 'RELIANCE.NS'}]}
                with patch('india_trader.market_session_runtime.current_window', return_value={'kind':'NORMAL'}), patch('india_trader.orb_macro_blackout.entry_clear', side_effect=MacroBlackoutError(reason)):
                    self.assertIsNone(engine._detail_one('RELIANCE.NS', NOW))
                row = engine.state['candidates']['RELIANCE.NS']
                self.assertEqual(row['status'], 'DATA_UNAVAILABLE' if reason.endswith('UNVERIFIED') else 'QUALITY_BLOCKED')
                self.assertEqual(row['checks'], [reason])
                self.assertEqual(row['quote_provider'], 'UPSTOX')
                self.assertEqual(engine.state['signals'], [])

    def test_gemini_ready_premarket_report_is_a_mapping_not_a_tuple(self):
        from india_trader.strategy_contracts import CANDIDATES
        report = {'research_date': '2026-10-27', 'entry_date': NOW.date().isoformat(),
                  'index_sha256': 'a' * 64, 'coverage': {'universe': 495},
                  'watchlist': [{'ticker': 'RELIANCE.NS', 'prior_day_relative_volume': 2.0}]}
        engine = self._engine(intraday_strategy_version=CANDIDATES['intraday'])
        with patch('india_trader.intraday_orb_universe.load', return_value=report), patch('india_trader.nifty500_universe.current_nifty500_master', return_value={'RELIANCE.NS': {}}):
            selected = engine._premarket(NOW)
        self.assertIsInstance(selected, dict)
        self.assertEqual(selected['status'], 'READY')
        self.assertEqual(engine.state['premarket']['watchlist'][0]['ticker'], 'RELIANCE.NS')

    def test_saved_single_report_tuple_recovers_without_rewriting_source_file(self):
        from india_trader.market_engine import _read_state, _empty
        state = _empty(NOW.date().isoformat())
        report = {'status': 'READY', 'watchlist': [], 'index_sha256': 'b' * 64}
        state['premarket'] = [report]
        self.state.write_text(json.dumps(state), encoding='utf-8')
        before = self.state.read_bytes()
        recovered = _read_state(self.state)
        self.assertEqual(recovered['premarket'], report)
        self.assertEqual(self.state.read_bytes(), before)

    def test_old_first_break_is_skipped_before_detail_requests(self):
        def broad(batch, now):
            series = _series()
            series["t"].append(series["t"][-1] + 300)
            for key, value in (("o", 103.0), ("h", 103.2), ("l", 102.8),
                               ("c", 103.0), ("v", 3000.0)):
                series[key].append(value)
            return {ticker: series for ticker in batch}, {}
        engine = self._engine(fetch=broad)
        result = engine.cycle(NOW + timedelta(minutes=5))
        self.assertEqual(result["broad"]["expired_before_detail"], 1)
        self.assertEqual(engine.state["candidates"], {})
        self.assertFalse(any(call[1] == "quote" for call in engine.manager.calls))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "market-engine.json"

    def _engine(self, manager=None, symbols=None, fetch=None, **settings):
        def broad(batch, now):
            return ({ticker: _series() for ticker in batch}, {})
        return ContinuousMarketEngine(symbols or ["RELIANCE.NS"], self.state,
                                      manager or FakeManager(), fetch or broad, **settings)

    def test_closed_session_does_not_fetch_market_data(self):
        calls = []
        engine = self._engine(fetch=lambda batch, now: calls.append(batch))
        result = engine.cycle(datetime(2026, 11, 1, 10, 0, tzinfo=IST))
        self.assertEqual(result["status"], "MARKET_CLOSED")
        self.assertEqual(calls, [])
        self.assertEqual(result["coverage"]["not_proven_reliable_live"], 1)

    def test_gemini_shortlist_is_checked_every_broad_cycle_and_after_restart(self):
        from india_trader.strategy_contracts import CANDIDATES
        symbols = [f"STOCK{i}.NS" for i in range(80)]
        watched = symbols[-25:]
        batches = []
        def fetch(batch, now):
            batches.append(list(batch))
            return {}, {}
        engine = self._engine(symbols=symbols, fetch=fetch,
                              intraday_strategy_version=CANDIDATES["intraday"])
        engine.state["premarket"] = {"status": "READY", "watchlist":
                                      [{"ticker": t} for t in watched]}
        engine.state["broad_cursor"] = 30
        with patch("india_trader.full_rotation_cache.recent_movers", return_value=symbols[:12]):
            for i in range(8):
                engine._broad(NOW + timedelta(minutes=5*i))
        for batch in batches:
            self.assertTrue(set(watched).issubset(batch))
            self.assertEqual(len(batch), len(set(batch)))
            self.assertLessEqual(len(batch), 50)
        self.assertEqual(set().union(*(set(b) for b in batches)), set(symbols))
        self.state.write_text(json.dumps(engine.state), encoding="utf-8")
        restarted = self._engine(symbols=symbols, fetch=fetch,
                                 intraday_strategy_version=CANDIDATES["intraday"])
        restarted._broad(NOW + timedelta(minutes=45))
        self.assertTrue(set(watched).issubset(batches[-1]))
        self.assertEqual(restarted.state["signals"], [])

    def test_gemini_watchlist_failure_is_retried_next_cycle_without_starving_rotation(self):
        from india_trader.strategy_contracts import CANDIDATES
        symbols = [f"STOCK{i}.NS" for i in range(80)]
        watched = symbols[-20:]
        batches = []
        def fetch(batch, now):
            batches.append(list(batch))
            raise FeedUnavailable([{"source": "UPSTOX", "status": "FAILED"}])
        engine = self._engine(symbols=symbols, fetch=fetch,
                              intraday_strategy_version=CANDIDATES["intraday"])
        engine.state["premarket"] = {"status": "READY", "watchlist":
                                      [{"ticker": t} for t in watched]}
        with patch("india_trader.full_rotation_cache.recent_movers", return_value=[]):
            for i in range(4):
                result = engine._broad(NOW + timedelta(minutes=5*i))
                self.assertEqual(result["failed"], result["attempted"])
                self.assertTrue(set(watched).issubset(batches[-1]))
        self.assertEqual(set().union(*(set(b) for b in batches)), set(symbols))
        self.assertEqual(engine.state["signals"], [])

    def test_gemini_priority_requests_are_counted_in_fyers_budget(self):
        from india_trader.market_engine import _settings
        from india_trader.strategy_contracts import CANDIDATES
        def credential(name):
            return "fixture" if name in ("FYERS_APP_ID", "FYERS_ACCESS_TOKEN") else None
        with patch("india_trader.market_engine.get_credential", side_effect=credential):
            self.assertEqual(_settings(broad_batch_size=25, detailed_batch_size=2)
                             ["broad_batch_size"], 25)
            with self.assertRaisesRegex(EngineError, "FYERS Standard"):
                _settings(intraday_strategy_version=CANDIDATES["intraday"],
                          detailed_batch_size=2)

    def test_broad_rotation_and_explicit_coverage(self):
        batches = []
        def fetch(batch, now):
            batches.append(batch)
            return {}, {ticker: "NO_FEED" for ticker in batch}
        engine = self._engine(symbols=["RELIANCE.NS", "TCS.NS", "INFY.NS"],
                              fetch=fetch, broad_batch_size=1)
        first = engine.cycle(NOW)
        second = engine.cycle(NOW + timedelta(minutes=5))
        self.assertEqual(batches, [["RELIANCE.NS"], ["TCS.NS"]])
        self.assertEqual(first["coverage"]["universe"], 3)
        self.assertEqual(second["broad"]["not_attempted_this_cycle"], 2)
        self.assertEqual(second["broad"]["failed"], 1)
        self.assertEqual(first["coverage"]["securities_scanned"], 1)
        self.assertEqual(first["coverage"]["securities_reliable_live"], 0)
        self.assertEqual(first["coverage"]["securities_not_covered"], 2)
        self.assertEqual(second["coverage"]["securities_scanned"], 2)
        self.assertEqual(second["coverage"]["securities_not_covered"], 1)
        restarted = self._engine(symbols=["RELIANCE.NS", "TCS.NS", "INFY.NS"],
                                 fetch=fetch, broad_batch_size=1)
        self.assertEqual(restarted.cycle(NOW + timedelta(minutes=5, seconds=30))
                         ["coverage"]["securities_scanned"], 2)

    def test_failed_candidates_make_room_for_new_broad_hits(self):
        symbols = ["RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS"]
        engine = self._engine(FakeManager(fail=True), symbols=symbols,
                              broad_batch_size=2, detailed_batch_size=2,
                              max_candidates=2)
        with patch("india_trader.market_engine.scanner.usable", return_value=True), \
                patch("india_trader.market_engine.scanner.orb_candidate", return_value=True), \
                patch("india_trader.market_engine.scanner.orb_hit", return_value=None):
            engine.cycle(NOW)
            self.assertEqual(set(engine.state["candidates"]), set(symbols[:2]))
            self.assertTrue(all(row["status"] == "DATA_UNAVAILABLE"
                                for row in engine.state["candidates"].values()))
            engine.cycle(NOW + timedelta(minutes=5))
        self.assertEqual(set(engine.state["candidates"]), set(symbols[2:]))

    def test_monitoring_explains_the_missing_completed_breakout(self):
        class WaitingManager(FakeManager):
            def fetch_candles(self, ticker, range_, interval, require_entry_ready, allow_yahoo):
                result = super().fetch_candles(ticker, range_, interval,
                                               require_entry_ready, allow_yahoo)
                for bar in result["bars"]:
                    bar.update(open=100, high=101, low=99, close=100)
                return result

            def fetch_quote(self, ticker, require_fresh, max_age_seconds=30):
                return {**super().fetch_quote(ticker, require_fresh, max_age_seconds),
                        "price": 100, "bid": 99.95, "ask": 100.05}

        result = self._engine(WaitingManager()).cycle(NOW)
        self.assertEqual(result["detailed"]["new_signals"], [])
        candidate = self._engine(WaitingManager()).state["candidates"]["RELIANCE.NS"]
        self.assertEqual(candidate["status"], "MONITORING")
        self.assertEqual(candidate["five_minute_status"], "WAIT")
        self.assertEqual(candidate["breakout_level"], 101)
        self.assertEqual(candidate["five_minute_last_close"], 100)

    def test_premarket_daily_setups_prioritize_broad_watchlist(self):
        calls, batches = [], []
        symbols = ["RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS", "ITC.NS", "SBIN.NS"]
        tags = ["breakout_20d", "bull_flag", "reclaim_ma20", "oversold", "oversold_bounce"]
        watched = list(reversed(symbols[:5]))
        def daily_fetch(**kwargs):
            calls.append(kwargs)
            return {"status": "OK", "reports": 35, "latest_report": "2026-10-27",
                    "total_hits": 5, "hits": [{"symbol": ticker.removesuffix(".NS"), "date": "2026-10-27",
                                                  "setups": [tag]}
                                                 for ticker, tag in zip(watched, tags)]}
        def broad(batch, now):
            batches.append(batch)
            return {}, {ticker: "NO_FEED" for ticker in batch}
        engine = self._engine(symbols=symbols, fetch=broad, daily_fetch=daily_fetch,
                              broad_batch_size=2)
        before = engine.cycle(NOW.replace(hour=8, minute=40))
        self.assertEqual(before["status"], "WAIT_SESSION")
        self.assertEqual(len(engine.state["premarket"]["watchlist"]), 5)
        self.assertEqual(engine.state["premarket"]["status"], "READY")
        self.assertEqual(calls, [{"as_of": "2026-10-27", "count": 35, "max_hits": 50}])
        during = engine.cycle(NOW)
        self.assertEqual(batches, [watched[:2]])
        self.assertEqual(during["coverage"]["securities_scanned"], 2)
        self.assertEqual(during["coverage"]["securities_not_covered"], 4)
        self.assertEqual(len(calls), 1)
        self.assertEqual([item["setups"][0] for item in engine.state["premarket"]["watchlist"]], tags)

    def test_stale_daily_report_does_not_displace_universe_rotation(self):
        batches = []
        def daily_fetch(**_kwargs):
            return {"status": "OK", "reports": 35, "latest_report": "2026-10-10",
                    "hits": [{"symbol": "TCS.NS", "date": "2026-10-10",
                              "setups": ["breakout_20d"]}]}
        engine = self._engine(symbols=["RELIANCE.NS", "TCS.NS"], daily_fetch=daily_fetch,
                              fetch=lambda batch, now: (batches.append(batch) or {}, {}),
                              broad_batch_size=1)
        engine.cycle(NOW.replace(hour=8, minute=40))
        self.assertEqual(engine.state["premarket"]["status"], "STALE_OR_INCOMPLETE")
        engine.cycle(NOW)
        self.assertEqual(batches, [["RELIANCE.NS"]])

    def test_two_symbols_are_monitored_without_stopping_after_first_signal(self):
        engine = self._engine(symbols=["RELIANCE.NS", "TCS.NS"], detailed_batch_size=2)
        result = engine.cycle(NOW)
        self.assertEqual(result["broad"]["shortlisted"], 2)
        self.assertEqual(result["detailed"]["attempted"], 2)
        self.assertEqual({s["ticker"] for s in result["detailed"]["new_signals"]},
                         {"RELIANCE.NS", "TCS.NS"})

    def test_special_session_is_not_scanned_as_normal_market(self):
        calls = []
        engine = self._engine(fetch=lambda batch, now: calls.append(batch))
        with patch("india_trader.market_engine.scanner.trading_day",
                   return_value=(False, "NSE special session")):
            result = engine.cycle(NOW)
        self.assertEqual(result["status"], "MARKET_CLOSED")
        self.assertEqual(result["reason"], "NSE special session")
        self.assertEqual(calls, [])

    def test_candidate_signal_is_once_only_across_restart(self):
        manager = FakeManager()
        engine = self._engine(manager)
        first = engine.cycle(NOW)
        self.assertEqual(first["broad"]["shortlisted"], 1)
        self.assertEqual(first["detailed"]["verified_live"], 1)
        self.assertEqual(len(first["detailed"]["new_signals"]), 1)
        self.assertEqual(first["detailed"]["new_signals"][0]["status"], "AWAITING_AI_REVIEW")
        self.assertEqual(first["detailed"]["new_signals"][0]["metrics"]["spread_pct"], 0.1942)
        self.assertTrue(all(call[2] and call[3] is False for call in manager.calls[:2]))
        between_slots = engine.cycle(NOW + timedelta(seconds=30))
        self.assertIsNone(between_slots["broad"])
        self.assertEqual(between_slots["coverage"]["latest_broad_scanned"], 1)
        self.assertEqual(between_slots["coverage"]["reliable_live_now"], 1)
        reopened = self._engine(FakeManager())
        second = reopened.cycle(NOW + timedelta(minutes=1))
        self.assertEqual(second["detailed"]["new_signals"], [])
        self.assertEqual(len(reopened.state["signals"]), 1)
        self.assertFalse(reopened.state["orders_possible"])

    def test_autonomous_entry_timer_rejects_stale_bars_and_bse_symbols(self):
        with self.assertRaises(EngineError):
            self._engine(symbols=["500325.BO"])
        engine = self._engine(FakeManager())
        engine.cycle(NOW)
        result = engine.cycle(NOW + timedelta(minutes=5, seconds=31))
        self.assertEqual(result["detailed"]["new_signals"], [])
        self.assertEqual(engine.state["candidates"]["RELIANCE.NS"]["five_minute_status"],
                         "STALE_DATA")

    def test_autonomous_trigger_is_once_only_and_new_signals_stop_at_cutoff(self):
        engine = self._engine(FakeManager())
        with patch("india_trader.market_engine.evaluate_entry", wraps=entry_timer.evaluate) as timer:
            first = engine.cycle(NOW)
        self.assertEqual(timer.call_count, 1)
        self.assertTrue(timer.call_args.kwargs["live"])
        self.assertEqual(len(first["detailed"]["new_signals"]), 1)
        signal_id = first["detailed"]["new_signals"][0]["id"]
        repeated = engine.cycle(NOW + timedelta(minutes=1))
        self.assertEqual(repeated["detailed"]["new_signals"], [])
        self.assertEqual([item["id"] for item in engine.state["signals"]], [signal_id])
        cutoff = engine.cycle(NOW.replace(hour=15, minute=10, second=0))
        self.assertEqual(cutoff["status"], "NEW_SIGNALS_CLOSED")
        self.assertIsNone(cutoff["detailed"])
        self.assertIsNone(cutoff["broad"])
        self.assertEqual([item["id"] for item in engine.state["signals"]], [signal_id])

    def test_stream_quote_transport_is_preserved_in_signal_evidence(self):
        manager = FakeManager()
        original = manager.fetch_quote
        manager.fetch_quote = lambda ticker, require_fresh, max_age_seconds=30: {
            **original(ticker, require_fresh, max_age_seconds), "quote_transport": "WEBSOCKET"}
        result = self._engine(manager).cycle(NOW)
        self.assertEqual(result["detailed"]["new_signals"][0]["quote_transport"],
                         "WEBSOCKET")

    def test_failed_broker_feed_blocks_signal(self):
        engine = self._engine(FakeManager(fail=True))
        result = engine.cycle(NOW)
        self.assertEqual(result["detailed"]["verified_live"], 0)
        self.assertEqual(result["detailed"]["new_signals"], [])
        self.assertEqual(engine.state["candidates"]["RELIANCE.NS"]["status"], "DATA_UNAVAILABLE")
        self.assertIn("UPSTOX_FAILED", engine.state["candidates"]["RELIANCE.NS"]["checks"])

    def test_failed_broker_feed_explains_validation_failure(self):
        manager = FakeManager()
        manager.fetch_candles = lambda *args, **kwargs: (_ for _ in ()).throw(
            FeedUnavailable([{"source": "UPSTOX", "status": "FAILED",
                              "reason": "INVALID_DATA", "detail": "last completed candle is stale"}]))
        engine = self._engine(manager)
        engine.cycle(NOW)
        candidate = engine.state["candidates"]["RELIANCE.NS"]
        self.assertEqual(candidate["checks"], ["UPSTOX_INVALID_DATA"])
        self.assertEqual(candidate["feed_details"],
                         ["UPSTOX: last completed candle is stale"])

    def test_wide_or_missing_spread_blocks_signal(self):
        for ask in (None, 104.0):
            with self.subTest(ask=ask):
                engine = self._engine(FakeManager(ask=ask))
                result = engine.cycle(NOW)
                self.assertEqual(result["detailed"]["new_signals"], [])
                self.assertEqual(engine.state["candidates"]["RELIANCE.NS"]["status"],
                                 "QUALITY_BLOCKED")
                self.state.unlink()

    def test_gemini_refreshed_watch_survives_original_ttl_between_broad_slots(self):
        from india_trader.strategy_contracts import CANDIDATES
        engine = self._engine(intraday_strategy_version=CANDIDATES['intraday'])
        first = NOW - timedelta(minutes=45)
        refreshed = NOW - timedelta(seconds=5)
        engine.state['premarket'] = {'status': 'READY', 'entry_date': NOW.date().isoformat(),
                                     'watchlist': [{'ticker': 'RELIANCE.NS'}]}
        engine.state['candidates']['RELIANCE.NS'] = {
            'ticker': 'RELIANCE.NS', 'first_seen': first.isoformat(),
            'last_seen': refreshed.isoformat(), 'status': 'MONITORING'}
        # The next broad scan is four minutes away. Dropping this name now
        # would omit detailed checks throughout a five-minute signal's TTL.
        self.assertEqual(engine._expire(NOW + timedelta(minutes=1)), [])
        self.assertIn('RELIANCE.NS', engine.state['candidates'])
        engine.state['candidates']['RELIANCE.NS']['last_verified_at'] = NOW.isoformat()
        with patch.object(engine, '_detail_one', return_value=None) as detail:
            result = engine._detail(NOW + timedelta(minutes=1))
        self.assertEqual(result['attempted'], 1)
        detail.assert_called_once()

    def test_gemini_refresh_cannot_retain_stale_unapproved_or_previous_day_watches(self):
        from india_trader.strategy_contracts import CANDIDATES
        for kind in ('stale', 'unapproved', 'previous_day', 'future', 'naive'):
            with self.subTest(kind=kind):
                engine = self._engine(intraday_strategy_version=CANDIDATES['intraday'])
                first = NOW - timedelta(minutes=46)
                seen = NOW - timedelta(seconds=5)
                if kind == 'stale': seen = first
                if kind == 'previous_day': first -= timedelta(days=1)
                if kind == 'future': seen = NOW + timedelta(hours=1)
                if kind == 'naive': seen = seen.replace(tzinfo=None)
                engine.state['premarket'] = {'status': 'READY', 'entry_date': NOW.date().isoformat(),
                    'watchlist': [] if kind == 'unapproved' else [{'ticker': 'RELIANCE.NS'}]}
                engine.state['candidates']['RELIANCE.NS'] = {
                    'ticker': 'RELIANCE.NS', 'first_seen': first.isoformat(),
                    'last_seen': seen.isoformat(), 'status': 'MONITORING'}
                self.assertEqual(engine._expire(NOW), ['RELIANCE.NS'])

    def test_legacy_watch_still_expires_from_first_admission(self):
        engine = self._engine()
        engine.state['candidates']['RELIANCE.NS'] = {
            'ticker': 'RELIANCE.NS', 'first_seen': (NOW-timedelta(minutes=46)).isoformat(),
            'last_seen': NOW.isoformat(), 'status': 'MONITORING'}
        self.assertEqual(engine._expire(NOW), ['RELIANCE.NS'])

    def test_candidate_expires_and_no_old_trigger_is_emitted(self):
        engine = self._engine(FakeManager(), candidate_ttl_minutes=1)
        engine.cycle(NOW)
        result = engine.cycle(NOW + timedelta(minutes=2))
        self.assertEqual(result["expired"], ["RELIANCE.NS"])
        self.assertEqual(result["detailed"]["attempted"], 0)

    def test_invalid_limits_and_corrupt_state_fail_closed(self):
        with self.assertRaises(EngineError):
            self._engine(max_spread_pct=0)
        with patch.dict("os.environ", {"FYERS_APP_ID": "APP-100", "FYERS_ACCESS_TOKEN": "token"}):
            with self.assertRaises(EngineError):
                self._engine(detailed_batch_size=10)
        self.state.write_text("{broken", encoding="utf-8")
        with self.assertRaises(EngineError):
            self._engine()

    def test_metrics_reject_missing_spread_without_inventing_one(self):
        metrics = _metrics(_bars(5), {"price": 103})
        self.assertIsNone(metrics["spread_pct"])
        self.assertGreater(metrics["turnover_inr"], 1_000_000)


if __name__ == "__main__":
    unittest.main()
