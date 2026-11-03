"""B2 independent five-minute feed comparison and unavailable-source handling."""
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader.provider_crosscheck import _fetch, compare, cross_check


NOW = datetime(2026, 11, 2, 21, 0, tzinfo=IST)
DAY = NOW.date()
TICKER = "RELIANCE.NS"


def bars():
    first = datetime(2026, 11, 2, 9, 15, tzinfo=IST)
    return [{"timestamp": (first + timedelta(minutes=5 * i)).isoformat(),
             "open": 100.0, "high": 101.0, "low": 99.0,
             "close": 100.5, "volume": 1000.0} for i in range(72)]


class ProviderCrosscheckTests(TestCase):
    def test_exact_feeds_pass_without_merging(self):
        first, second = bars(), bars()
        result = compare(first, second)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["matched_bars"], 72)
        self.assertEqual(result["price_exceedances"], 0)
        self.assertEqual(len(first), 72)
        self.assertEqual(len(second), 72)

    def test_price_and_volume_divergence_identifies_bar(self):
        first, second = bars(), bars()
        second[12] = {**second[12], "high": 102.0, "volume": 1800.0}
        result = compare(first, second, price_limit_pct=0.5,
                         volume_limit_pct=0.1, bar_volume_limit_pct=25)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["price_exceedances"], 1)
        self.assertEqual(result["bar_volume_exceedances"], 1)
        self.assertEqual(result["max_ohlc_difference_pct"]["high"]["timestamp"],
                         second[12]["timestamp"])
        self.assertGreater(result["total_volume_difference_pct"], 0.1)

    def test_missing_timestamp_fails_even_if_common_prices_match(self):
        first, second = bars(), bars()[1:]
        result = compare(first, second)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["missing_from_right"], 1)

    def test_yahoo_adapter_selects_only_requested_complete_session(self):
        extra = {**bars()[0], "timestamp": "2026-10-30T09:15:00+05:30"}
        auction = {**bars()[-1], "timestamp": "2026-11-02T15:15:00+05:30",
                   "volume": 0}
        with patch("india_trader.intraday_sources.yahoo_bars",
                   return_value=[extra, *bars(), auction]) as fetch:
            status, selected = _fetch("YAHOO", TICKER, DAY, NOW)
        fetch.assert_called_once_with(TICKER, range_="5d")
        self.assertEqual(status["status"], "PASS")
        self.assertEqual(status["bars"], 72)
        self.assertTrue(status["unofficial"])
        self.assertEqual(len(selected), 72)

    def test_missing_fyers_stays_not_run_and_does_not_block_upstox_yahoo_pair(self):
        full = bars()
        def provider(name, *_):
            if name == "FYERS":
                return {"status": "NOT_RUN", "detail": "NOT_CONFIGURED", "bars": 0}, None
            return {"status": "PASS", "detail": "complete", "bars": 72}, full
        with patch("india_trader.provider_crosscheck._fetch", side_effect=provider):
            result = cross_check(TICKER, DAY, NOW)
        self.assertEqual(result["overall"], "INCOMPLETE")
        self.assertEqual(result["comparisons"]["UPSTOX_vs_YAHOO"]["status"], "PASS")
        self.assertEqual(result["comparisons"]["UPSTOX_vs_FYERS"]["status"], "NOT_RUN")

    def test_old_session_reports_yahoo_not_run_without_fetch(self):
        old = DAY - timedelta(days=40)
        with patch("india_trader.intraday_sources.yahoo_bars") as fetch:
            status, selected = _fetch("YAHOO", TICKER, old, NOW)
        fetch.assert_not_called()
        self.assertEqual(status["status"], "NOT_RUN")
        self.assertIsNone(selected)
