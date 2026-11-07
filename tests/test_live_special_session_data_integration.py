"""Integration regression: real market-data adapter respects NSE special sessions.

All Upstox/Broker responses are synthetic. Never places live orders.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import IST
from india_trader import market_scanner
from india_trader import market_session_runtime as live
from india_trader.market_data_manager import (FeedUnavailable, MarketDataManager,
                                             validate_candles)
from tests.test_dynamic_nse_execution_sessions import fake_schedule, fake_status

SYMBOL = "RELIANCE.NS"
SESSION_CLOCK = datetime(2026, 11, 8, 14, 40, 20, tzinfo=IST)


def make_bars(clock, *, first="14:20", interval=5, count=4):
    day = clock.date()
    opened = datetime.combine(day, time.fromisoformat(first), IST)
    return [
        {"timestamp": (opened + timedelta(minutes=interval * i)).isoformat(),
         "open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i,
         "close": 100.5 + i, "volume": 500 + i}
        for i in range(count)
    ]


def mock_status(clock):
    return {"exchange": "NSE", "state": "NORMAL_OPEN", "open": True,
            "updated_at": (clock - timedelta(minutes=1)).isoformat(),
            "source": "synthetic Upstox status"}


class LiveSessionMarketDataTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def certify(self, now=SESSION_CLOCK, **kwargs):
        schedule = fake_schedule(now, **kwargs)
        result = live.once(self.root, now=now, schedule=schedule,
                           token="synthetic-token",
                           status_fetcher=lambda _: fake_status(now))
        self.assertEqual(result["status"], "OPEN_VERIFIED", result)
        return result

    def adapter(self, now=SESSION_CLOCK):
        path = self.root / "trader/state/market-stream-quotes.json"
        adapter = MarketDataManager(audit_path=None, now=now, stream_cache_path=path)
        self.assertEqual(adapter.root, self.root)
        return adapter

    def test_special_sunday_candles_are_fresh_when_watcher_verified(self):
        self.certify()
        rows = make_bars(SESSION_CLOCK)
        quality = validate_candles(rows, SYMBOL, now=SESSION_CLOCK, root=self.root)
        self.assertTrue(quality["fresh_completed_bar"], quality)
        self.assertEqual(quality["last_bar_start"], "2026-11-08T14:35:00+05:30")
        self.assertEqual(quality["exchange"], "NSE")

    def test_special_sunday_upstox_candles_and_quotes_are_entry_ready(self):
        self.certify()
        rows = make_bars(SESSION_CLOCK)
        quote = {"ticker": SYMBOL, "currency": "INR", "price": 103.5,
                 "bid": 103.45, "ask": 103.55,
                 "bid_quantity": 50, "ask_quantity": 50,
                 "time": (SESSION_CLOCK - timedelta(seconds=3)).isoformat()}
        with patch.dict(os.environ, {"UPSTOX_ANALYTICS_TOKEN": "synthetic-token"}), \
             patch("india_trader.intraday_sources.upstox_instrument",
                   return_value="INE002A01018"), \
             patch("india_trader.intraday_sources.upstox_bars",
                   return_value=rows), \
             patch("india_trader.intraday_sources.upstox_market_status",
                   return_value=mock_status(SESSION_CLOCK)), \
             patch("india_trader.intraday_sources.upstox_quote",
                   return_value=quote):
            adapter = self.adapter()
            bars = adapter.fetch_candles(
                SYMBOL, "1d", require_entry_ready=True, allow_yahoo=False)
            self.assertEqual(bars["provider"], "UPSTOX")
            self.assertTrue(bars["entry_ready"])
            self.assertTrue(bars["quality"]["fresh_completed_bar"])
            current = adapter.fetch_quote(SYMBOL, require_fresh=True)
            self.assertTrue(current["broker_quote_fresh"])
            self.assertTrue(current["entry_ready"])
            self.assertEqual(current["provider"], "UPSTOX")

    def test_special_session_missing_exchange_proof_blocks_broker_entry(self):
        rows = make_bars(SESSION_CLOCK)
        self.assertFalse(validate_candles(
            rows, SYMBOL, now=SESSION_CLOCK, root=self.root)["fresh_completed_bar"])
        with patch.dict(os.environ, {"UPSTOX_ANALYTICS_TOKEN": "synthetic-token"}), \
             patch("india_trader.intraday_sources.upstox_instrument",
                   return_value="INE002A01018"), \
             patch("india_trader.intraday_sources.upstox_bars", return_value=rows):
            with self.assertRaises(FeedUnavailable):
                self.adapter().fetch_candles(
                    SYMBOL, "1d", require_entry_ready=True, allow_yahoo=False)

    def test_exchange_proof_expiry_blocks_cached_open_status(self):
        when = SESSION_CLOCK
        self.certify(when)
        with patch.dict(os.environ, {"UPSTOX_ANALYTICS_TOKEN": "synthetic-token"}), \
             patch("india_trader.intraday_sources.upstox_market_status",
                   return_value=mock_status(when)):
            adapter = self.adapter(when)
            valid = adapter.fetch_market_status("NSE", require_open=True)
            self.assertTrue(valid["entry_ready"])
            adapter.now = when + timedelta(seconds=live.PROOF_TTL_SECONDS + 1)
            with self.assertRaises(FeedUnavailable):
                adapter.fetch_market_status("NSE", require_open=True)

    def test_special_session_early_close_invalidates_cached_status(self):
        earlier = datetime(2028, 11, 5, 12, 44, 50, tzinfo=IST)
        self.certify(earlier, start="12:00", end="13:00",
                     scope="GENERIC_NSE_CASH_REFERENCE")
        with patch.dict(os.environ, {"UPSTOX_ANALYTICS_TOKEN": "synthetic-token"}), \
             patch("india_trader.intraday_sources.upstox_market_status",
                   return_value=mock_status(earlier)):
            adapter = self.adapter(earlier)
            self.assertTrue(adapter.fetch_market_status(
                "NSE", require_open=True)["entry_ready"])
            adapter.now = earlier + timedelta(seconds=11)
            with self.assertRaises(FeedUnavailable):
                adapter.fetch_market_status("NSE", require_open=True)

    def test_unusual_session_open_uses_its_own_five_minute_grid(self):
        at = datetime(2028, 11, 5, 12, 22, 20, tzinfo=IST)
        self.certify(at, start="12:02", end="13:02",
                     scope="GENERIC_NSE_CASH_REFERENCE")
        rows = make_bars(at, first="12:02")
        checked = validate_candles(rows, SYMBOL, now=at, root=self.root)
        self.assertTrue(checked["fresh_completed_bar"], checked)
        self.assertEqual(checked["bars"][0]["timestamp"],
                         "2028-11-05T12:02:00+05:30")

    def test_orb_scan_uses_sunday_verified_start_not_0915(self):
        self.certify()
        rows = make_bars(SESSION_CLOCK)
        series = {"t": [int(datetime.fromisoformat(b["timestamp"]).timestamp())
                        for b in rows],
                  "c": [100, 100, 100, 104],
                  "h": [101, 101, 101, 105],
                  "l": [99, 99, 99, 102],
                  "v": [800, 900, 1000, 1100]}
        u = SESSION_CLOCK.astimezone(timezone.utc).replace(tzinfo=None)
        day, cutoff = market_scanner.orb_window(
            u, None, 15, time(15, 10), root=self.root)
        self.assertEqual(cutoff.time(), time(14, 40))
        hits, counts, rejected = market_scanner.scan_orb(
            {SYMBOL: series}, [SYMBOL], day, cutoff, 15,
            root=self.root, now=SESSION_CLOCK)
        self.assertEqual(counts["unusable"], 0)
        self.assertEqual([h["symbol"] for h in hits], [SYMBOL], rejected)

    def test_orb_without_verified_special_session_is_blocked(self):
        u = SESSION_CLOCK.astimezone(timezone.utc).replace(tzinfo=None)
        with self.assertRaises(market_scanner.ScanError):
            market_scanner.orb_window(
                u, None, 15, time(15, 10), root=self.root)


if __name__ == "__main__":
    from unittest import main
    main()
