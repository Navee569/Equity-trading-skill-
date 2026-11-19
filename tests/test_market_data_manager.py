"""Offline quality and failover tests for the shared read-only data policy."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import pandas as pd
from types import SimpleNamespace

from india_trader.provider_audit import read as read_provider_audit
from india_trader.core import DataError, IST
from india_trader.market_data_manager import (FeedUnavailable, MarketDataManager,
                                              provider_token_status, validate_candles)
from india_trader import market_scanner as scanner

NOW = datetime(2026, 10, 28, 9, 40, tzinfo=IST)
TICKER = "RELIANCE.NS"


def candles(last=4):
    start = NOW.replace(hour=9, minute=15)
    return [{"timestamp": (start + timedelta(minutes=5 * i)).isoformat(),
             "open": 100 + i, "high": 101 + i, "low": 99 + i,
             "close": 100.5 + i, "volume": 1000} for i in range(last + 1)]


def daily_rows():
    days = []
    cursor = NOW.date()
    while len(days) < 35:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return [{"date": day.isoformat(), "open": 100, "high": 101, "low": 99,
             "close": 100.5, "volume": 100000} for day in reversed(days)]


def env(**values):
    return patch.dict(os.environ, {"UPSTOX_ANALYTICS_TOKEN": "",
                               "FYERS_APP_ID": "", "FYERS_ACCESS_TOKEN": "",
                               "UPSTOX_ANALYTICS_EXPIRES_AT": "",
                               "FYERS_ACCESS_EXPIRES_AT": "", **values})


class MarketDataManagerTests(unittest.TestCase):
    def test_strategy_history_prefers_upstox_then_fyers(self):
        rows = [{"date": day.date().isoformat(), "open": 100, "high": 101,
                 "low": 99, "close": 100.5, "volume": 100000}
                for day in pd.bdate_range(end=NOW.date(), periods=300)]
        with env(UPSTOX_ANALYTICS_TOKEN="read-only-test-token",
                 FYERS_APP_ID="APP-100", FYERS_ACCESS_TOKEN="fyers-test-token"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE123456789"), \
                patch("india_trader.intraday_sources.upstox_daily_bars", return_value=rows) as upstox, \
                patch("india_trader.intraday_sources.fyers_daily_bars", return_value=rows) as fyers:
            manager = MarketDataManager(None, NOW)
            self.assertEqual(manager.fetch_daily_history(TICKER, NOW.date())["provider"], "UPSTOX")
            upstox.side_effect = DataError("unavailable")
            result = manager.fetch_daily_history(TICKER, NOW.date())
            self.assertEqual(result["provider"], "FYERS")
            self.assertEqual(result["attempts"][0]["source"], "UPSTOX")
            self.assertEqual(fyers.call_count, 1)

    def test_strategy_history_uses_nse_recent_then_yahoo_backfill(self):
        rows = [{"date": day.date().isoformat(), "open": 100, "high": 101,
                 "low": 99, "close": 100.5, "volume": 100000}
                for day in pd.bdate_range(end=NOW.date(), periods=300)]
        with env(), patch.object(MarketDataManager, "_nse_daily", return_value=rows[-35:]), \
                patch("india_trader.swing_scan.yahoo_daily_history", return_value=rows):
            result = MarketDataManager(None, NOW).fetch_daily_history(TICKER, NOW.date())
        self.assertEqual(result["provider"], "NSE+YAHOO")
        self.assertEqual([x["source"] for x in result["attempts"][:3]],
                         ["UPSTOX", "FYERS", "NSE"])
        self.assertEqual(len(result["bars"]), 300)

    def test_nifty_benchmark_falls_through_to_yahoo_after_broker_sources(self):
        rows = [{"date": day.date().isoformat(), "open": 100, "high": 101,
                 "low": 99, "close": 100.5, "volume": 0}
                for day in pd.bdate_range(end=NOW.date(), periods=220)]
        with env(), patch("india_trader.swing_scan.yahoo_daily_history", return_value=rows):
            result = MarketDataManager(None, NOW).fetch_daily_history("^NSEI", NOW.date())
        self.assertEqual(result["provider"], "YAHOO")
        self.assertEqual([item["source"] for item in result["attempts"]],
                         ["UPSTOX", "FYERS", "NSE"])
        self.assertEqual(result["attempts"][-1]["status"],
                         "INDEX_NOT_IN_EQUITY_BHAVCOPY")

    def test_expired_upstox_is_skipped_and_fyers_can_take_over(self):
        with env(UPSTOX_ANALYTICS_TOKEN="expired-upstox-token",
                 UPSTOX_ANALYTICS_EXPIRES_AT=(NOW - timedelta(seconds=1)).isoformat(),
                 FYERS_APP_ID="APP-100", FYERS_ACCESS_TOKEN="valid-fyers-token",
                 FYERS_ACCESS_EXPIRES_AT=(NOW + timedelta(hours=1)).isoformat()), \
                patch("india_trader.intraday_sources.upstox_instrument") as upstox, \
                patch("india_trader.intraday_sources.fyers_bars", return_value=candles()):
            result = MarketDataManager(None, NOW).fetch_candles(TICKER, "1d")
            self.assertEqual(result["provider"], "FYERS")
            self.assertEqual(result["attempts"][0]["status"], "EXPIRED")
            upstox.assert_not_called()

    def test_no_unexpired_broker_credential_blocks_entry_probe(self):
        expired = (NOW - timedelta(minutes=1)).isoformat()
        with env(UPSTOX_ANALYTICS_TOKEN="expired-upstox-token",
                 UPSTOX_ANALYTICS_EXPIRES_AT=expired,
                 FYERS_APP_ID="APP-100", FYERS_ACCESS_TOKEN="expired-fyers-token",
                 FYERS_ACCESS_EXPIRES_AT=expired), \
                patch("india_trader.intraday_sources.upstox_instrument") as upstox, \
                patch("india_trader.intraday_sources.fyers_bars") as fyers, \
                patch("india_trader.intraday_sources.yahoo_bars") as yahoo:
            manager = MarketDataManager(None, NOW)
            self.assertFalse(manager.entry_provider_status()["can_probe"])
            with self.assertRaises(FeedUnavailable) as raised:
                manager.fetch_candles(TICKER, "1d", require_entry_ready=True,
                                      allow_yahoo=False)
            self.assertEqual([a["status"] for a in raised.exception.attempts[:2]],
                             ["EXPIRED", "EXPIRED"])
            upstox.assert_not_called()
            fyers.assert_not_called()
            yahoo.assert_not_called()

    def test_auth_audit_status_is_sanitized_and_recovery_clears_failure(self):
        with tempfile.TemporaryDirectory() as folder, env(UPSTOX_ANALYTICS_TOKEN="test-secret"):
            root = Path(folder)
            audit = root / "trader/state/data-provider-events.jsonl"
            audit.parent.mkdir(parents=True)
            failure = {"at": NOW.isoformat(), "kind": "provider_failed",
                       "provider": "UPSTOX", "reason": "AUTH", "token": "test-secret"}
            audit.write_text(json.dumps(failure) + "\n", encoding="utf-8")
            first = provider_token_status(root, NOW, compose_dir=root / "missing")
            self.assertEqual(first["upstox"]["auth_status"], "AUTH_FAILED")
            self.assertNotIn("test-secret", json.dumps(first))
            recovered = {"at": NOW.isoformat(),
                         "kind": "provider_validated", "provider": "UPSTOX"}
            with audit.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(recovered) + "\n")
            second = provider_token_status(root, NOW + timedelta(seconds=1),
                                           compose_dir=root / "missing")
            self.assertEqual(second["upstox"]["auth_status"], "VERIFIED")

    def test_old_auth_success_does_not_verify_removed_credential(self):
        with tempfile.TemporaryDirectory() as folder, env():
            root=Path(folder)
            audit=root/"trader/state/data-provider-events.jsonl"
            audit.parent.mkdir(parents=True)
            audit.write_text(json.dumps({"at":NOW.isoformat(),
                "kind":"provider_validated","provider":"UPSTOX"})+"\n",
                encoding="utf-8")
            status=provider_token_status(root,NOW+timedelta(seconds=1),
                                         compose_dir=root/"missing")["upstox"]
            self.assertFalse(status["configured"])
            self.assertEqual(status["auth_status"],"NOT_CHECKED")
            self.assertIsNone(status["last_auth_check_at"])
            with env(UPSTOX_ANALYTICS_TOKEN="expired-upstox-token",
                     UPSTOX_ANALYTICS_EXPIRES_AT=(NOW-timedelta(seconds=1)).isoformat()):
                expired=provider_token_status(root,NOW,
                    compose_dir=root/"missing")["upstox"]
            self.assertEqual(expired["status"],"EXPIRED")
            self.assertEqual(expired["auth_status"],"NOT_CHECKED")

    def test_upstox_is_first_and_completed_bar_is_entry_ready(self):
        with tempfile.TemporaryDirectory() as folder, env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", return_value=candles()) as upstox, \
                patch("india_trader.intraday_sources.upstox_market_status", return_value={
                    "exchange": "NSE", "state": "NORMAL_OPEN", "open": True,
                    "source": "Upstox exchange status"}), \
                patch("india_trader.intraday_sources.yahoo_bars") as yahoo:
            manager = MarketDataManager(Path(folder) / "events.jsonl", NOW)
            result = manager.fetch_candles(TICKER, "1d", require_entry_ready=True)
            self.assertEqual(result["provider"], "UPSTOX")
            self.assertTrue(result["entry_ready"])
            self.assertEqual(result["quality"]["last_bar_end"], NOW.isoformat())
            self.assertNotIn("test-secret", json.dumps(read_provider_audit(Path(folder) / "events.jsonl").events))
            upstox.assert_called_once()
            yahoo.assert_not_called()

    def test_fyers_takes_over_after_upstox_outage_and_switch_is_audited(self):
        with tempfile.TemporaryDirectory() as folder, env(UPSTOX_ANALYTICS_TOKEN="test-secret",
               FYERS_APP_ID="APP-100", FYERS_ACCESS_TOKEN="another-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", side_effect=[candles(),
                      ConnectionError("offline mock")]), \
                patch("india_trader.intraday_sources.upstox_market_status", return_value={
                    "exchange": "NSE", "state": "NORMAL_OPEN", "open": True,
                    "source": "Upstox exchange status"}), \
                patch("india_trader.intraday_sources.fyers_bars", return_value=candles()) as fyers:
            path = Path(folder) / "events.jsonl"
            manager = MarketDataManager(path, NOW)
            self.assertEqual(manager.fetch_candles(TICKER, "1d")["provider"], "UPSTOX")
            result = manager.fetch_candles(TICKER, "1d", require_entry_ready=True)
            self.assertEqual(result["provider"], "FYERS")
            self.assertEqual(result["attempts"][0]["reason"], "OUTAGE")
            self.assertEqual(manager.health.snapshot()["UPSTOX"]["status"], "FAILED")
            events = read_provider_audit(path).events
            self.assertEqual(events[-1]["kind"], "provider_switch")
            self.assertEqual((events[-1]["from"], events[-1]["to"]), ("UPSTOX", "FYERS"))
            self.assertNotIn("secret", json.dumps(read_provider_audit(path).events))
            fyers.assert_called_once()

    def test_provider_switch_reconciles_same_bar_across_restart(self):
        disagree = candles()
        disagree[-1]["open"] = 115
        disagree[-1]["high"] = 117
        disagree[-1]["low"] = 114
        disagree[-1]["close"] = 116
        with tempfile.TemporaryDirectory() as folder, env(UPSTOX_ANALYTICS_TOKEN="test-secret",
             FYERS_APP_ID="APP-100", FYERS_ACCESS_TOKEN="another-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", side_effect=[candles(),
                      ConnectionError("offline mock")]), \
                patch("india_trader.intraday_sources.fyers_bars", return_value=disagree):
            path = Path(folder) / "events.jsonl"
            self.assertEqual(MarketDataManager(path, NOW).fetch_candles(TICKER, "1d")["provider"],
                             "UPSTOX")
            restarted = MarketDataManager(path, NOW)
            with self.assertRaises(FeedUnavailable) as raised:
                restarted.fetch_candles(TICKER, "1d", allow_yahoo=False)
            self.assertEqual(raised.exception.attempts[1]["source"], "FYERS")
            self.assertEqual(raised.exception.attempts[1]["reason"], "INVALID_DATA")
            self.assertEqual(restarted.last_source[(TICKER, "candles")], "UPSTOX")

    def test_gaps_missing_volume_and_stale_candles_fail_closed(self):
        rows = candles()
        with self.assertRaises(DataError):
            validate_candles(rows[:2] + rows[3:], TICKER, now=NOW)
        rows[2]["volume"] = None
        with self.assertRaises(DataError):
            validate_candles(rows, TICKER, now=NOW)
        stale = candles(last=2)
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", return_value=stale):
            with self.assertRaises(FeedUnavailable) as raised:
                MarketDataManager(audit_path=None, now=NOW).fetch_candles(
                    TICKER, "1d", require_entry_ready=True, allow_yahoo=False)
        self.assertEqual(raised.exception.attempts[0]["status"], "FAILED")

    def test_forming_zero_volume_is_not_entry_evidence_and_future_bar_fails(self):
        completed = candles()
        forming = {**completed[-1], "timestamp": NOW.isoformat(), "volume": 0}
        later = {**completed[-1], "timestamp": (NOW + timedelta(minutes=5)).isoformat(),
                 "volume": 0}
        result = validate_candles(completed + [forming], TICKER, now=NOW)
        self.assertEqual(len(result["bars"]), len(completed))
        self.assertTrue(result["fresh_completed_bar"])
        with self.assertRaises(DataError):
            validate_candles(completed + [forming, later], TICKER, now=NOW)
        completed[-1]["volume"] = 0
        with self.assertRaises(DataError):
            validate_candles(completed + [forming], TICKER, now=NOW)

    def test_five_minute_bar_age_tracks_its_interval(self):
        checked = validate_candles(candles(), TICKER, now=NOW + timedelta(minutes=3))
        self.assertTrue(checked["fresh_completed_bar"])
        stale = validate_candles(candles(), TICKER,
                                 now=NOW + timedelta(minutes=5, seconds=31))
        self.assertFalse(stale["fresh_completed_bar"])

    def test_broker_validation_attempt_preserves_safe_reason(self):
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars",
                      side_effect=DataError("last completed candle is stale")):
            with self.assertRaises(FeedUnavailable) as raised:
                MarketDataManager(None, NOW).fetch_candles(
                    TICKER, "1d", require_entry_ready=True, allow_yahoo=False)
        self.assertEqual(raised.exception.attempts[0]["detail"],
                         "last completed candle is stale")
        self.assertNotIn("test-secret", json.dumps(raised.exception.attempts))

    def test_old_zero_volume_one_minute_bars_do_not_invalidate_latest_trade(self):
        start = NOW.replace(hour=9, minute=15)
        rows = [{"timestamp": (start + timedelta(minutes=i)).isoformat(),
                 "open": 100, "high": 101, "low": 99, "close": 100.5,
                 "volume": 1000} for i in range(25)]
        rows[3]["volume"] = 0
        quality = validate_candles(rows, TICKER, interval=1, now=NOW)
        self.assertTrue(quality["fresh_completed_bar"])
        rows[-1]["volume"] = 0
        quality = validate_candles(rows, TICKER, interval=1, now=NOW)
        self.assertFalse(quality["fresh_completed_bar"])
        self.assertIn("LATEST_COMPLETED_BAR_ZERO_VOLUME", quality["reasons"])

    def test_unofficial_yahoo_is_research_only_even_with_fresh_bars(self):
        with env(), patch("india_trader.intraday_sources.yahoo_bars", return_value=candles()):
            manager = MarketDataManager(audit_path=None, now=NOW)
            result = manager.fetch_candles(TICKER, "1d")
            self.assertEqual(result["provider"], "YAHOO")
            self.assertFalse(result["entry_ready"])
            with self.assertRaises(FeedUnavailable):
                manager.fetch_candles(TICKER, "1d", require_entry_ready=True)

    def test_closed_exchange_status_blocks_entry_even_with_fresh_bars(self):
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", return_value=candles()), \
                patch("india_trader.intraday_sources.upstox_market_status", return_value={
                    "exchange": "NSE", "state": "NORMAL_CLOSE", "open": False,
                    "source": "Upstox exchange status"}):
            with self.assertRaises(FeedUnavailable):
                MarketDataManager(audit_path=None, now=NOW).fetch_candles(
                    TICKER, "1d", require_entry_ready=True, allow_yahoo=False)

    def test_future_dated_open_market_status_cannot_authorize_entry(self):
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_market_status",
                      return_value={"exchange":"NSE","state":"NORMAL_OPEN",
                          "open":True,"updated_at":(NOW+timedelta(minutes=1)).isoformat(),
                          "source":"Upstox exchange status"}):
            with self.assertRaises(FeedUnavailable):
                MarketDataManager(audit_path=None,now=NOW).fetch_market_status(
                    "NSE",require_open=True)

    def test_quote_falls_back_to_fyers_only_when_status_and_time_are_valid(self):
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret", FYERS_APP_ID="APP-100",
                 FYERS_ACCESS_TOKEN="another-secret"), \
                patch("india_trader.intraday_sources.upstox_quote",
                      side_effect=ConnectionError("offline mock")), \
                patch("india_trader.intraday_sources.fyers_quote", return_value={
                    "ticker": TICKER, "price": 123.4, "currency": "INR",
                    "time": (NOW - timedelta(seconds=5)).isoformat(), "source": "FYERS data quote"}), \
                patch("india_trader.intraday_sources.upstox_market_status", return_value={
                    "exchange": "NSE", "state": "NORMAL_OPEN", "open": True,
                    "source": "Upstox exchange status"}):
            result = MarketDataManager(audit_path=None, now=NOW).fetch_quote(
                TICKER, require_fresh=True)
        self.assertEqual(result["provider"], "FYERS")
        self.assertTrue(result["entry_ready"])
        self.assertEqual(result["attempts"][0]["reason"], "OUTAGE")

    def test_yahoo_quote_fallback_preserves_prior_close_for_research_alerts(self):
        prior = {**candles(last=0)[0], "timestamp": (NOW - timedelta(days=1, minutes=25)).isoformat(),
                 "close": 99.5}
        with env(), patch("india_trader.nse_sources.cm_live_quote",
                          return_value={"status": "UNAVAILABLE", "quote": None}), \
                patch("india_trader.intraday_sources.yahoo_bars",
                      return_value=[prior] + candles()):
            result = MarketDataManager(None, NOW).fetch_quote(TICKER)
        self.assertEqual(result["provider"], "YAHOO")
        self.assertEqual(result["prev_close"], 99.5)
        self.assertFalse(result["entry_ready"])

    def test_scanner_fetches_individual_yahoo_chart(self):
        series = scanner.parse_chart({"chart": {"result": [{
            "meta": {"symbol": TICKER, "currency": "INR"},
            "timestamp": [int(datetime.fromisoformat(c["timestamp"]).timestamp()) for c in candles()],
            "indicators": {"quote": [{k: [row[k] for row in candles()]
                                      for k in ("open", "high", "low", "close", "volume")}]}}]}}
            , TICKER)
        with env(), patch.object(scanner, "yahoo_get", return_value=
               json.dumps({"chart": {"result": [{"meta": series["meta"],
               "timestamp": series["t"], "indicators": {"quote": [{
                   "open": series["o"], "high": series["h"], "low": series["l"],
                   "close": series["c"], "volume": series["v"]}]}}]}}).encode()):
            data, failed = scanner.fetch_spark([TICKER], "1d", "5m", 0)
        self.assertIn(TICKER, data)
        self.assertEqual(failed, {})

    def test_yahoo_batch_needs_provider_echoed_symbol(self):
        payload = {"spark": {"result": [{"symbol": TICKER, "response": [{
            "meta": {"currency": "INR"}, "timestamp": [int(NOW.timestamp())],
            "indicators": {"quote": [{"close": [100]}]}}]}]}}
        self.assertEqual(scanner.parse_spark(payload, {TICKER: TICKER}), {})

    def test_rate_limit_uses_cooldown_and_unofficial_fallback(self):
        limited = urllib.error.HTTPError("https://api.upstox.com", 429, "too many", None, None)
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_bars", side_effect=limited) as upstox, \
                patch("india_trader.intraday_sources.yahoo_bars", return_value=candles()):
            manager = MarketDataManager(audit_path=None, now=NOW)
            first = manager.fetch_candles(TICKER, "1d")
            second = manager.fetch_candles(TICKER, "1d")
        self.assertEqual(first["attempts"][0]["reason"], "RATE_LIMIT")
        self.assertEqual(second["attempts"][0]["status"], "COOLDOWN")
        self.assertEqual(upstox.call_count, 1)
        self.assertFalse(second["entry_ready"])

    def test_daily_scanner_uses_upstox_before_nse_and_yahoo(self):
        clock = NOW.replace(hour=16, minute=0)
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_daily_bars", return_value=daily_rows()) as upstox, \
                patch.object(MarketDataManager, "_nse_daily") as nse, \
                patch.object(scanner, "yahoo_get") as yahoo:
            data, failed = scanner.fetch_spark([TICKER], "3mo", "1d", 0,
                SimpleNamespace(max_source_fallback=0), manager=MarketDataManager(None, clock))
        self.assertIn(TICKER, data)
        self.assertEqual(failed, {})
        self.assertIn("Upstox", data[TICKER]["meta"]["data_provider"])
        upstox.assert_called_once()
        nse.assert_not_called()
        yahoo.assert_not_called()

    def test_completed_nse_session_rejects_stale_upstox_daily_and_uses_final_report(self):
        clock = NOW.replace(hour=16, minute=0)
        with env(UPSTOX_ANALYTICS_TOKEN="test-secret"), \
                patch("india_trader.intraday_sources.upstox_instrument", return_value="INE002A01018"), \
                patch("india_trader.intraday_sources.upstox_daily_bars",
                      return_value=daily_rows()[:-1]), \
                patch.object(MarketDataManager, "_nse_daily", return_value=daily_rows()) as nse:
            result = MarketDataManager(None, clock).fetch_daily(TICKER)
        self.assertEqual(result["provider"], "NSE")
        self.assertEqual(result["bars"][-1]["date"], NOW.date().isoformat())
        self.assertEqual(result["attempts"][0]["source"], "UPSTOX")
        self.assertEqual(result["attempts"][0]["status"], "FAILED")
        nse.assert_called_once()

    def test_daily_manager_uses_nse_final_reports_before_yahoo(self):
        with env(), patch.object(MarketDataManager, "_nse_daily", return_value=daily_rows()) as nse:
            result = MarketDataManager(None, NOW.replace(hour=16)).fetch_daily(TICKER)
        self.assertEqual(result["provider"], "NSE")
        self.assertFalse(result["entry_ready"])
        nse.assert_called_once()


if __name__ == "__main__":
    unittest.main()
