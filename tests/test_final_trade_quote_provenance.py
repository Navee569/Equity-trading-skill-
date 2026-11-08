"""Fail-closed quote/session provenance and late-verification regressions.

An NSE auction/pre-open price must not become an eligible paper-market quote
just because the exchange opens seconds later. HTTP status checks can also
outlive an otherwise fresh quote. Pure synthetic fixtures; no API or orders.
"""
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from india_trader.core import DataError, IST
from india_trader.market_data_manager import FeedUnavailable, MarketDataManager

DAY = datetime(2026, 11, 5, 9, 15, 5, tzinfo=IST)
SYMBOL = "RELIANCE.NS"
WINDOW = (time(9, 15), time(15, 15))


def rest_quote(at):
    return {
        "ticker": SYMBOL, "price": 105.0, "bid": 104.9, "ask": 105.1,
        "time": at.isoformat(), "currency": "INR",
        "source": "synthetic-upstox-rest", "bid_quantity": 500,
        "ask_quantity": 500,
    }


def stream_quote(at, received_at):
    return {
        **rest_quote(at), "provider": "UPSTOX",
        "stream_received_at": received_at.isoformat(),
        "orders_possible": False,
    }


class PaperQuoteProvenanceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manager = MarketDataManager(
            audit_path=None, now=DAY,
            root=self.root,
            stream_cache_path=self.root / "stream-cache.json",
        )
        self.env = patch.dict("os.environ", {
            "UPSTOX_ANALYTICS_TOKEN": "synthetic-credentials-not-real",
            "FYERS_APP_ID": "", "FYERS_ACCESS_TOKEN": "",
            "UPSTOX_ANALYTICS_EXPIRES_AT": "", "FYERS_ACCESS_EXPIRES_AT": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.session = patch("india_trader.market_scanner.session", return_value=WINDOW)
        self.session.start()
        self.addCleanup(self.session.stop)
        self.no_public = patch(
            "india_trader.nse_sources.cm_live_quote",
            return_value={"status": "UNAVAILABLE", "quote": None})
        self.no_public.start()
        self.addCleanup(self.no_public.stop)
        self.no_yahoo = patch(
            "india_trader.intraday_sources.yahoo_bars",
            side_effect=DataError("unavailable synthetic yahoo"))
        self.no_yahoo.start()
        self.addCleanup(self.no_yahoo.stop)

    def test_rest_preopen_trade_is_rejected_although_received_after_open(self):
        # The source trade is only 7s old but was in the pre-open auction.
        quote = rest_quote(DAY - timedelta(seconds=7))
        with patch("india_trader.intraday_sources.upstox_quote",
                   return_value=quote), patch.object(
                       self.manager, "fetch_market_status", return_value={"entry_ready": True}):
            with self.assertRaises(FeedUnavailable) as raised:
                self.manager.fetch_quote(SYMBOL, require_fresh=True)
        self.assertEqual(raised.exception.attempts[0]["source"], "UPSTOX")
        self.assertEqual(raised.exception.attempts[0]["reason"], "INVALID_DATA")
        self.assertNotIn((SYMBOL, "quotes"), self.manager.last_source)

    def test_stream_preopen_trade_falls_back_to_valid_rest_trade(self):
        earlier = DAY - timedelta(seconds=7)
        with patch("india_trader.stream_cache.fresh_quote",
                   return_value=stream_quote(earlier, DAY)), patch(
                       "india_trader.intraday_sources.upstox_quote",
                       return_value=rest_quote(DAY - timedelta(seconds=1))), patch.object(
                       self.manager, "fetch_market_status", return_value={"entry_ready": True}):
            result = self.manager.fetch_quote(SYMBOL, require_fresh=True)
        self.assertTrue(result["entry_ready"])
        self.assertEqual(result["provider"], "UPSTOX")
        self.assertNotEqual(result.get("quote_transport"), "WEBSOCKET")
        self.assertEqual(result["attempts"][0]["source"], "UPSTOX_STREAM")

    def test_stream_preopen_trade_cannot_authorize_a_quote_without_rest(self):
        earlier = DAY - timedelta(seconds=7)
        with patch("india_trader.stream_cache.fresh_quote",
                   return_value=stream_quote(earlier, DAY)), patch(
                       "india_trader.intraday_sources.upstox_quote",
                       side_effect=DataError("no alternative")), patch.object(
                       self.manager, "fetch_market_status", return_value={"entry_ready": True}):
            with self.assertRaises(FeedUnavailable) as raised:
                self.manager.fetch_quote(SYMBOL, require_fresh=True)
        sources = [row["source"] for row in raised.exception.attempts]
        self.assertEqual(sources[:2], ["UPSTOX_STREAM", "UPSTOX"])
        self.assertNotIn((SYMBOL, "quotes"), self.manager.last_source)

    def test_rest_quote_expired_while_waiting_for_exchange_status(self):
        self.manager.now = DAY + timedelta(seconds=30)
        quote = rest_quote(DAY + timedelta(seconds=1))
        # Age = 29 s before status verification, 33 s afterward.
        def delayed_status(*args, **kwargs):
            self.manager.now += timedelta(seconds=4)
            return {"entry_ready": True}
        with patch("india_trader.intraday_sources.upstox_quote",
                   return_value=quote), patch.object(
                       self.manager, "fetch_market_status", side_effect=delayed_status):
            with self.assertRaises(FeedUnavailable) as raised:
                self.manager.fetch_quote(SYMBOL, require_fresh=True)
        self.assertEqual(raised.exception.attempts[0]["source"], "UPSTOX")
        self.assertNotIn((SYMBOL, "quotes"), self.manager.last_source)

    def test_stream_quote_expired_during_status_verification_has_no_used_audit(self):
        self.manager.now = DAY + timedelta(seconds=30)
        quoted_at = DAY + timedelta(seconds=1)
        def delayed_status(*args, **kwargs):
            self.manager.now += timedelta(seconds=4)
            return {"entry_ready": True}
        self.manager._audit = lambda event: self.events.append(event)
        self.events = []
        with patch("india_trader.stream_cache.fresh_quote",
                   return_value=stream_quote(quoted_at, quoted_at)), patch(
                       "india_trader.intraday_sources.upstox_quote",
                       side_effect=DataError("REST unavailable")), patch.object(
                       self.manager, "fetch_market_status", side_effect=delayed_status):
            with self.assertRaises(FeedUnavailable) as raised:
                self.manager.fetch_quote(SYMBOL, require_fresh=True)
        self.assertEqual(raised.exception.attempts[0]["source"], "UPSTOX_STREAM")
        self.assertFalse(any(row.get("kind") == "stream_quote_used" for row in self.events))
        self.assertNotIn((SYMBOL, "quotes"), self.manager.last_source)

    def test_quote_ending_exactly_at_exchange_close_is_ineligible(self):
        self.manager.now = DAY.replace(hour=15, minute=15, second=1)
        quote = rest_quote(DAY.replace(hour=15, minute=14, second=59))
        with patch("india_trader.intraday_sources.upstox_quote",
                   return_value=quote), patch.object(
                       self.manager, "fetch_market_status", return_value={"entry_ready": True}):
            with self.assertRaises(FeedUnavailable):
                self.manager.fetch_quote(SYMBOL, require_fresh=True)

    def test_continuous_session_rest_quote_remains_usable(self):
        quote = rest_quote(DAY - timedelta(seconds=1))
        with patch("india_trader.intraday_sources.upstox_quote",
                   return_value=quote), patch.object(
                       self.manager, "fetch_market_status", return_value={"entry_ready": True}):
            result = self.manager.fetch_quote(SYMBOL, require_fresh=True)
        self.assertEqual(result["provider"], "UPSTOX")
        self.assertTrue(result["entry_ready"])
        self.assertEqual(result["time"], quote["time"])

    def test_verified_special_session_uses_actual_special_window_for_quote(self):
        special = datetime(2026, 11, 8, 14, 20, 5, tzinfo=IST)
        self.manager.now = special
        quote = rest_quote(special - timedelta(seconds=7))
        # Scope the special-session override to this test only. An earlier
        # version started a replacement patcher but never registered its
        # cleanup, contaminating every later session-dependent regression.
        with patch("india_trader.market_scanner.session",
                   return_value=(time(14, 20), time(15, 15))), patch(
                       "india_trader.intraday_sources.upstox_quote",
                       return_value=quote), patch.object(
                       self.manager, "fetch_market_status", return_value={"entry_ready": True}):
            with self.assertRaises(FeedUnavailable):
                self.manager.fetch_quote(SYMBOL, require_fresh=True)
