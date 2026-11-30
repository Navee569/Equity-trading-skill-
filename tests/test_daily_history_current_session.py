"""Regressions for the real V3 historical/current-session boundary."""
import json
import unittest
from datetime import date, datetime, time
from unittest.mock import patch
from india_trader.core import IST, DataError
from india_trader.intraday_sources import _upstox_completed_today
from india_trader.market_data_manager import MarketDataManager, FeedUnavailable
from tests.test_market_data_manager import daily_rows, env, NOW, TICKER
from tests.test_swing_donchian_stage3 import bars, flags, DAY
from india_trader.swing_donchian import screen


class CurrentDailyTests(unittest.TestCase):
    def merge(self, now, candles, rows=None):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "status": "success", "data": {"candles": candles}}).encode()
        with patch("india_trader.intraday_sources.datetime", wraps=datetime) as clock, \
                patch("india_trader.market_scanner.session", return_value=(time(9,15), time(15,30))), \
                patch("india_trader.intraday_sources.urllib.request.urlopen", return_value=response) as fetch:
            clock.now.return_value = now
            result = _upstox_completed_today(rows or [], "NSE_INDEX%7CNifty%20500", "test-token", now.date())
            return result, fetch.call_count

    def test_surveillance_uses_official_all_reports_api(self):
        from india_trader.positional_nse_surveillance import url_for
        from urllib.parse import parse_qs, urlsplit

        url = url_for(date(2026, 11, 17))
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "www.nseindia.in")
        self.assertEqual(parsed.path, "/api/reports")
        self.assertEqual(query["date"], ["17-Nov-2026"])
        self.assertEqual(query["type"], ["equities"])
        self.assertEqual(query["mode"], ["single"])
        self.assertEqual(
            json.loads(query["archives"][0]),
            [{
                "name": "Surveillance Indicator New",
                "type": "daily-reports",
                "category": "capital-market",
                "section": "equities",
            }],
        )

    def test_current_daily_merged_only_after_close(self):
        candle = ["2026-11-17T00:00:00+05:30", 100, 102, 99, 101, 0]
        result, calls = self.merge(datetime(2026,11,17,18,tzinfo=IST), [candle])
        self.assertEqual(result[0]["date"], "2026-11-17")
        self.assertEqual(calls, 1)
        result, calls = self.merge(datetime(2026,11,17,15,29,tzinfo=IST), [candle])
        self.assertEqual(result, [])
        self.assertEqual(calls, 0)

    def test_current_endpoint_cannot_supply_previous_session(self):
        with self.assertRaisesRegex(DataError, "SESSION_MISMATCH"):
            self.merge(datetime(2026,11,17,18,tzinfo=IST),
                       [["2026-11-16T00:00:00+05:30", 100, 102, 99, 101, 0]])

    def test_existing_current_candle_is_not_duplicated(self):
        result, calls = self.merge(datetime(2026,11,17,18,tzinfo=IST), [],
                                  [{"date":"2026-11-17"}])
        self.assertEqual(len(result), 1)
        self.assertEqual(calls, 0)

    def test_short_history_kept_for_explicit_exclusion(self):
        rows = daily_rows()
        with env(UPSTOX_ANALYTICS_TOKEN="read-only-test-token"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE123456789"), \
                patch("india_trader.intraday_sources.upstox_daily_bars", return_value=rows):
            result = MarketDataManager(None, NOW).fetch_daily_history(
                TICKER, NOW.date(), allow_short_history=True)
            self.assertEqual(result["provider"], "UPSTOX")
            self.assertEqual(len(result["bars"]), 35)
            with patch.object(MarketDataManager, "_nse_daily", return_value=[]), \
                    patch("india_trader.swing_scan.yahoo_daily_history", side_effect=DataError("missing")):
                with self.assertRaises(FeedUnavailable) as error:
                    MarketDataManager(None, NOW).fetch_daily_history(TICKER, NOW.date())
                self.assertEqual(error.exception.attempts[0]["validation_code"], "INSUFFICIENT_DAILY_HISTORY")

    def test_short_history_is_excluded_without_hiding_universe(self):
        members = [f"TEST{i}.NS" for i in range(495)]
        histories = {name: bars() for name in members}
        histories[members[0]] = bars(n=100)
        eligibility = {name: flags() for name in members}
        index = bars(sudden_breakout=False)
        vix = [{**row, "open":20, "high":21, "low":19, "close":20} for row in index]
        report = screen(DAY, members, histories, index, vix, eligibility,
                        [], 35000, datetime(2026,11,13,18,tzinfo=IST))
        self.assertEqual(report["status"], "SCANNED")
        self.assertIn({"ticker":members[0], "reason":"INSUFFICIENT_DAILY_HISTORY"}, report["skipped"])
        self.assertNotIn(members[0], [row["ticker"] for row in report["signals"]])


class OfficialNseRedirectTests(unittest.TestCase):
    def test_exact_official_domain_redirect_preserves_range(self):
        from india_trader import positional_nse_actions as actions
        first, last = date(2026,11,1), date(2026,11,17)
        requested = actions._url(first, last)
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"[]"
        response.__enter__.return_value.geturl.return_value = requested.replace(
            "www.nseindia.com", "www.nseindia.in")
        self.assertEqual(actions.fetch(first, last, opener=lambda *a, **k: response)[1], [])
        for invalid in (requested.replace("www.nseindia.com", "attacker.example"),
                        requested.replace("17-11-2026", "16-11-2026")):
            response.__enter__.return_value.geturl.return_value = invalid
            with self.assertRaises(actions.NSEActionError):
                actions.fetch(first, last, opener=lambda *a, **k: response)

    def test_swing_event_redirect_also_preserves_route_and_dates(self):
        from india_trader import swing_nse_events as events
        first, last = date(2026,11,1), date(2026,11,17)
        requested = events._url("board", first, last)
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"[]"
        response.__enter__.return_value.geturl.return_value = requested.replace(
            "www.nseindia.com", "www.nseindia.in")
        self.assertEqual(events._fetch("board", first, last, opener=lambda *a, **k: response)[1], [])
        response.__enter__.return_value.geturl.return_value = requested.replace("board-meetings", "other")
        with self.assertRaises(events.EventEvidenceError):
            events._fetch("board", first, last, opener=lambda *a, **k: response)


class FundamentalHeadersTests(unittest.TestCase):
    def test_fundamental_adapters_use_standard_provider_headers(self):
        from india_trader.positional_upstox_actions import _download
        from india_trader.positional_upstox_sectors import _profile
        for fn, data in ((_download, []), (_profile, {"sector":"Energy"})):
            def open_request(request, **kwargs):
                self.assertEqual(request.get_header("User-agent"), "IndiaTraderPaperResearch/0.2.1")
                response = unittest.mock.MagicMock()
                response.__enter__.return_value.read.return_value = json.dumps({
                    "status":"success", "data":data}).encode()
                response.__enter__.return_value.geturl.return_value = request.full_url
                return response
            fn("INE002A01018", "test-token", opener=open_request)


class BlockedResearchVisibilityTests(unittest.TestCase):
    def test_risk_off_keeps_qualified_research_visible_without_buy_signals(self):
        members = [f"TEST{i}.NS" for i in range(495)]
        histories = {name: bars(sudden_breakout=False) for name in members}
        histories[members[0]] = bars()
        eligibility = {name: flags() for name in members}
        index = [{**row, "open":200-i*.1, "high":201-i*.1,
                  "low":199-i*.1, "close":200-i*.1} for i,row in enumerate(bars())]
        vix = [{**row, "open":20, "high":21, "low":19, "close":20} for row in index]
        report = screen(DAY, members, histories, index, vix, eligibility,
                        [], 35000, datetime(2026,11,13,18,tzinfo=IST))
        self.assertEqual(report['status'], 'RISK_OFF')
        self.assertEqual(report['signals'], [])
        self.assertEqual(report['eligible'], 1)
        self.assertEqual([row['ticker'] for row in report['watchlist']], [members[0]])
