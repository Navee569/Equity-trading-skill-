"""B1 provider audit: complete-session checks and honest unavailable states."""
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import DataError, IST
from india_trader.provider_validation import _bars_check, _local_drills, validate


NOW = datetime(2026, 11, 2, 21, 0, tzinfo=IST)
DAY = NOW.date()
TICKER = "RELIANCE.NS"


def bars(interval):
    start = datetime(2026, 11, 2, 9, 15, tzinfo=IST)
    return [{"timestamp": (start + timedelta(minutes=i * interval)).isoformat(),
             "open": 100, "high": 101, "low": 99, "close": 100.5,
             "volume": 1000} for i in range(360 // interval)]


class ProviderValidationTests(TestCase):
    def test_full_session_checks_and_safe_local_drills(self):
        complete = {1: bars(1), 5: bars(5)}
        status = {"upstox": {"eligible_for_probe": True, "expiry_known": False,
                             "status": "EXPIRY_UNKNOWN"}}
        with patch("india_trader.provider_validation.credential_status", return_value=status), \
                patch("india_trader.provider_validation.get_credential", return_value="secret-sentinel"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_quote", return_value={
                    "ticker": TICKER, "currency": "INR", "time": NOW.isoformat()}), \
                patch("india_trader.intraday_sources.upstox_bars",
                      side_effect=lambda *a: complete[a[4]]):
            result = validate("UPSTOX", TICKER, DAY, NOW)
        self.assertEqual(result["candles_1m"]["status"], "PASS")
        self.assertEqual(result["candles_5m"]["status"], "PASS")
        self.assertEqual(result["ist_timestamps"]["status"], "PASS")
        self.assertEqual(result["volume_present"]["status"], "PASS")
        self.assertEqual(result["token_expiry"]["status"], "NOT_RUN")
        self.assertEqual(result["websocket_connect"]["status"], "NOT_RUN")
        self.assertEqual(result["rate_limit_handling"]["method"], "offline simulation")
        self.assertNotIn("secret-sentinel", str(result))

    def test_missing_and_expired_credentials_do_not_probe_provider(self):
        for state, expected in (("NOT_CONFIGURED", "NOT_RUN"), ("EXPIRED", "FAIL")):
            status = {"fyers": {"eligible_for_probe": False, "status": state}}
            with patch("india_trader.provider_validation.credential_status", return_value=status), \
                    patch("india_trader.intraday_sources.fyers_quote") as quote:
                result = validate("FYERS", TICKER, DAY, NOW)
            quote.assert_not_called()
            self.assertEqual(result["token_expiry"]["status"], expected)
            self.assertEqual(result["quote"]["status"], "NOT_RUN")

    def test_closing_auction_zero_volume_is_excluded_but_normal_gap_fails(self):
        rows = bars(5) + [{"timestamp": "2026-11-02T15:15:00+05:30",
                           "open": 100, "high": 100, "low": 100,
                           "close": 100, "volume": 0}]
        self.assertEqual(len(_bars_check(rows, TICKER, 5, DAY, NOW)), 72)
        with self.assertRaises(DataError):
            _bars_check(rows[:30] + rows[31:], TICKER, 5, DAY, NOW)

    def test_stale_and_rate_limit_safety_checks(self):
        for provider in ("UPSTOX", "FYERS"):
            self.assertEqual(_local_drills(provider, TICKER, NOW), (True, True))
